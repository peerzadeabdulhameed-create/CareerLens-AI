"""Ashby Public Job Posting API adapter (zero-auth ATS feed with includeCompensation=true)."""

from __future__ import annotations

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
from careerlens.providers.companies import ASHBY_VERIFIED_EMPLOYERS, VerifiedEmployer
from careerlens.providers.internship_intelligence import enrich_vacancy_internship_fields
from careerlens.providers.job_matcher import extract_vacancy_skill_requirements

ASHBY_BOARD_URL = "https://api.ashbyhq.com/posting-api/job-board/{token}"

_CORE_TECH_SKILLS: tuple[str, ...] = (
    "Python",
    "Java",
    "JavaScript",
    "TypeScript",
    "React",
    "Node.js",
    "FastAPI",
    "Django",
    "PostgreSQL",
    "MySQL",
    "SQL",
    "Docker",
    "Kubernetes",
    "AWS",
    "GCP",
    "Azure",
    "Go",
    "Rust",
    "PyTorch",
    "TensorFlow",
    "Machine Learning",
    "Generative AI",
    "REST API",
    "GraphQL",
    "Git",
    "Linux",
)


class AshbyJobBoardProvider:
    """Queries documented public Ashby Job Posting JSON feeds including compensation bands."""

    provider_name = "ashby"

    def __init__(
        self,
        settings: AppSettings,
        *,
        transport: httpx.BaseTransport | None = None,
        employers: tuple[VerifiedEmployer, ...] | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._employers = employers or ASHBY_VERIFIED_EMPLOYERS

    def is_configured(self) -> bool:
        """Ashby public Job Board API requires zero API keys."""
        return len(self._employers) > 0

    def _select_targets(self, query: JobSearchQuery) -> tuple[VerifiedEmployer, ...]:
        kw_low = query.keywords.strip().lower()
        explicit = tuple(
            e
            for e in self._employers
            if e.company_name.lower() in kw_low or e.slug in kw_low
        )
        if explicit:
            return explicit
        return self._employers[:5]

    def search(
        self,
        query: JobSearchQuery,
        *,
        board_tokens: tuple[str, ...] | None = None,
    ) -> ProviderSearchResponse:
        """Fetch live Ashby postings with includeCompensation=true filtered for India IT."""
        targets = (
            tuple(
                e
                for e in self._employers
                if e.board_slug in set(board_tokens) or e.slug in set(board_tokens)
            )
            if board_tokens
            else self._select_targets(query)
        )

        started = time.perf_counter()
        collected: list[NormalizedVacancy] = []
        any_ok = False
        last_exc: Exception | None = None
        board_timeout = min(float(self._settings.http_timeout_seconds), 6.0)

        loc_filter = query.location.strip().lower()
        filter_city = None
        if loc_filter and loc_filter not in {"all", "all india", "india", "remote"}:
            c_norm, _, _ = extract_all_indian_cities_and_states(loc_filter)
            filter_city = (c_norm or loc_filter).casefold()

        company_names_low = {e.company_name.lower() for e in targets}
        kw_tokens = [
            tok
            for tok in query.keywords.strip().lower().split()
            if len(tok) >= 2
            and tok not in {"in", "at", "for", "and", "the", "india", "engineer", "developer"}
            and tok not in company_names_low
        ]

        def _fetch_board(emp: Any) -> tuple[Any, list[Any] | None, Exception | None]:
            url = ASHBY_BOARD_URL.format(token=emp.board_slug)
            try:
                with httpx.Client(
                    timeout=board_timeout,
                    transport=self._transport,
                    trust_env=False,
                ) as client:
                    resp = client.get(url, params={"includeCompensation": "true"})
            except httpx.HTTPError as exc:
                return emp, None, exc
            if resp.status_code == 429:
                return (
                    emp,
                    None,
                    ProviderRateLimitError(
                        f"Ashby API rate limit hit on '{emp.board_slug}'."
                    ),
                )
            if resp.status_code == 404:
                return emp, None, None
            if resp.status_code >= 400:
                return (
                    emp,
                    None,
                    ProviderResponseError(
                        f"Ashby board '{emp.board_slug}' error HTTP {resp.status_code}."
                    ),
                )
            try:
                payload = resp.json()
            except ValueError:
                return (
                    emp,
                    None,
                    ProviderResponseError(
                        f"Ashby board '{emp.board_slug}' returned invalid JSON."
                    ),
                )
            raw_jobs = payload.get("jobs") if isinstance(payload, dict) else []
            if not isinstance(raw_jobs, list):
                return emp, None, None
            return emp, raw_jobs, None

        if len(targets) <= 1:
            board_results = [_fetch_board(emp) for emp in targets]
        else:
            with ThreadPoolExecutor(max_workers=min(5, len(targets))) as pool:
                futs = [pool.submit(_fetch_board, emp) for emp in targets]
                board_results = [fut.result() for fut in futs]

        for emp, raw_jobs, exc in board_results:
            if exc is not None:
                last_exc = exc
                continue
            if raw_jobs is None:
                continue
            any_ok = True
            if True:

                for item in raw_jobs:
                    if not isinstance(item, dict) or item.get("isListed") is False:
                        continue
                    job_id = str(item.get("id") or "")
                    title = strip_html_snippet(str(item.get("title") or ""), max_len=160)
                    job_url = str(item.get("jobUrl") or item.get("applyUrl") or "").strip()
                    apply_url = str(item.get("applyUrl") or job_url).strip()
                    if not job_id or not title or not is_valid_http_url(job_url):
                        continue

                    loc_parts = [str(item.get("location") or "")]
                    for sec in item.get("secondaryLocations") or []:
                        if isinstance(sec, dict) and sec.get("location"):
                            loc_parts.append(str(sec["location"]))
                    location_raw = ", ".join(p for p in loc_parts if p.strip()) or "Unspecified"
                    plain_desc = strip_html_snippet(
                        str(item.get("descriptionPlain") or item.get("descriptionHtml") or ""),
                        max_len=1800,
                    )
                    is_remote = bool(item.get("isRemote")) or (
                        str(item.get("workplaceType") or "").lower() == "remote"
                    )

                    if not (
                        is_india_or_remote_location(location_raw)
                        or (is_remote and "india" in plain_desc.lower())
                    ):
                        continue
                    if not is_genuine_it_vacancy(
                        title,
                        department=str(item.get("department") or "") or None,
                        description=plain_desc,
                    ):
                        continue

                    city, state, aliases = extract_all_indian_cities_and_states(location_raw)
                    # Reject remote listings scoped exclusively to US/EMEA unless India is named
                    if city is None and "india" not in f"{location_raw} {plain_desc}".lower():
                        continue

                    if filter_city:
                        city_hay = f"{city or ''} {location_raw} {' '.join(aliases)}".casefold()
                        if filter_city not in city_hay and not (query.remote_only and is_remote):
                            continue
                    if query.remote_only and not is_remote:
                        continue

                    if kw_tokens:
                        hay = f"{title} {plain_desc} {item.get('team') or ''}".lower()
                        if not any(tok in hay for tok in kw_tokens):
                            continue

                    work_mode = normalize_work_mode(
                        location_raw,
                        explicit_mode="remote" if is_remote else str(item.get("workplaceType") or ""),
                        title=title,
                        description=plain_desc,
                    )
                    emp_type = normalize_employment_type(
                        contract_raw=str(item.get("employmentType") or ""),
                        title=title,
                        description=plain_desc,
                    )
                    exp_tier, exp_min, exp_max, edu_req = extract_experience_and_education(
                        title, plain_desc, employment_type=emp_type
                    )
                    req_sk, pref_sk = extract_vacancy_skill_requirements(
                        title, plain_desc, _CORE_TECH_SKILLS
                    )
                    comp_obj: dict[str, Any] | None = item.get("compensation") if isinstance(item.get("compensation"), dict) else None
                    posted_raw = str(item.get("publishedAt") or "")[:10] or None

                    base_vac = NormalizedVacancy(
                        provider_name="ashby",
                        external_job_id=f"{emp.board_slug}:{job_id}",
                        dedup_hash=compute_vacancy_dedup_hash(
                            title, emp.company_name, city or location_raw
                        ),
                        title=title,
                        company_name=emp.company_name,
                        location_raw=location_raw[:120],
                        city=city,
                        state=state,
                        country="India",
                        is_remote=is_remote,
                        category_tag=str(item.get("department") or "IT Engineering")[:80],
                        description_snippet=plain_desc[:650] or title,
                        contract_type=str(item.get("employmentType") or emp_type),
                        posted_at=posted_raw,
                        redirect_url=job_url,
                        apply_url=apply_url,
                        raw_payload_hash=compute_payload_hash(item),
                        work_mode=work_mode,
                        employment_type=emp_type,
                        experience_tier=exp_tier,
                        experience_min_years=exp_min,
                        experience_max_years=exp_max,
                        education_req=edu_req,
                        required_skills=req_sk,
                        preferred_skills=pref_sk,
                        city_aliases=aliases,
                        company_domain=f"jobs.ashbyhq.com/{emp.board_slug}",
                    )
                    enriched = enrich_vacancy_internship_fields(
                        base_vac,
                        structured_comp=comp_obj,
                        source_name="Ashby Public API (includeCompensation=true)",
                    )
                    collected.append(enriched)

        if not any_ok and last_exc is not None:
            if isinstance(last_exc, httpx.TimeoutException):
                raise ProviderTimeoutError(str(last_exc)) from last_exc
            if isinstance(last_exc, ProviderRateLimitError):
                raise last_exc
            raise ProviderResponseError(str(last_exc)) from last_exc

        elapsed_ms = int(round((time.perf_counter() - started) * 1000))
        limit = max(1, min(query.results_per_page, 50))
        return ProviderSearchResponse(
            provider_name="ashby",
            total_available=len(collected),
            page=query.page,
            vacancies=tuple(collected[:limit]),
            attribution_text="Direct Company Career Boards via Ashby Public API",
            attribution_url="https://developers.ashbyhq.com/docs/public-job-posting-api",
            http_status=200 if any_ok else 0,
            latency_ms=elapsed_ms,
        )
