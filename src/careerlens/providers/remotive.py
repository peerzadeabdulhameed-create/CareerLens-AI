"""Remotive public remote IT job feed adapter (zero-auth, 24h delayed, India-filtered)."""

from __future__ import annotations

import re
import time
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
    extract_experience_and_education,
    is_valid_http_url,
    normalize_employment_type,
    strip_html_snippet,
)
from careerlens.providers.internship_intelligence import enrich_vacancy_internship_fields

REMOTIVE_API_URL = "https://remotive.com/api/remote-jobs"

# Verified IT slugs observed from https://remotive.com/api/remote-jobs/categories
_ALLOWED_REMOTIVE_IT_CATEGORIES: frozenset[str] = frozenset(
    {
        "software development",
        "artificial intelligence",
        "data and analytics",
        "devops",
        "quality assurance",
        "design",
        "information technology",
    }
)

_CAREERLENS_TO_REMOTIVE_SLUG: dict[str, str] = {
    "Software Development": "software-development",
    "Python Development": "software-development",
    "Java Development": "software-development",
    "Web Development": "software-development",
    "Full Stack Development": "software-development",
    "Frontend Development": "software-development",
    "Backend Development": "software-development",
    "Data Analytics": "data",
    "Data Science": "data",
    "Artificial Intelligence": "artificial-intelligence",
    "Machine Learning": "artificial-intelligence",
    "Cloud Computing": "devops",
    "DevOps": "devops",
    "Cybersecurity": "information-technology",
    "Database Administration": "data",
    "Networking": "information-technology",
    "Software Testing and QA": "qa",
    "UI/UX Design": "design",
}

_INDIA_ELIGIBLE_LOCATION_MARKERS: tuple[str, ...] = (
    "india",
    "worldwide",
    "anywhere",
    "global",
    "asia",
    "apac",
)


def is_india_eligible_remote_location(location_raw: str | None) -> bool:
    """Return True when a Remotive listing accepts candidates in India or Worldwide."""
    if not location_raw:
        return False
    lower = " ".join(location_raw.lower().split())
    return any(marker in lower for marker in _INDIA_ELIGIBLE_LOCATION_MARKERS)


class RemotiveRemoteProvider:
    """Zero-auth public remote IT adapter (must be heavily cached <= 4 fetches/day)."""

    provider_name = "remotive"

    def __init__(
        self,
        settings: AppSettings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    def is_configured(self) -> bool:
        """Remotive public API requires no credentials."""
        return True

    def search(self, query: JobSearchQuery) -> ProviderSearchResponse:
        """Fetch remote IT jobs filtered strictly to IT categories and India eligibility."""
        params: dict[str, Any] = {}
        if query.category and query.category in _CAREERLENS_TO_REMOTIVE_SLUG:
            params["category"] = _CAREERLENS_TO_REMOTIVE_SLUG[query.category]
        else:
            params["category"] = "software-development"

        if query.keywords.strip():
            params["search"] = query.keywords.strip()

        started = time.perf_counter()
        try:
            with httpx.Client(
                timeout=self._settings.http_timeout_seconds,
                transport=self._transport,
            ) as client:
                response = client.get(REMOTIVE_API_URL, params=params)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Remotive API request timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderResponseError(f"Remotive HTTP transport error: {exc}") from exc

        latency_ms = int((time.perf_counter() - started) * 1000)

        if response.status_code == 429:
            raise ProviderRateLimitError("Remotive API rate limit exceeded (HTTP 429).")
        if response.status_code >= 400:
            raise ProviderResponseError(
                f"Remotive API returned error status HTTP {response.status_code}."
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderResponseError("Remotive API returned malformed JSON.") from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise ProviderResponseError("Remotive API payload missing 'jobs' list.")

        kw_lower = query.keywords.strip().lower()
        eligible: list[NormalizedVacancy] = []

        for item in payload["jobs"]:
            if not isinstance(item, dict):
                continue
            ext_id = str(item.get("id") or "").strip()
            title = " ".join(str(item.get("title") or "").split())
            url = str(item.get("url") or "").strip()
            cat_name = " ".join(str(item.get("category") or "").split()).lower()
            loc_req = " ".join(str(item.get("candidate_required_location") or "").split())

            if not ext_id or not title or not is_valid_http_url(url):
                continue
            if cat_name and cat_name not in _ALLOWED_REMOTIVE_IT_CATEGORIES:
                continue
            if not is_india_eligible_remote_location(loc_req):
                continue

            snippet = strip_html_snippet(item.get("description"), max_len=800)
            if kw_lower:
                hay = f"{title} {snippet}".lower()
                toks = [
                    t
                    for t in kw_lower.split()
                    if len(t) >= 2 and t not in {"developer", "engineer", "in", "india"}
                ] or [kw_lower]
                if not any(re.search(rf"\b{re.escape(t)}\b", hay) for t in toks):
                    continue

            company_name = (
                " ".join(str(item.get("company_name") or "").split()) or "Undisclosed Employer"
            )
            emp_type = normalize_employment_type(
                contract_raw=str(item.get("job_type") or ""),
                title=title,
                description=snippet,
            )
            exp_tier, min_yrs, max_yrs, edu_req = extract_experience_and_education(
                title, snippet, employment_type=emp_type
            )
            eligible.append(
                enrich_vacancy_internship_fields(
                    NormalizedVacancy(
                        provider_name="remotive",
                        external_job_id=ext_id,
                        dedup_hash=compute_vacancy_dedup_hash(title, company_name, "Remote India"),
                        title=title,
                        company_name=company_name,
                        location_raw=loc_req,
                        city="Remote (India-Eligible)",
                        state=None,
                        country="India / Remote",
                        is_remote=True,
                        category_tag=cat_name or "software-development",
                        description_snippet=snippet,
                        salary_min=None,
                        salary_max=None,
                        salary_currency=None,
                        salary_period=None,
                        salary_is_predicted=None,
                        salary_verified=False,
                        contract_type=str(item.get("job_type") or "").strip() or None,
                        posted_at=str(item.get("publication_date") or "").strip() or None,
                        redirect_url=url,
                        apply_url=url,
                        raw_payload_hash=compute_payload_hash(item),
                        work_mode="remote",
                        employment_type=emp_type,
                        experience_tier=exp_tier,
                        experience_min_years=min_yrs,
                        experience_max_years=max_yrs,
                        education_req=edu_req,
                        city_aliases=("Remote (India-Eligible)",),
                    )
                )
            )

        total_avail = len(eligible)
        start = (query.page - 1) * query.results_per_page
        end = start + query.results_per_page
        paged = tuple(eligible[start:end])

        return ProviderSearchResponse(
            provider_name="remotive",
            total_available=total_avail,
            page=query.page,
            vacancies=paged,
            attribution_text="Remote IT listings by Remotive (24h delayed feed)",
            attribution_url="https://remotive.com",
            http_status=response.status_code,
            latency_ms=latency_ms,
        )
