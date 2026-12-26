"""Lever Postings Public API adapter (zero-auth official ATS feeds for India IT)."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

import httpx

from careerlens.config import AppSettings
from careerlens.providers.base import (
    JobSearchQuery,
    NormalizedVacancy,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderSearchResponse,
    ProviderTimeoutError,
    compute_payload_hash,
    compute_vacancy_dedup_hash,
    extract_all_indian_cities_and_states,
    extract_experience_and_education,
    is_genuine_it_vacancy,
    is_india_or_remote_location,
    is_valid_http_url,
    normalize_employment_type,
    normalize_work_mode,
    strip_html_snippet,
)
from careerlens.providers.companies import VERIFIED_EMPLOYERS, VerifiedEmployer
from careerlens.providers.internship_intelligence import enrich_vacancy_internship_fields

LEVER_POSTINGS_URL = "https://api.lever.co/v0/postings/{token}"


def _epoch_ms_to_iso(raw_ms: Any) -> str | None:
    if raw_ms is None:
        return None
    try:
        secs = float(raw_ms) / 1000.0
        return datetime.fromtimestamp(secs, tz=UTC).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return None


class LeverPostingsProvider:
    """Queries official public Lever Postings JSON feeds for Indian IT roles."""

    provider_name = "lever"

    def __init__(
        self,
        settings: AppSettings,
        *,
        transport: httpx.BaseTransport | None = None,
        employers: tuple[VerifiedEmployer, ...] | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._employers = employers or tuple(
            e for e in VERIFIED_EMPLOYERS if e.feed_provider == "lever" and e.board_slug
        )

    def is_configured(self) -> bool:
        """Lever public postings endpoint requires no API keys."""
        return len(self._employers) > 0

    def search(
        self,
        query: JobSearchQuery,
        *,
        company_tokens: tuple[str, ...] | None = None,
    ) -> ProviderSearchResponse:
        """Fetch live Lever postings filtered cleanly to Indian locations and IT engineering."""
        targets = (
            tuple(
                e
                for e in self._employers
                if e.board_slug in set(company_tokens) or e.slug in set(company_tokens)
            )
            if company_tokens
            else self._employers
        )
        kw_low = query.keywords.strip().lower()
        explicit = tuple(
            e
            for e in targets
            if e.company_name.lower() in kw_low or e.slug in kw_low
        )
        if explicit and not company_tokens:
            targets = explicit

        loc_filter = query.location.strip().lower()
        filter_city: str | None = None
        if loc_filter and loc_filter not in {"all", "all india", "india", "remote"}:
            c_norm, _, _ = extract_all_indian_cities_and_states(loc_filter)
            filter_city = (c_norm or loc_filter).casefold()

        company_names_low = {e.company_name.lower() for e in targets}
        kw_tokens = [
            tok
            for tok in kw_low.split()
            if len(tok) >= 2
            and tok not in {"in", "at", "for", "and", "the", "india", "engineer", "developer"}
            and tok not in company_names_low
        ] or [
            tok
            for tok in kw_low.split()
            if len(tok) >= 2
            and tok not in {"in", "at", "for", "and", "the", "india"}
            and tok not in company_names_low
        ]

        started = time.perf_counter()
        collected: list[NormalizedVacancy] = []
        last_status = 200
        any_board_ok = False
        last_exc: Exception | None = None
        board_timeout = min(float(self._settings.http_timeout_seconds), 6.0)

        def _fetch_board(emp: Any) -> tuple[Any, int | None, list[Any] | None, Exception | None]:
            url = LEVER_POSTINGS_URL.format(token=emp.board_slug)
            try:
                with httpx.Client(
                    timeout=board_timeout,
                    transport=self._transport,
                    trust_env=False,
                ) as client:
                    resp = client.get(url, params={"mode": "json"})
            except httpx.HTTPError as exc:
                return emp, None, None, exc
            if resp.status_code == 429:
                return (
                    emp,
                    resp.status_code,
                    None,
                    ProviderRateLimitError(
                        f"Lever API rate limit reached for '{emp.board_slug}'."
                    ),
                )
            if resp.status_code == 404:
                return emp, resp.status_code, None, None
            if resp.status_code >= 400:
                return (
                    emp,
                    resp.status_code,
                    None,
                    ProviderResponseError(
                        f"Lever postings '{emp.board_slug}' error HTTP {resp.status_code}."
                    ),
                )
            try:
                raw_jobs = resp.json()
            except ValueError:
                return (
                    emp,
                    resp.status_code,
                    None,
                    ProviderResponseError(
                        f"Lever postings '{emp.board_slug}' returned invalid JSON."
                    ),
                )
            if not isinstance(raw_jobs, list):
                return emp, resp.status_code, None, None
            return emp, resp.status_code, raw_jobs, None

        if len(targets) <= 1:
            board_results = [_fetch_board(emp) for emp in targets]
        else:
            with ThreadPoolExecutor(max_workers=min(5, len(targets))) as pool:
                futs = [pool.submit(_fetch_board, emp) for emp in targets]
                board_results = [fut.result() for fut in futs]

        for emp, code, raw_jobs, exc in board_results:
            if code is not None:
                last_status = code
            if exc is not None:
                last_exc = exc
                continue
            if raw_jobs is None:
                continue
            any_board_ok = True
            if True:

                for item in raw_jobs:
                    if not isinstance(item, dict):
                        continue
                    ext_id = f"{emp.board_slug}:{item.get('id')}"
                    title = strip_html_snippet(str(item.get("text") or ""), max_len=160)
                    hosted_url = str(item.get("hostedUrl") or "").strip()
                    apply_url = str(item.get("applyUrl") or hosted_url).strip()
                    if not item.get("id") or not title or not is_valid_http_url(hosted_url):
                        continue

                    cats = item.get("categories") if isinstance(item.get("categories"), dict) else {}
                    all_locs = [
                        str(x).strip()
                        for x in (cats.get("allLocations") or [])
                        if str(x).strip()
                    ]
                    loc_raw = str(cats.get("location") or ", ".join(all_locs) or "").strip()
                    if not loc_raw and str(item.get("country") or "").upper() == "IN":
                        loc_raw = "India"
                    combined_loc = " ; ".join(dict.fromkeys([loc_raw, *all_locs]))
                    if not (
                        is_india_or_remote_location(combined_loc)
                        or str(item.get("country") or "").upper() == "IN"
                    ):
                        continue

                    dept = " / ".join(
                        p for p in (cats.get("department"), cats.get("team")) if p
                    )
                    lists_text = " ".join(
                        f"{lst.get('text', '')} {strip_html_snippet(lst.get('content'), max_len=500)}"
                        for lst in (item.get("lists") or [])
                        if isinstance(lst, dict)
                    )
                    desc_plain = strip_html_snippet(
                        f"{item.get('descriptionPlain') or ''} {lists_text} {item.get('additionalPlain') or ''}",
                        max_len=1400,
                    )

                    if not is_genuine_it_vacancy(
                        title,
                        department=dept,
                        category_tag=query.category,
                        description=desc_plain,
                    ):
                        continue

                    city, state, all_cities = extract_all_indian_cities_and_states(combined_loc)
                    w_mode = normalize_work_mode(
                        combined_loc,
                        explicit_mode=str(item.get("workplaceType") or ""),
                        title=title,
                        description=desc_plain,
                    )
                    is_remote = w_mode == "remote"
                    if is_remote and city is None:
                        city = "Remote (India-Eligible)"

                    if filter_city:
                        match_cities = {c.casefold() for c in [city or "", *all_cities] if c}
                        if (
                            filter_city not in match_cities
                            and filter_city not in combined_loc.lower()
                        ):
                            continue
                        for ac in all_cities:
                            if ac.casefold() == filter_city:
                                city = ac
                                break
                    if query.remote_only and not is_remote:
                        continue

                    if kw_tokens:
                        hay = f"{title} {dept} {desc_plain}".lower()
                        if not any(
                            re.search(rf"\b{re.escape(tok)}\b", hay) for tok in kw_tokens
                        ):
                            continue

                    emp_type = normalize_employment_type(
                        contract_raw=str(cats.get("commitment") or ""),
                        title=title,
                        description=desc_plain,
                    )
                    exp_tier, min_yrs, max_yrs, edu_req = extract_experience_and_education(
                        title, desc_plain, employment_type=emp_type
                    )

                    collected.append(
                        enrich_vacancy_internship_fields(
                            NormalizedVacancy(
                                provider_name="lever",
                                external_job_id=ext_id,
                                dedup_hash=compute_vacancy_dedup_hash(
                                    title, emp.company_name, city or loc_raw
                                ),
                                title=title,
                                company_name=emp.company_name,
                                location_raw=loc_raw or "India",
                                city=city,
                                state=state,
                                country="India",
                                is_remote=is_remote,
                                category_tag=dept or query.category or "IT & Engineering",
                                description_snippet=desc_plain,
                                contract_type=str(cats.get("commitment") or "") or None,
                                posted_at=_epoch_ms_to_iso(item.get("createdAt")),
                                redirect_url=hosted_url,
                                apply_url=apply_url if is_valid_http_url(apply_url) else hosted_url,
                                raw_payload_hash=compute_payload_hash(item),
                                work_mode=w_mode,
                                employment_type=emp_type,
                                experience_tier=exp_tier,
                                experience_min_years=min_yrs,
                                experience_max_years=max_yrs,
                                education_req=edu_req,
                                city_aliases=all_cities,
                                company_domain=emp.official_website,
                            ),
                            source_name="Lever Public Postings API",
                        )
                    )

        if not any_board_ok and last_exc is not None:
            if isinstance(last_exc, (ProviderRateLimitError, ProviderResponseError)):
                raise last_exc
            if isinstance(last_exc, httpx.TimeoutException):
                raise ProviderTimeoutError("Lever Postings API request timed out.") from last_exc
            raise ProviderResponseError(f"Lever HTTP transport error: {last_exc}") from last_exc

        # Interleave vacancies across employers so page 1 showcases multiple companies
        by_comp: dict[str, list[NormalizedVacancy]] = {}
        for v in collected:
            by_comp.setdefault(v.company_name, []).append(v)
        interleaved: list[NormalizedVacancy] = []
        idx_i = 0
        while True:
            added = False
            for comp_list in by_comp.values():
                if idx_i < len(comp_list):
                    interleaved.append(comp_list[idx_i])
                    added = True
            if not added:
                break
            idx_i += 1

        latency_ms = int((time.perf_counter() - started) * 1000)
        start = (query.page - 1) * query.results_per_page
        end = start + query.results_per_page
        paged = tuple(interleaved[start:end])

        return ProviderSearchResponse(
            provider_name="lever",
            total_available=len(interleaved),
            page=query.page,
            vacancies=paged,
            attribution_text="Official Employer Postings via Lever Public API",
            attribution_url="https://github.com/Lever/postings-api",
            http_status=last_status,
            latency_ms=latency_ms,
        )
