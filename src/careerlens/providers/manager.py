"""Job search orchestration with SQLite caching, rate-limit guards, dedup, and fallback."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from careerlens.config import AppSettings
from careerlens.db.connection import get_connection, transaction
from careerlens.providers.adzuna import AdzunaIndiaProvider
from careerlens.providers.base import (
    BaseJobProvider,
    JobSearchQuery,
    NormalizedVacancy,
    ProviderError,
    ProviderName,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderSearchResponse,
    ProviderTimeoutError,
)
from careerlens.providers.jobsforce import JobsForceIndiaProvider
from careerlens.providers.jooble import JoobleIndiaProvider
from careerlens.providers.remotive import RemotiveRemoteProvider
from careerlens.security.audit import utc_now_iso

SearchOutcomeStatus = Literal[
    "live",
    "cached",
    "unconfigured_fallback",
    "provider_error_fallback",
    "no_results",
]

# Conservative daily/minute ceilings below upstream free-tier caps
_DAILY_CALL_CAPS: dict[ProviderName, int] = {
    "adzuna": 240,
    "jooble": 95,
    "remotive": 4,
    "jobsforce": 100,
}


class JobSearchOutcome(BaseModel):
    """Result returned to UI/services with clear freshness, attribution, and fallback status."""

    model_config = ConfigDict(frozen=True)

    status: SearchOutcomeStatus
    status_message: str
    providers_queried: tuple[str, ...] = ()
    attributions: tuple[dict[str, str], ...] = ()
    vacancies: tuple[NormalizedVacancy, ...] = ()
    duplicates_removed: int = 0
    cache_hit: bool = False
    fetched_at: str | None = None
    total_available: int | None = None


def _compute_query_hash(provider_name: str, query: JobSearchQuery) -> str:
    canonical = {
        "provider": provider_name,
        "keywords": " ".join(query.keywords.lower().split()),
        "location": " ".join(query.location.lower().split()),
        "category": (query.category or "").strip(),
        "page": query.page,
        "results_per_page": query.results_per_page,
        "remote_only": query.remote_only,
    }
    encoded = json.dumps(canonical, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _row_to_vacancy(row: sqlite3.Row) -> NormalizedVacancy:
    return NormalizedVacancy(
        provider_name=row["provider_name"],
        external_job_id=str(row["external_job_id"]),
        dedup_hash=str(row["dedup_hash"]),
        title=str(row["title"]),
        company_name=str(row["company_name"]),
        location_raw=str(row["location_raw"]),
        city=row["city"],
        state=row["state"],
        country=str(row["country"]),
        is_remote=bool(row["is_remote"]),
        category_tag=row["category_tag"],
        description_snippet=str(row["description_snippet"]),
        salary_min=row["salary_min"],
        salary_max=row["salary_max"],
        salary_currency=row["salary_currency"],
        salary_period=row["salary_period"],
        salary_is_predicted=row["salary_is_predicted"],
        salary_verified=bool(row["salary_verified"]),
        contract_type=row["contract_type"],
        posted_at=row["posted_at"],
        redirect_url=str(row["redirect_url"]),
        raw_payload_hash=str(row["raw_payload_hash"]),
    )


def deduplicate_vacancies(
    vacancies: list[NormalizedVacancy],
) -> tuple[tuple[NormalizedVacancy, ...], int]:
    """Remove cross-provider or repeated vacancies sharing the same dedup_hash."""
    seen_hashes: set[str] = set()
    unique: list[NormalizedVacancy] = []
    removed = 0
    for vac in vacancies:
        if vac.dedup_hash in seen_hashes:
            removed += 1
            continue
        seen_hashes.add(vac.dedup_hash)
        unique.append(vac)
    return tuple(unique), removed


class JobSearchManager:
    """Coordinates verified job providers with SQLite caching, dedup, and quota telemetry."""

    def __init__(
        self,
        settings: AppSettings,
        *,
        providers: dict[ProviderName, BaseJobProvider] | None = None,
    ) -> None:
        self._settings = settings
        self._providers: dict[ProviderName, BaseJobProvider] = providers or {
            "adzuna": AdzunaIndiaProvider(settings),
            "jooble": JoobleIndiaProvider(settings),
            "jobsforce": JobsForceIndiaProvider(settings),
            "remotive": RemotiveRemoteProvider(settings),
        }

    def configured_providers(self) -> tuple[ProviderName, ...]:
        """Return currently configured provider names."""
        return tuple(
            name for name, prov in self._providers.items() if prov.is_configured()
        )

    def _effective_ttl_seconds(self, provider_name: ProviderName) -> int:
        base_ttl = int(self._settings.job_cache_ttl_seconds)
        if provider_name == "remotive":
            # Remotive updates once/day and asks callers to fetch <= 4 times/day
            return max(base_ttl, 21600)
        return base_ttl

    def _check_daily_quota_ok(self, conn: sqlite3.Connection, provider_name: ProviderName) -> bool:
        since_iso = (datetime.now(UTC) - timedelta(hours=24)).isoformat(timespec="seconds")
        count = conn.execute(
            """
            SELECT COUNT(*) FROM api_usage_log
            WHERE provider_name = ? AND requested_at >= ?
              AND COALESCE(error_code, '') != 'quota_guard';
            """,
            (provider_name, since_iso),
        ).fetchone()[0]
        return int(count) < _DAILY_CALL_CAPS[provider_name]

    def _log_api_call(
        self,
        db_path: Path,
        *,
        provider_name: ProviderName,
        endpoint: str,
        http_status: int | None,
        latency_ms: int | None,
        success: bool,
        error_code: str | None = None,
    ) -> None:
        with transaction(db_path) as conn:
            conn.execute(
                """
                INSERT INTO api_usage_log (
                    provider_name, endpoint, http_status, latency_ms,
                    success, error_code, requested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    provider_name,
                    endpoint,
                    http_status,
                    latency_ms,
                    1 if success else 0,
                    error_code,
                    utc_now_iso(),
                ),
            )

    def _get_cached_search(
        self,
        db_path: Path,
        provider_name: ProviderName,
        query: JobSearchQuery,
    ) -> tuple[tuple[NormalizedVacancy, ...], str] | None:
        q_hash = _compute_query_hash(provider_name, query)
        now_iso = utc_now_iso()
        conn = get_connection(db_path, read_only=True)
        try:
            cache_row = conn.execute(
                """
                SELECT vacancy_ids_json, fetched_at, expires_at
                FROM job_search_cache
                WHERE provider_name = ? AND query_hash = ? AND expires_at > ?;
                """,
                (provider_name, q_hash, now_iso),
            ).fetchone()
            if cache_row is None:
                return None

            ext_ids = json.loads(cache_row["vacancy_ids_json"] or "[]")
            if not ext_ids:
                return (), str(cache_row["fetched_at"])

            placeholders = ", ".join("?" for _ in ext_ids)
            rows = conn.execute(
                f"""
                SELECT * FROM job_vacancies
                WHERE provider_name = ? AND external_job_id IN ({placeholders})
                  AND is_active = 1;
                """,  # noqa: S608 - fixed '?' placeholder count matching ext_ids length
                [provider_name, *ext_ids],
            ).fetchall()
            by_id = {str(r["external_job_id"]): _row_to_vacancy(r) for r in rows}
            ordered = tuple(by_id[eid] for eid in ext_ids if eid in by_id)
            return ordered, str(cache_row["fetched_at"])
        finally:
            conn.close()

    def _store_provider_response(
        self,
        db_path: Path,
        provider_name: ProviderName,
        query: JobSearchQuery,
        response: ProviderSearchResponse,
    ) -> str:
        now = datetime.now(UTC)
        now_iso = now.isoformat(timespec="seconds")
        ttl = self._effective_ttl_seconds(provider_name)
        expires_iso = (now + timedelta(seconds=ttl)).isoformat(timespec="seconds")
        q_hash = _compute_query_hash(provider_name, query)
        q_params_json = json.dumps(query.model_dump(), sort_keys=True)
        ext_ids = [v.external_job_id for v in response.vacancies]

        with transaction(db_path) as conn:
            if response.vacancies:
                conn.executemany(
                    """
                    INSERT INTO job_vacancies (
                        provider_name, external_job_id, dedup_hash, title, company_name,
                        location_raw, city, state, country, is_remote, category_tag,
                        description_snippet, salary_min, salary_max, salary_currency,
                        salary_period, salary_is_predicted, salary_verified,
                        contract_type, posted_at, redirect_url, raw_payload_hash,
                        fetched_at, expires_at, is_active
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1
                    )
                    ON CONFLICT(provider_name, external_job_id) DO UPDATE SET
                        dedup_hash = excluded.dedup_hash,
                        title = excluded.title,
                        company_name = excluded.company_name,
                        location_raw = excluded.location_raw,
                        city = excluded.city,
                        state = excluded.state,
                        is_remote = excluded.is_remote,
                        category_tag = excluded.category_tag,
                        description_snippet = excluded.description_snippet,
                        salary_min = excluded.salary_min,
                        salary_max = excluded.salary_max,
                        salary_currency = excluded.salary_currency,
                        salary_period = excluded.salary_period,
                        salary_is_predicted = excluded.salary_is_predicted,
                        salary_verified = excluded.salary_verified,
                        contract_type = excluded.contract_type,
                        posted_at = excluded.posted_at,
                        redirect_url = excluded.redirect_url,
                        raw_payload_hash = excluded.raw_payload_hash,
                        fetched_at = excluded.fetched_at,
                        expires_at = excluded.expires_at,
                        is_active = 1;
                    """,
                    [
                        (
                            v.provider_name,
                            v.external_job_id,
                            v.dedup_hash,
                            v.title,
                            v.company_name,
                            v.location_raw,
                            v.city,
                            v.state,
                            v.country,
                            1 if v.is_remote else 0,
                            v.category_tag,
                            v.description_snippet,
                            v.salary_min,
                            v.salary_max,
                            v.salary_currency,
                            v.salary_period,
                            v.salary_is_predicted,
                            1 if v.salary_verified else 0,
                            v.contract_type,
                            v.posted_at,
                            v.redirect_url,
                            v.raw_payload_hash,
                            now_iso,
                            expires_iso,
                        )
                        for v in response.vacancies
                    ],
                )

            conn.execute(
                """
                INSERT INTO job_search_cache (
                    provider_name, query_hash, query_params_json, result_count,
                    vacancy_ids_json, fetched_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider_name, query_hash) DO UPDATE SET
                    result_count = excluded.result_count,
                    vacancy_ids_json = excluded.vacancy_ids_json,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at;
                """,
                (
                    provider_name,
                    q_hash,
                    q_params_json,
                    len(ext_ids),
                    json.dumps(ext_ids),
                    now_iso,
                    expires_iso,
                ),
            )
        return now_iso

    def search_jobs(
        self,
        db_path: Path,
        query: JobSearchQuery,
        *,
        provider_mode: Literal["auto", "adzuna", "jooble", "jobsforce", "remotive"] = "auto",
        include_remote_supplement: bool = False,
        bypass_cache: bool = False,
    ) -> JobSearchOutcome:
        """Execute cached/live job search with transparent fallback if unconfigured or errored."""
        targets: list[ProviderName]
        if provider_mode == "auto":
            targets = [
                name
                for name in ("adzuna", "jooble")
                if name in self._providers and self._providers[name].is_configured()
            ]
            if include_remote_supplement and "remotive" in self._providers:
                targets.append("remotive")
        else:
            targets = [provider_mode]

        if not targets:
            cached = list_cached_vacancies(
                db_path,
                keywords=query.keywords,
                city=query.location,
                remote_only=query.remote_only,
                limit=query.results_per_page,
            )
            msg = (
                "Live Indian city job APIs (Adzuna / Jooble) are not configured. "
                "Add ADZUNA_APP_ID & ADZUNA_APP_KEY or JOOBLE_API_KEY in .env / "
                ".streamlit/secrets.toml, or select `jobsforce` (public Indian IT) or "
                "`remotive` (remote IT) to query live zero-key feeds."
            )
            if cached:
                msg += f" Showing {len(cached)} previously cached verified listings."
            return JobSearchOutcome(
                status="unconfigured_fallback",
                status_message=msg,
                vacancies=tuple(cached),
                cache_hit=bool(cached),
            )

        collected: list[NormalizedVacancy] = []
        queried_names: list[str] = []
        attributions: list[dict[str, str]] = []
        errors: list[str] = []
        any_live = False
        any_cache = False
        latest_fetch: str | None = None
        total_avail_sum: int | None = None

        attr_map = {
            "adzuna": {"text": "Jobs by Adzuna", "url": "https://www.adzuna.in"},
            "jooble": {"text": "Jobs powered by Jooble India", "url": "https://in.jooble.org"},
            "jobsforce": {
                "text": "Open Indian IT listings via JobsForce India Public API",
                "url": "https://jobsforceindia.com/developers",
            },
            "remotive": {
                "text": "Remote IT listings by Remotive (24h delayed feed)",
                "url": "https://remotive.com",
            },
        }

        for pname in targets:
            provider = self._providers.get(pname)
            if provider is None:
                continue
            if not provider.is_configured():
                errors.append(f"{pname}: API credentials not configured.")
                continue

            if not bypass_cache:
                cached_hit = self._get_cached_search(db_path, pname, query)
                if cached_hit is not None:
                    c_vacs, c_fetched = cached_hit
                    collected.extend(c_vacs)
                    queried_names.append(pname)
                    attributions.append(attr_map[pname])
                    any_cache = True
                    latest_fetch = max(latest_fetch or "", c_fetched)
                    continue

            # Check rate-limit guard before hitting external HTTP endpoint
            conn = get_connection(db_path, read_only=True)
            try:
                quota_ok = self._check_daily_quota_ok(conn, pname)
            finally:
                conn.close()

            if not quota_ok:
                self._log_api_call(
                    db_path,
                    provider_name=pname,
                    endpoint=f"{pname}/search",
                    http_status=429,
                    latency_ms=0,
                    success=False,
                    error_code="quota_guard",
                )
                errors.append(f"{pname}: local daily safety quota reached.")
                continue

            try:
                resp = provider.search(query)
                self._log_api_call(
                    db_path,
                    provider_name=pname,
                    endpoint=f"{pname}/search",
                    http_status=resp.http_status,
                    latency_ms=resp.latency_ms,
                    success=True,
                )
                fetched_iso = self._store_provider_response(db_path, pname, query, resp)
                collected.extend(resp.vacancies)
                queried_names.append(pname)
                attributions.append({"text": resp.attribution_text, "url": resp.attribution_url})
                any_live = True
                latest_fetch = max(latest_fetch or "", fetched_iso)
                if resp.total_available is not None:
                    total_avail_sum = (total_avail_sum or 0) + resp.total_available
            except ProviderNotConfiguredError as exc:
                errors.append(str(exc))
            except ProviderRateLimitError as exc:
                self._log_api_call(
                    db_path,
                    provider_name=pname,
                    endpoint=f"{pname}/search",
                    http_status=429,
                    latency_ms=None,
                    success=False,
                    error_code="http_429",
                )
                errors.append(str(exc))
            except ProviderTimeoutError as exc:
                self._log_api_call(
                    db_path,
                    provider_name=pname,
                    endpoint=f"{pname}/search",
                    http_status=None,
                    latency_ms=None,
                    success=False,
                    error_code="timeout",
                )
                errors.append(str(exc))
            except ProviderError as exc:
                self._log_api_call(
                    db_path,
                    provider_name=pname,
                    endpoint=f"{pname}/search",
                    http_status=None,
                    latency_ms=None,
                    success=False,
                    error_code="provider_error",
                )
                errors.append(str(exc))

        unique_vacs, removed_dups = deduplicate_vacancies(collected)

        if unique_vacs:
            status: SearchOutcomeStatus = "live" if any_live else "cached"
            msg = (
                f"Loaded {len(unique_vacs)} unique verified IT job listings "
                f"({'live' if any_live else 'cached'})."
            )
            if errors:
                msg += f" Note: {'; '.join(errors)}"
            return JobSearchOutcome(
                status=status,
                status_message=msg,
                providers_queried=tuple(queried_names),
                attributions=tuple(attributions),
                vacancies=unique_vacs,
                duplicates_removed=removed_dups,
                cache_hit=any_cache and not any_live,
                fetched_at=latest_fetch,
                total_available=total_avail_sum,
            )

        if errors:
            cached_fallback = list_cached_vacancies(
                db_path,
                keywords=query.keywords,
                city=query.location,
                remote_only=query.remote_only,
                limit=query.results_per_page,
            )
            err_msg = f"External job provider unavailable ({'; '.join(errors)})."
            if cached_fallback:
                err_msg += f" Showing {len(cached_fallback)} previously cached listings."
            return JobSearchOutcome(
                status="provider_error_fallback",
                status_message=err_msg,
                providers_queried=tuple(queried_names),
                attributions=tuple(attributions),
                vacancies=tuple(cached_fallback),
                cache_hit=bool(cached_fallback),
            )

        return JobSearchOutcome(
            status="no_results",
            status_message="No matching Indian IT vacancies were returned for this query.",
            providers_queried=tuple(queried_names),
            attributions=tuple(attributions),
            cache_hit=any_cache,
            fetched_at=latest_fetch,
            total_available=total_avail_sum or 0,
        )


def list_cached_vacancies(
    db_path: Path,
    *,
    keywords: str | None = None,
    city: str | None = None,
    remote_only: bool = False,
    verified_salary_only: bool = False,
    limit: int = 100,
) -> list[NormalizedVacancy]:
    """Query active stored vacancies from SQLite with parameterized filters."""
    safe_limit = max(1, min(int(limit), 500))
    now_iso = utc_now_iso()
    clauses = ["is_active = 1", "expires_at > ?"]
    params: list[Any] = [now_iso]

    if keywords and keywords.strip():
        like = f"%{keywords.strip().lower()}%"
        clauses.append("(LOWER(title) LIKE ? OR LOWER(description_snippet) LIKE ?)")
        params.extend([like, like])

    if city and city.strip() and city.strip() != "All":
        like_city = f"%{city.strip().lower()}%"
        clauses.append("(LOWER(COALESCE(city, '')) LIKE ? OR LOWER(location_raw) LIKE ?)")
        params.extend([like_city, like_city])

    if remote_only:
        clauses.append("is_remote = 1")
    if verified_salary_only:
        clauses.append("salary_verified = 1")

    where_sql = " AND ".join(clauses)
    params.append(safe_limit)

    conn = get_connection(db_path, read_only=True)
    try:
        rows = conn.execute(
            f"""
            SELECT * FROM job_vacancies
            WHERE {where_sql}
            ORDER BY fetched_at DESC, id DESC
            LIMIT ?;
            """,  # noqa: S608 - static SQL predicates with ? bindings
            params,
        ).fetchall()
        return [_row_to_vacancy(r) for r in rows]
    finally:
        conn.close()


def get_vacancy_analytics_summary(db_path: Path) -> dict[str, Any]:
    """Return real vacancy counts by city/provider and strictly verified-only salary stats."""
    now_iso = utc_now_iso()
    conn = get_connection(db_path, read_only=True)
    try:
        total_active = conn.execute(
            "SELECT COUNT(*) FROM job_vacancies WHERE is_active = 1 AND expires_at > ?;",
            (now_iso,),
        ).fetchone()[0]

        by_city = [
            dict(r)
            for r in conn.execute(
                """
                SELECT COALESCE(city, 'Unspecified India') AS city, COUNT(*) AS vacancy_count
                FROM job_vacancies
                WHERE is_active = 1 AND expires_at > ?
                GROUP BY COALESCE(city, 'Unspecified India')
                ORDER BY vacancy_count DESC, city ASC;
                """,
                (now_iso,),
            ).fetchall()
        ]

        by_provider = [
            dict(r)
            for r in conn.execute(
                """
                SELECT provider_name, COUNT(*) AS vacancy_count
                FROM job_vacancies
                WHERE is_active = 1 AND expires_at > ?
                GROUP BY provider_name
                ORDER BY vacancy_count DESC;
                """,
                (now_iso,),
            ).fetchall()
        ]

        sal_row = conn.execute(
            """
            SELECT
                COUNT(*) AS verified_count,
                AVG(salary_min) AS avg_min_inr,
                AVG(salary_max) AS avg_max_inr,
                MIN(salary_min) AS min_inr,
                MAX(salary_max) AS max_inr
            FROM job_vacancies
            WHERE is_active = 1
              AND expires_at > ?
              AND salary_verified = 1
              AND salary_currency = 'INR'
              AND salary_period = 'annual';
            """,
            (now_iso,),
        ).fetchone()

        verified_sal_count = int(sal_row["verified_count"]) if sal_row else 0
        salary_stats = (
            {
                "verified_count": verified_sal_count,
                "currency": "INR",
                "period": "annual",
                "avg_min_inr": round(float(sal_row["avg_min_inr"]), 2)
                if sal_row["avg_min_inr"] is not None
                else None,
                "avg_max_inr": round(float(sal_row["avg_max_inr"]), 2)
                if sal_row["avg_max_inr"] is not None
                else None,
                "min_inr": float(sal_row["min_inr"]) if sal_row["min_inr"] is not None else None,
                "max_inr": float(sal_row["max_inr"]) if sal_row["max_inr"] is not None else None,
            }
            if verified_sal_count > 0
            else None
        )

        return {
            "total_active_vacancies": int(total_active),
            "by_city": by_city,
            "by_provider": by_provider,
            "verified_salary_stats": salary_stats,
        }
    finally:
        conn.close()


def get_api_usage_summary(db_path: Path) -> list[dict[str, Any]]:
    """Return provider API usage and error telemetry for Module 10 Admin Dashboard."""
    conn = get_connection(db_path, read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT
                provider_name,
                COUNT(*) AS total_calls,
                SUM(CASE WHEN success = 1 THEN 1 ELSE 0 END) AS successful_calls,
                SUM(CASE WHEN success = 0 THEN 1 ELSE 0 END) AS failed_calls,
                ROUND(AVG(latency_ms), 1) AS avg_latency_ms,
                MAX(requested_at) AS last_called_at
            FROM api_usage_log
            GROUP BY provider_name
            ORDER BY provider_name ASC;
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def clear_vacancy_cache(db_path: Path, *, expired_only: bool = False) -> int:
    """Clear cached searches and vacancies (used in Module 11 Admin Data Management)."""
    now_iso = utc_now_iso()
    with transaction(db_path) as conn:
        if expired_only:
            conn.execute("DELETE FROM job_search_cache WHERE expires_at <= ?;", (now_iso,))
            cur = conn.execute("DELETE FROM job_vacancies WHERE expires_at <= ?;", (now_iso,))
            return int(cur.rowcount)
        conn.execute("DELETE FROM job_search_cache;")
        cur = conn.execute("DELETE FROM job_vacancies;")
        return int(cur.rowcount)


def score_vacancy_skill_overlap(
    vacancy: NormalizedVacancy,
    candidate_skills: Sequence[str],
) -> tuple[str, ...]:
    """Return candidate skills cleanly matched inside vacancy title or snippet."""
    if not candidate_skills:
        return ()
    haystack = f"{vacancy.title} {vacancy.description_snippet}"
    matched: list[str] = []
    seen_low: set[str] = set()
    for raw in candidate_skills:
        skill = " ".join(str(raw).strip().split())
        if not skill:
            continue
        low = skill.casefold()
        if low in seen_low:
            continue
        # Strip ESCO parenthetical qualifier when matching job descriptions
        core = re.sub(r"\s*\([^)]*\)$", "", skill).strip() or skill
        pattern_text = re.escape(core)
        flags = 0 if len(core) <= 2 else re.IGNORECASE
        regex = re.compile(rf"(?<![A-Za-z0-9]){pattern_text}(?![A-Za-z0-9])", flags)
        if regex.search(haystack):
            seen_low.add(low)
            matched.append(skill)
    return tuple(sorted(matched, key=str.casefold))


def score_vacancy_skill_gaps(
    vacancy: NormalizedVacancy,
    candidate_skills: Sequence[str],
    reference_skills: Sequence[str],
) -> tuple[str, ...]:
    """Return reference skills mentioned in a vacancy that are missing from candidate_skills."""
    if not reference_skills:
        return ()
    have_low = {
        re.sub(r"\s*\([^)]*\)$", "", str(s).strip()).strip().casefold()
        for s in candidate_skills
        if str(s).strip()
    }
    haystack = f"{vacancy.title} {vacancy.description_snippet}"
    missing: list[str] = []
    seen_low: set[str] = set()
    for raw in reference_skills:
        skill = " ".join(str(raw).strip().split())
        if not skill:
            continue
        core = re.sub(r"\s*\([^)]*\)$", "", skill).strip() or skill
        low = core.casefold()
        if low in have_low or low in seen_low or len(core) < 2:
            continue
        flags = 0 if len(core) <= 2 else re.IGNORECASE
        regex = re.compile(rf"(?<![A-Za-z0-9]){re.escape(core)}(?![A-Za-z0-9])", flags)
        if regex.search(haystack):
            seen_low.add(low)
            missing.append(skill)
    return tuple(sorted(missing, key=str.casefold))
