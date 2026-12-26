"""Greenhouse Job Board Public API adapter (zero-auth official ATS feeds for India IT)."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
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

GREENHOUSE_BOARD_URL = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"


class GreenhouseJobBoardProvider:
    """Queries official public Greenhouse Job Board JSON feeds for Indian IT roles."""

    provider_name = "greenhouse"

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
            e for e in VERIFIED_EMPLOYERS if e.feed_provider == "greenhouse" and e.board_slug
        )

    def is_configured(self) -> bool:
        """Greenhouse Job Board public endpoints require no API keys."""
        return len(self._employers) > 0

    def _select_target_employers(self, query: JobSearchQuery) -> tuple[VerifiedEmployer, ...]:
        """Choose relevant Indian-hiring Greenhouse boards without spamming every endpoint."""
        loc_low = query.location.strip().lower()
        kw_low = query.keywords.strip().lower()

        # Check if user explicitly named one of the verified companies in keywords
        explicit = tuple(
            e
            for e in self._employers
            if e.company_name.lower() in kw_low or e.slug in kw_low
        )
        if explicit:
            return explicit

        # Prioritize Indian fintech/product & major R&D centers matching location if given
        if loc_low and loc_low not in {"all", "all india", "india", "remote"}:
            city_norm, _, _ = extract_all_indian_cities_and_states(loc_low)
            target_city = (city_norm or loc_low).lower()
            matching = tuple(
                e
                for e in self._employers
                if any(target_city in h.lower() for h in e.indian_hubs)
            )
            if matching:
                return matching[:4]

        return self._employers[:4]

    def search(
        self,
        query: JobSearchQuery,
        *,
        board_tokens: tuple[str, ...] | None = None,
    ) -> ProviderSearchResponse:
        """Fetch live Greenhouse postings across verified boards filtered strictly to India IT."""
        targets = (
            tuple(
                e
                for e in self._employers
                if e.board_slug in set(board_tokens) or e.slug in set(board_tokens)
            )
            if board_tokens
            else self._select_target_employers(query)
        )

        started = time.perf_counter()
        collected: list[NormalizedVacancy] = []
        last_status = 200
        loc_filter = query.location.strip().lower()
        filter_city = None
        if loc_filter and loc_filter not in {"all", "all india", "india", "remote"}:
            c_norm, _, _ = extract_all_indian_cities_and_states(loc_filter)
            filter_city = (c_norm or loc_filter).casefold()

        kw_tokens = [
            tok
            for tok in query.keywords.strip().lower().split()
            if len(tok) >= 2 and tok not in {"in", "at", "for", "and", "the", "india"}
        ]
        # Remove company name from keyword filter if user searched e.g. "Razorpay python"
        company_names_low = {e.company_name.lower() for e in targets}
        kw_tokens = [
            t
            for t in kw_tokens
            if t not in company_names_low
            and t not in {"engineer", "developer"}
        ] or [t for t in kw_tokens if t not in company_names_low]

        any_board_ok = False
        last_exc: Exception | None = None
        board_timeout = min(float(self._settings.http_timeout_seconds), 6.0)

        def _fetch_board(emp: Any) -> tuple[Any, int | None, list[Any] | None, Exception | None]:
            url = GREENHOUSE_BOARD_URL.format(token=emp.board_slug)
            try:
                with httpx.Client(
                    timeout=board_timeout,
                    transport=self._transport,
                    trust_env=False,
                ) as client:
                    resp = client.get(url, params={"content": "true"})
            except httpx.HTTPError as exc:
                return emp, None, None, exc
            if resp.status_code == 429:
                return (
                    emp,
                    resp.status_code,
                    None,
                    ProviderRateLimitError(
                        f"Greenhouse API rate limit reached on board '{emp.board_slug}'."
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
                        f"Greenhouse board '{emp.board_slug}' error HTTP {resp.status_code}."
                    ),
                )
            try:
                payload = resp.json()
            except ValueError:
                return (
                    emp,
                    resp.status_code,
                    None,
                    ProviderResponseError(
                        f"Greenhouse board '{emp.board_slug}' returned invalid JSON."
                    ),
                )
            if not isinstance(payload, dict):
                return emp, resp.status_code, None, None
            raw_jobs = payload.get("jobs") or []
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
                    title = strip_html_snippet(str(item.get("title") or ""), max_len=160)
                    abs_url = str(item.get("absolute_url") or "").strip()
                    if not item.get("id") or not title or not is_valid_http_url(abs_url):
                        continue

                    loc_obj = item.get("location") if isinstance(item.get("location"), dict) else {}
                    loc_raw = str(loc_obj.get("name") or "").strip()
                    if not is_india_or_remote_location(loc_raw):
                        continue

                    depts = [
                        str(d.get("name") or "")
                        for d in (item.get("departments") or [])
                        if isinstance(d, dict)
                    ]
                    dept_str = ", ".join(d for d in depts if d)
                    desc_clean = strip_html_snippet(item.get("content"), max_len=1400)

                    if not is_genuine_it_vacancy(
                        title,
                        department=dept_str,
                        category_tag=query.category,
                        description=desc_clean,
                    ):
                        continue

                    city, state, all_cities = extract_all_indian_cities_and_states(loc_raw)
                    w_mode = normalize_work_mode(
                        loc_raw, title=title, description=desc_clean
                    )
                    is_remote = w_mode == "remote"
                    if is_remote and city is None:
                        city = "Remote (India-Eligible)"

                    if filter_city:
                        match_cities = {c.casefold() for c in [city or "", *all_cities] if c}
                        if filter_city not in match_cities and filter_city not in loc_raw.lower():
                            continue
                        for ac in all_cities:
                            if ac.casefold() == filter_city:
                                city = ac
                                break
                    if query.remote_only and not is_remote:
                        continue

                    if kw_tokens:
                        hay = f"{title} {dept_str} {desc_clean}".lower()
                        if not any(
                            re.search(rf"\b{re.escape(tok)}\b", hay) for tok in kw_tokens
                        ):
                            continue

                    emp_type = normalize_employment_type(title=title, description=desc_clean)
                    exp_tier, min_yrs, max_yrs, edu_req = extract_experience_and_education(
                        title, desc_clean, employment_type=emp_type
                    )
                    comp_name = str(item.get("company_name") or emp.company_name).strip()

                    collected.append(
                        enrich_vacancy_internship_fields(
                            NormalizedVacancy(
                                provider_name="greenhouse",
                                external_job_id=ext_id,
                                dedup_hash=compute_vacancy_dedup_hash(
                                    title, comp_name, city or loc_raw
                                ),
                                title=title,
                                company_name=comp_name,
                                location_raw=loc_raw,
                                city=city,
                                state=state,
                                country="India",
                                is_remote=is_remote,
                                category_tag=dept_str or query.category or "IT & Engineering",
                                description_snippet=desc_clean,
                                contract_type=emp_type if emp_type != "unspecified" else None,
                                posted_at=str(
                                    item.get("first_published") or item.get("updated_at") or ""
                                )
                                or None,
                                redirect_url=abs_url,
                                apply_url=abs_url,
                                raw_payload_hash=compute_payload_hash(item),
                                work_mode=w_mode,
                                employment_type=emp_type,
                                experience_tier=exp_tier,
                                experience_min_years=min_yrs,
                                experience_max_years=max_yrs,
                                education_req=edu_req,
                                valid_through=str(item.get("application_deadline") or "") or None,
                                city_aliases=all_cities,
                                company_domain=emp.official_website,
                            ),
                            source_name="Greenhouse Public Job Board API",
                        )
                    )

        if not any_board_ok and last_exc is not None:
            if isinstance(last_exc, (ProviderRateLimitError, ProviderResponseError)):
                raise last_exc
            if isinstance(last_exc, httpx.TimeoutException):
                raise ProviderTimeoutError("Greenhouse Job Board API request timed out.") from last_exc
            raise ProviderResponseError(f"Greenhouse HTTP transport error: {last_exc}") from last_exc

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
            provider_name="greenhouse",
            total_available=len(interleaved),
            page=query.page,
            vacancies=paged,
            attribution_text="Official Employer Job Boards via Greenhouse Public API",
            attribution_url="https://developers.greenhouse.io/job-board.html",
            http_status=last_status,
            latency_ms=latency_ms,
        )
