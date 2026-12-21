"""Job search orchestration with SQLite caching, rate-limit guards, dedup, and fallback."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict

from careerlens.config import AppSettings
from careerlens.db.connection import (
    DbConnection,
    DbContext,
    DbTarget,
    sql_iso_date_expr,
    transaction,
)
from careerlens.providers.adzuna import AdzunaIndiaProvider
from careerlens.providers.ashby import AshbyJobBoardProvider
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
    is_valid_http_url,
)
from careerlens.providers.company_feeds import OfficialCompanyFeedsProvider
from careerlens.providers.greenhouse import GreenhouseJobBoardProvider
from careerlens.providers.jobsforce import JobsForceIndiaProvider
from careerlens.providers.jooble import JoobleIndiaProvider
from careerlens.providers.lever import LeverPostingsProvider
from careerlens.providers.remotive import RemotiveRemoteProvider
from careerlens.providers.unstop import UnstopInternshipsProvider
from careerlens.security.audit import utc_now_iso

SearchOutcomeStatus = Literal[
    "live",
    "cached",
    "unconfigured_fallback",
    "provider_error_fallback",
    "no_results",
]

ProviderSearchMode = Literal[
    "auto",
    "all_public_india",
    "internships_india",
    "company_feeds",
    "adzuna",
    "jooble",
    "jobsforce",
    "remotive",
    "greenhouse",
    "lever",
    "ashby",
    "unstop",
]

# Conservative daily/minute ceilings below upstream free-tier caps
_DAILY_CALL_CAPS: dict[ProviderName, int] = {
    "adzuna": 240,
    "jooble": 95,
    "remotive": 4,
    "jobsforce": 100,
    "greenhouse": 120,
    "lever": 120,
    "ashby": 120,
    "unstop": 100,
    "company_feeds": 150,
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


def _row_to_vacancy(row: Mapping[str, Any]) -> NormalizedVacancy:
    keys = set(row.keys())
    req_skills = tuple(json.loads(row["required_skills_json"] or "[]")) if "required_skills_json" in keys else ()
    pref_skills = tuple(json.loads(row["preferred_skills_json"] or "[]")) if "preferred_skills_json" in keys else ()
    city_aliases = tuple(json.loads(row["city_aliases_json"] or "[]")) if "city_aliases_json" in keys else ()
    raw_lva = row["last_verified_at"] if "last_verified_at" in keys else None
    lva_str = raw_lva.isoformat(timespec="seconds") if isinstance(raw_lva, datetime) else raw_lva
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
        apply_url=str(row["apply_url"] or row["redirect_url"]) if "apply_url" in keys else str(row["redirect_url"]),
        work_mode=str(row["work_mode"] or "unspecified") if "work_mode" in keys else "unspecified",
        employment_type=str(row["employment_type"] or "unspecified") if "employment_type" in keys else "unspecified",
        experience_tier=str(row["experience_tier"] or "unspecified") if "experience_tier" in keys else "unspecified",
        experience_min_years=row["experience_min_years"] if "experience_min_years" in keys else None,
        experience_max_years=row["experience_max_years"] if "experience_max_years" in keys else None,
        education_req=row["education_req"] if "education_req" in keys else None,
        required_skills=req_skills,
        preferred_skills=pref_skills,
        valid_through=row["valid_through"] if "valid_through" in keys else None,
        last_verified_at=lva_str,
        availability_status=str(row["availability_status"] or "active") if "availability_status" in keys else "active",
        city_aliases=city_aliases,
        company_domain=row["company_domain"] if "company_domain" in keys else None,
        compensation_status=str(row["compensation_status"] or "not_disclosed") if "compensation_status" in keys else "not_disclosed",
        compensation_type=str(row["compensation_type"] or "unknown") if "compensation_type" in keys else "unknown",
        compensation_raw_text=str(row["compensation_raw_text"] or "") if "compensation_raw_text" in keys else "",
        compensation_source=str(row["compensation_source"] or "") if "compensation_source" in keys else "",
        stipend_monthly_inr=row["stipend_monthly_inr"] if "stipend_monthly_inr" in keys else None,
        eligible_degrees=tuple(json.loads(row["eligible_degrees_json"] or "[]")) if "eligible_degrees_json" in keys else (),
        eligible_branches=tuple(json.loads(row["eligible_branches_json"] or "[]")) if "eligible_branches_json" in keys else (),
        eligible_grad_years=tuple(int(y) for y in json.loads(row["eligible_grad_years_json"] or "[]")) if "eligible_grad_years_json" in keys else (),
        current_academic_year=row["current_academic_year"] if "current_academic_year" in keys else None,
        min_cgpa=row["min_cgpa"] if "min_cgpa" in keys else None,
        university_nomination_required=(
            None
            if ("university_nomination_required" not in keys or row["university_nomination_required"] is None)
            else bool(row["university_nomination_required"])
        ),
        duration_text=row["duration_text"] if "duration_text" in keys else None,
        start_date_text=row["start_date_text"] if "start_date_text" in keys else None,
        application_deadline=row["application_deadline"] if "application_deadline" in keys else None,
        safety_status=str(row["safety_status"] or "no_fee_unverified_portal") if "safety_status" in keys else "no_fee_unverified_portal",
        safety_flags=tuple(json.loads(row["safety_flags_json"] or "[]")) if "safety_flags_json" in keys else (),
        fee_status=str(row["fee_status"] or "unknown") if "fee_status" in keys else "unknown",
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
        self._providers: dict[ProviderName, BaseJobProvider] = (
            dict(providers)
            if providers is not None
            else {
                "adzuna": AdzunaIndiaProvider(settings),
                "jooble": JoobleIndiaProvider(settings),
                "jobsforce": JobsForceIndiaProvider(settings),
                "remotive": RemotiveRemoteProvider(settings),
                "greenhouse": GreenhouseJobBoardProvider(settings),
                "lever": LeverPostingsProvider(settings),
                "ashby": AshbyJobBoardProvider(settings),
                "unstop": UnstopInternshipsProvider(settings),
                "company_feeds": OfficialCompanyFeedsProvider(settings),
            }
        )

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

    def _check_daily_quota_ok(self, conn: DbConnection, provider_name: ProviderName) -> bool:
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
        db_path: DbTarget,
        *,
        provider_name: ProviderName,
        endpoint: str,
        http_status: int | None,
        latency_ms: int | None,
        success: bool,
        error_code: str | None = None,
    ) -> None:
        with transaction(db_path, context=DbContext(system_scope=True)) as conn:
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
                    bool(success),
                    error_code,
                    utc_now_iso(),
                ),
            )

    def _get_cached_search(
        self,
        db_path: DbTarget,
        provider_name: ProviderName,
        query: JobSearchQuery,
    ) -> tuple[tuple[NormalizedVacancy, ...], str] | None:
        q_hash = _compute_query_hash(provider_name, query)
        now_iso = utc_now_iso()
        with transaction(db_path, read_only=True) as conn:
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

            raw_fetched = cache_row["fetched_at"]
            fetched_str = (
                raw_fetched.isoformat(timespec="seconds")
                if isinstance(raw_fetched, datetime)
                else str(raw_fetched)
            )
            ext_ids = json.loads(cache_row["vacancy_ids_json"] or "[]")
            if not ext_ids:
                return (), fetched_str

            placeholders = ", ".join("?" for _ in ext_ids)
            rows = conn.execute(
                f"""
                SELECT * FROM job_vacancies
                WHERE provider_name = ? AND external_job_id IN ({placeholders})
                  AND is_active = TRUE;
                """,  # noqa: S608 - fixed '?' placeholder count matching ext_ids length
                [provider_name, *ext_ids],
            ).fetchall()
            by_id = {str(r["external_job_id"]): _row_to_vacancy(r) for r in rows}
            ordered = tuple(by_id[eid] for eid in ext_ids if eid in by_id)
            return ordered, fetched_str

    def _store_provider_response(
        self,
        db_path: DbTarget,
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

        with transaction(db_path, context=DbContext(system_scope=True)) as conn:
            if response.vacancies:
                conn.executemany(
                    """
                    INSERT INTO job_vacancies (
                        provider_name, external_job_id, dedup_hash, title, company_name,
                        location_raw, city, state, country, is_remote, category_tag,
                        description_snippet, salary_min, salary_max, salary_currency,
                        salary_period, salary_is_predicted, salary_verified,
                        contract_type, posted_at, redirect_url, raw_payload_hash,
                        fetched_at, expires_at, is_active,
                        apply_url, work_mode, employment_type, experience_tier,
                        experience_min_years, experience_max_years, education_req,
                        required_skills_json, preferred_skills_json, valid_through,
                        last_verified_at, availability_status, city_aliases_json, company_domain,
                        compensation_status, compensation_type, compensation_raw_text,
                        compensation_source, stipend_monthly_inr, eligible_degrees_json,
                        eligible_branches_json, eligible_grad_years_json, current_academic_year,
                        min_cgpa, university_nomination_required, duration_text,
                        start_date_text, application_deadline, safety_status,
                        safety_flags_json, fee_status
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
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
                        is_active = TRUE,
                        apply_url = excluded.apply_url,
                        work_mode = excluded.work_mode,
                        employment_type = excluded.employment_type,
                        experience_tier = excluded.experience_tier,
                        experience_min_years = excluded.experience_min_years,
                        experience_max_years = excluded.experience_max_years,
                        education_req = excluded.education_req,
                        required_skills_json = excluded.required_skills_json,
                        preferred_skills_json = excluded.preferred_skills_json,
                        valid_through = excluded.valid_through,
                        last_verified_at = excluded.last_verified_at,
                        availability_status = excluded.availability_status,
                        city_aliases_json = excluded.city_aliases_json,
                        company_domain = excluded.company_domain,
                        compensation_status = excluded.compensation_status,
                        compensation_type = excluded.compensation_type,
                        compensation_raw_text = excluded.compensation_raw_text,
                        compensation_source = excluded.compensation_source,
                        stipend_monthly_inr = excluded.stipend_monthly_inr,
                        eligible_degrees_json = excluded.eligible_degrees_json,
                        eligible_branches_json = excluded.eligible_branches_json,
                        eligible_grad_years_json = excluded.eligible_grad_years_json,
                        current_academic_year = excluded.current_academic_year,
                        min_cgpa = excluded.min_cgpa,
                        university_nomination_required = excluded.university_nomination_required,
                        duration_text = excluded.duration_text,
                        start_date_text = excluded.start_date_text,
                        application_deadline = excluded.application_deadline,
                        safety_status = excluded.safety_status,
                        safety_flags_json = excluded.safety_flags_json,
                        fee_status = excluded.fee_status;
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
                            bool(v.is_remote),
                            v.category_tag,
                            v.description_snippet,
                            v.salary_min,
                            v.salary_max,
                            v.salary_currency,
                            v.salary_period,
                            (
                                None
                                if v.salary_is_predicted is None
                                else bool(v.salary_is_predicted)
                            ),
                            bool(v.salary_verified),
                            v.contract_type,
                            v.posted_at,
                            v.redirect_url,
                            v.raw_payload_hash,
                            now_iso,
                            expires_iso,
                            v.apply_url or v.redirect_url,
                            v.work_mode,
                            v.employment_type,
                            v.experience_tier,
                            v.experience_min_years,
                            v.experience_max_years,
                            v.education_req,
                            json.dumps(list(v.required_skills)),
                            json.dumps(list(v.preferred_skills)),
                            v.valid_through,
                            v.last_verified_at or now_iso,
                            v.availability_status,
                            json.dumps(list(v.city_aliases)),
                            v.company_domain,
                            v.compensation_status,
                            v.compensation_type,
                            v.compensation_raw_text,
                            v.compensation_source,
                            v.stipend_monthly_inr,
                            json.dumps(list(v.eligible_degrees)),
                            json.dumps(list(v.eligible_branches)),
                            json.dumps(list(v.eligible_grad_years)),
                            v.current_academic_year,
                            v.min_cgpa,
                            (
                                None
                                if v.university_nomination_required is None
                                else bool(v.university_nomination_required)
                            ),
                            v.duration_text,
                            v.start_date_text,
                            v.application_deadline,
                            v.safety_status,
                            json.dumps(list(v.safety_flags)),
                            v.fee_status,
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
        db_path: DbTarget,
        query: JobSearchQuery,
        *,
        provider_mode: ProviderSearchMode = "auto",
        include_remote_supplement: bool = False,
        bypass_cache: bool = False,
    ) -> JobSearchOutcome:
        """Execute cached/live job search with transparent fallback if unconfigured or errored."""
        targets: list[ProviderName]
        if provider_mode == "internships_india":
            order: tuple[ProviderName, ...] = (
                "unstop",
                "greenhouse",
                "lever",
                "ashby",
                "company_feeds",
                "jobsforce",
                "adzuna",
                "jooble",
                "remotive",
            )
            targets = [
                name
                for name in order
                if name in self._providers and self._providers[name].is_configured()
            ]
        elif provider_mode in {"auto", "all_public_india"}:
            allow_remotive = (
                include_remote_supplement
                or query.remote_only
                or not query.location.strip()
                or query.location.strip().lower() in {"all", "all india", "india", "remote"}
            )
            targets = [
                name
                for name in ("company_feeds", "jobsforce", "unstop", "greenhouse", "lever", "ashby", "adzuna", "jooble", "remotive")
                if name in self._providers
                and self._providers[name].is_configured()
                and (name != "remotive" or allow_remotive)
            ]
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
                "Live job search is temporarily unavailable. Please try again later."
                if provider_mode in {"auto", "all_public_india"}
                else f"Provider '{provider_mode}' is not configured."
            )
            if cached:
                msg += f" Showing {len(cached)} previously saved listings."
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
            "greenhouse": {
                "text": "Official Employer Boards via Greenhouse Public API",
                "url": "https://developers.greenhouse.io/job-board.html",
            },
            "lever": {
                "text": "Official Employer Postings via Lever Public API",
                "url": "https://github.com/Lever/postings-api",
            },
            "ashby": {
                "text": "Direct Company Boards via Ashby Public API (includeCompensation=true)",
                "url": "https://developers.ashbyhq.com/docs/public-job-posting-api",
            },
            "unstop": {
                "text": "Live India Student Internships via Unstop Public API",
                "url": "https://unstop.com/internships",
            },
            "company_feeds": {
                "text": "Official Company Career Feeds (Amazon, AWS, Oracle, AMD, Freshworks, Adobe)",
                "url": "https://www.amazon.jobs/en/locations/india",
            },
        }

        live_targets: list[tuple[ProviderName, BaseJobProvider]] = []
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
            with transaction(db_path, read_only=True) as conn:
                quota_ok = self._check_daily_quota_ok(conn, pname)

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
            live_targets.append((pname, provider))

        def _exec_live(
            pname: ProviderName, provider: BaseJobProvider
        ) -> tuple[ProviderName, ProviderSearchResponse | None, Exception | None]:
            try:
                return pname, provider.search(query), None
            except Exception as exc:
                return pname, None, exc

        live_results: list[tuple[ProviderName, ProviderSearchResponse | None, Exception | None]] = []
        if len(live_targets) == 1:
            live_results.append(_exec_live(*live_targets[0]))
        elif len(live_targets) > 1:
            with ThreadPoolExecutor(max_workers=len(live_targets)) as pool:
                futs = [pool.submit(_exec_live, pn, pv) for pn, pv in live_targets]
                for fut in as_completed(futs):
                    live_results.append(fut.result())

        for pname, resp, exc in live_results:
            if resp is not None:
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
            elif isinstance(exc, ProviderNotConfiguredError):
                errors.append(str(exc))
            elif isinstance(exc, ProviderRateLimitError):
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
            elif isinstance(exc, ProviderTimeoutError):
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
            elif isinstance(exc, ProviderError):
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
            msg = f"Found {len(unique_vacs)} live Indian IT job opportunities."
            if errors and provider_mode not in {"auto", "all_public_india"}:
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
            err_msg = (
                "Live job search is temporarily unavailable. Please try again later."
                if provider_mode in {"auto", "all_public_india"}
                else f"External job provider unavailable ({'; '.join(errors)})."
            )
            if cached_fallback and provider_mode not in {"auto", "all_public_india"}:
                err_msg += f" Showing {len(cached_fallback)} previously cached listings."
            elif cached_fallback:
                return JobSearchOutcome(
                    status="cached",
                    status_message=f"Showing {len(cached_fallback)} matching saved job opportunities.",
                    providers_queried=tuple(queried_names),
                    attributions=tuple(attributions),
                    vacancies=tuple(cached_fallback),
                    cache_hit=True,
                )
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


_CLOSED_JOB_PHRASES: tuple[str, ...] = (
    "no longer accepting applications",
    "job is no longer open",
    "this job is no longer available",
    "position has been filled",
    "job has expired",
    "posting has expired",
    "page not found",
)


def prune_expired_vacancies(db_path: DbTarget) -> int:
    """Mark expired or past-valid_through vacancies inactive cleanly."""
    now_iso = utc_now_iso()
    today_date = now_iso[:10]
    with transaction(db_path, context=DbContext(system_scope=True)) as conn:
        cur = conn.execute(
            """
            UPDATE job_vacancies
            SET is_active = FALSE, availability_status = 'expired'
            WHERE is_active = TRUE
              AND (
                  expires_at <= ?
                  OR (valid_through IS NOT NULL AND valid_through != '' AND SUBSTR(valid_through, 1, 10) < ?)
              );
            """,
            (now_iso, today_date),
        )
        return int(cur.rowcount)


def verify_vacancy_application_url(
    db_path: DbTarget,
    *,
    provider_name: str,
    external_job_id: str,
    url: str,
    timeout_seconds: float = 6.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Verify outbound apply/job URL and flag confirmed withdrawn/closed postings."""
    now_iso = utc_now_iso()
    if not is_valid_http_url(url):
        with transaction(db_path, context=DbContext(system_scope=True)) as conn:
            conn.execute(
                """
                UPDATE job_vacancies
                SET last_verified_at = ?, availability_status = 'unverified'
                WHERE provider_name = ? AND external_job_id = ?;
                """,
                (now_iso, provider_name, external_job_id),
            )
        return {"reachable": False, "status_code": None, "availability_status": "unverified", "note": "Invalid URL format."}

    status_code: int | None = None
    avail = "active"
    note = "HTTP 200 OK (note: external portal reachability does not guarantee applications remain open on employer ATS)."
    try:
        with httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=True,
            transport=transport,
            trust_env=False,
        ) as client:
            resp = client.get(url)
            status_code = resp.status_code
            if status_code in {404, 410}:
                avail = "expired"
                note = f"HTTP {status_code}: posting no longer found (marked expired)."
            elif status_code >= 400:
                avail = "unverified"
                note = f"HTTP {status_code}: could not confirm posting status."
            else:
                body_low = (resp.text or "")[:6000].lower()
                if any(phrase in body_low for phrase in _CLOSED_JOB_PHRASES):
                    avail = "withdrawn"
                    note = "Target page explicitly states posting is closed or filled."
    except httpx.HTTPError as exc:
        avail = "unverified"
        note = f"Verification check unreachable: {exc}"

    is_active_flag = avail not in {"expired", "withdrawn"}
    with transaction(db_path, context=DbContext(system_scope=True)) as conn:
        conn.execute(
            """
            UPDATE job_vacancies
            SET last_verified_at = ?, availability_status = ?, is_active = ?
            WHERE provider_name = ? AND external_job_id = ?;
            """,
            (now_iso, avail, is_active_flag, provider_name, external_job_id),
        )
    return {
        "reachable": avail == "active",
        "status_code": status_code,
        "availability_status": avail,
        "note": note,
        "checked_at": now_iso,
    }


def list_cached_vacancies(
    db_path: DbTarget,
    *,
    keywords: str | None = None,
    city: str | None = None,
    cities: Sequence[str] | None = None,
    work_mode: str | None = None,
    employment_type: str | None = None,
    experience_tier: str | None = None,
    company_name: str | None = None,
    remote_only: bool = False,
    verified_salary_only: bool = False,
    paid_stipend_only: bool = False,
    min_stipend_inr: float | None = None,
    include_unreviewed: bool = False,
    limit: int = 100,
) -> list[NormalizedVacancy]:
    """Query active stored vacancies with safety, stipend & multi-city filters."""
    safe_limit = max(1, min(int(limit), 500))
    now_iso = utc_now_iso()
    today_date = now_iso[:10]
    clauses = [
        "is_active = TRUE",
        "expires_at > ?",
        "COALESCE(availability_status, 'active') NOT IN ('expired', 'withdrawn')",
        "(valid_through IS NULL OR valid_through = '' OR SUBSTR(valid_through, 1, 10) >= ?)",
    ]
    if not include_unreviewed:
        clauses.append(
            "COALESCE(safety_status, 'no_fee_unverified_portal') NOT IN ('blocked_fee_required', 'pending_admin_review')"
        )
        clauses.append("COALESCE(fee_status, 'unknown') != 'fee_required'")
    params: list[Any] = [now_iso, today_date]

    if keywords and keywords.strip():
        like = f"%{keywords.strip().lower()}%"
        clauses.append(
            "(LOWER(title) LIKE ? OR LOWER(description_snippet) LIKE ? OR LOWER(company_name) LIKE ?)"
        )
        params.extend([like, like, like])

    target_cities = [c.strip() for c in (cities or ()) if c and c.strip() and c.strip() not in {"All", "All India"}]
    if city and city.strip() and city.strip() not in {"All", "All India"} and city.strip() not in target_cities:
        target_cities.append(city.strip())

    if target_cities:
        city_clauses: list[str] = []
        for tc in target_cities:
            like_c = f"%{tc.lower()}%"
            city_clauses.append(
                "(LOWER(COALESCE(city, '')) LIKE ? OR LOWER(location_raw) LIKE ? OR LOWER(COALESCE(city_aliases_json, '[]')) LIKE ?)"
            )
            params.extend([like_c, like_c, like_c])
        clauses.append("(" + " OR ".join(city_clauses) + ")")

    if remote_only or (work_mode and work_mode.strip().lower() == "remote"):
        clauses.append("(is_remote = TRUE OR work_mode = 'remote')")
    elif work_mode and work_mode.strip().lower() not in {"", "all", "any"}:
        clauses.append("work_mode = ?")
        params.append(work_mode.strip().lower())

    if employment_type and employment_type.strip().lower() not in {"", "all", "any"}:
        clauses.append("employment_type = ?")
        params.append(employment_type.strip().lower())

    if experience_tier and experience_tier.strip().lower() not in {"", "all", "any"}:
        clauses.append("experience_tier = ?")
        params.append(experience_tier.strip().lower())

    if company_name and company_name.strip() and company_name.strip() != "All":
        comp_low = company_name.strip().lower()
        if comp_low == "amazon":
            clauses.append(
                "(LOWER(company_name) = 'amazon' OR (LOWER(company_name) LIKE '%amazon%' AND LOWER(company_name) NOT LIKE '%aws%' AND LOWER(company_name) NOT LIKE '%web services%'))"
            )
        elif comp_low in {"aws", "amazon web services", "amazon web services (aws)"}:
            clauses.append(
                "(LOWER(company_name) LIKE '%amazon web services%' OR LOWER(company_name) LIKE '%aws%')"
            )
        else:
            clauses.append("LOWER(company_name) LIKE ?")
            params.append(f"%{comp_low}%")

    if verified_salary_only:
        clauses.append("salary_verified = TRUE")
    if paid_stipend_only:
        clauses.append("COALESCE(compensation_status, 'not_disclosed') IN ('confirmed_paid', 'paid_undisclosed')")
    if min_stipend_inr is not None and min_stipend_inr > 0:
        clauses.append("stipend_monthly_inr IS NOT NULL AND stipend_monthly_inr >= ?")
        params.append(float(min_stipend_inr))

    where_sql = " AND ".join(clauses)
    params.append(safe_limit)

    with transaction(db_path, read_only=True) as conn:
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


def list_flagged_internships_for_admin(
    db_path: DbTarget,
    *,
    limit: int = 100,
) -> list[NormalizedVacancy]:
    """Return fee-blocked or suspicious listings held from student feeds for admin review."""
    safe_limit = max(1, min(int(limit), 300))
    with transaction(db_path, read_only=True) as conn:
        rows = conn.execute(
            """
            SELECT * FROM job_vacancies
            WHERE is_active = TRUE
              AND (
                  COALESCE(safety_status, '') IN ('blocked_fee_required', 'pending_admin_review')
                  OR COALESCE(fee_status, '') = 'fee_required'
              )
            ORDER BY fetched_at DESC, id DESC
            LIMIT ?;
            """,
            (safe_limit,),
        ).fetchall()
        return [_row_to_vacancy(r) for r in rows]


def get_internship_source_metrics(db_path: DbTarget) -> dict[str, dict[str, Any]]:
    """Aggregate live retrieved, paid, unknown-stipend, and last-fetch timestamps per source."""
    now_iso = utc_now_iso()
    today_date = now_iso[:10]
    with transaction(db_path, read_only=True) as conn:
        rows = conn.execute(
            """
            SELECT
                provider_name,
                COUNT(*) AS total_count,
                SUM(CASE WHEN employment_type = 'internship' THEN 1 ELSE 0 END) AS intern_count,
                SUM(CASE WHEN employment_type = 'internship' AND COALESCE(compensation_status, '') IN ('confirmed_paid', 'paid_undisclosed') THEN 1 ELSE 0 END) AS paid_intern_count,
                SUM(CASE WHEN employment_type = 'internship' AND COALESCE(compensation_status, 'not_disclosed') = 'not_disclosed' THEN 1 ELSE 0 END) AS unknown_stipend_count,
                MAX(fetched_at) AS last_fetched_at
            FROM job_vacancies
            WHERE is_active = TRUE
              AND expires_at > ?
              AND COALESCE(availability_status, 'active') NOT IN ('expired', 'withdrawn')
              AND (valid_through IS NULL OR valid_through = '' OR SUBSTR(valid_through, 1, 10) >= ?)
            GROUP BY provider_name;
            """,
            (now_iso, today_date),
        ).fetchall()
        return {
            str(r["provider_name"]): {
                "total_count": int(r["total_count"] or 0),
                "intern_count": int(r["intern_count"] or 0),
                "paid_intern_count": int(r["paid_intern_count"] or 0),
                "unknown_stipend_count": int(r["unknown_stipend_count"] or 0),
                "last_fetched_at": r["last_fetched_at"],
            }
            for r in rows
        }


def get_vacancy_analytics_summary(
    db_path: DbTarget,
    *,
    reference_skills: Sequence[str] = (),
) -> dict[str, Any]:
    """Return observed provider coverage metrics strictly from active vacancies."""
    now_iso = utc_now_iso()
    today_date = now_iso[:10]
    active_where = (
        "is_active = TRUE AND expires_at > ? "
        "AND COALESCE(availability_status, 'active') NOT IN ('expired', 'withdrawn') "
        "AND (valid_through IS NULL OR valid_through = '' OR SUBSTR(valid_through, 1, 10) >= ?)"
    )
    with transaction(db_path, read_only=True) as conn:
        total_active = conn.execute(
            f"SELECT COUNT(*) FROM job_vacancies WHERE {active_where};",  # noqa: S608
            (now_iso, today_date),
        ).fetchone()[0]

        by_city = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT COALESCE(city, 'Unspecified India') AS city, COUNT(*) AS vacancy_count
                FROM job_vacancies
                WHERE {active_where}
                GROUP BY COALESCE(city, 'Unspecified India')
                ORDER BY vacancy_count DESC, city ASC;
                """,  # noqa: S608
                (now_iso, today_date),
            ).fetchall()
        ]

        by_provider = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT provider_name, COUNT(*) AS vacancy_count
                FROM job_vacancies
                WHERE {active_where}
                GROUP BY provider_name
                ORDER BY vacancy_count DESC;
                """,  # noqa: S608
                (now_iso, today_date),
            ).fetchall()
        ]

        by_company = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT company_name, COUNT(*) AS vacancy_count
                FROM job_vacancies
                WHERE {active_where}
                GROUP BY company_name
                ORDER BY vacancy_count DESC, company_name ASC
                LIMIT 15;
                """,  # noqa: S608
                (now_iso, today_date),
            ).fetchall()
        ]

        by_work_mode = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT COALESCE(work_mode, 'unspecified') AS work_mode, COUNT(*) AS vacancy_count
                FROM job_vacancies
                WHERE {active_where}
                GROUP BY COALESCE(work_mode, 'unspecified')
                ORDER BY vacancy_count DESC;
                """,  # noqa: S608
                (now_iso, today_date),
            ).fetchall()
        ]

        by_employment_type = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT COALESCE(employment_type, 'unspecified') AS employment_type, COUNT(*) AS vacancy_count
                FROM job_vacancies
                WHERE {active_where}
                GROUP BY COALESCE(employment_type, 'unspecified')
                ORDER BY vacancy_count DESC;
                """,  # noqa: S608
                (now_iso, today_date),
            ).fetchall()
        ]

        by_experience_tier = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT COALESCE(experience_tier, 'unspecified') AS experience_tier, COUNT(*) AS vacancy_count
                FROM job_vacancies
                WHERE {active_where}
                GROUP BY COALESCE(experience_tier, 'unspecified')
                ORDER BY vacancy_count DESC;
                """,  # noqa: S608
                (now_iso, today_date),
            ).fetchall()
        ]

        snapshot_expr = sql_iso_date_expr(conn, "fetched_at")
        by_snapshot_date = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT {snapshot_expr} AS snapshot_date, COUNT(*) AS vacancy_count
                FROM job_vacancies
                WHERE {active_where}
                GROUP BY {snapshot_expr}
                ORDER BY snapshot_date ASC;
                """,  # noqa: S608
                (now_iso, today_date),
            ).fetchall()
        ]

        active_rows = conn.execute(
            f"SELECT title, description_snippet, required_skills_json, preferred_skills_json FROM job_vacancies WHERE {active_where};",  # noqa: S608
            (now_iso, today_date),
        ).fetchall()

        skill_counts: dict[str, int] = {}
        ref_list = [str(s).strip() for s in reference_skills if str(s).strip()]
        for r in active_rows:
            matched_row_skills: set[str] = set()
            for col in ("required_skills_json", "preferred_skills_json"):
                if col in r.keys():
                    for sk in json.loads(r[col] or "[]"):
                        if sk:
                            matched_row_skills.add(str(sk))
            if not matched_row_skills and ref_list:
                hay = f"{r['title']} {r['description_snippet']}"
                hay_low = hay.lower()
                for sk in ref_list:
                    core = re.sub(r"\s*\([^)]*\)$", "", sk).strip()
                    low = core.casefold()
                    if len(core) >= 2 and low in hay_low and re.search(rf"(?<![A-Za-z0-9]){re.escape(core)}(?![A-Za-z0-9])", hay, 0 if len(core) <= 2 else re.IGNORECASE):
                        matched_row_skills.add(core)
            for sk in matched_row_skills:
                skill_counts[sk] = skill_counts.get(sk, 0) + 1

        top_requested_skills = [
            {"skill_name": k, "vacancy_count": v}
            for k, v in sorted(skill_counts.items(), key=lambda kv: (-kv[1], kv[0].casefold()))[:18]
        ]

        sal_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS verified_count,
                AVG(salary_min) AS avg_min_inr,
                AVG(salary_max) AS avg_max_inr,
                MIN(salary_min) AS min_inr,
                MAX(salary_max) AS max_inr
            FROM job_vacancies
            WHERE {active_where}
              AND salary_verified = TRUE
              AND salary_currency = 'INR'
              AND salary_period = 'annual';
            """,  # noqa: S608
            (now_iso, today_date),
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
            "by_company": by_company,
            "by_work_mode": by_work_mode,
            "by_employment_type": by_employment_type,
            "by_experience_tier": by_experience_tier,
            "by_snapshot_date": by_snapshot_date,
            "top_requested_skills": top_requested_skills,
            "verified_salary_stats": salary_stats,
        }


def get_api_usage_summary(db_path: DbTarget) -> list[dict[str, Any]]:
    """Return provider API usage and error telemetry for Module 10 Admin Dashboard."""
    with transaction(db_path, read_only=True, context=DbContext(role="admin")) as conn:
        rows = conn.execute(
            """
            SELECT
                provider_name,
                COUNT(*) AS total_calls,
                SUM(CASE WHEN success = TRUE THEN 1 ELSE 0 END) AS successful_calls,
                SUM(CASE WHEN success = FALSE THEN 1 ELSE 0 END) AS failed_calls,
                ROUND(AVG(latency_ms), 1) AS avg_latency_ms,
                MAX(requested_at) AS last_called_at
            FROM api_usage_log
            GROUP BY provider_name
            ORDER BY provider_name ASC;
            """
        ).fetchall()
        return [dict(r) for r in rows]


def clear_vacancy_cache(db_path: DbTarget, *, expired_only: bool = False) -> int:
    """Clear cached searches and vacancies (used in Module 11 Admin Data Management)."""
    now_iso = utc_now_iso()
    with transaction(db_path, context=DbContext(role="admin")) as conn:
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
    hay_low = haystack.lower()
    missing: list[str] = []
    seen_low: set[str] = set()
    for raw in reference_skills:
        skill = " ".join(str(raw).strip().split())
        if not skill:
            continue
        core = re.sub(r"\s*\([^)]*\)$", "", skill).strip() or skill
        low = core.casefold()
        if low in have_low or low in seen_low or len(core) < 2 or low not in hay_low:
            continue
        flags = 0 if len(core) <= 2 else re.IGNORECASE
        regex = re.compile(rf"(?<![A-Za-z0-9]){re.escape(core)}(?![A-Za-z0-9])", flags)
        if regex.search(haystack):
            seen_low.add(low)
            missing.append(skill)
    return tuple(sorted(missing, key=str.casefold))
