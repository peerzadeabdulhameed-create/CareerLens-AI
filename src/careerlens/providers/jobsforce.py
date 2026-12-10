"""JobsForce India public IT job feed adapter (zero-auth, verified advertised Indian jobs)."""

from __future__ import annotations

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
    extract_all_indian_cities_and_states,
    extract_experience_and_education,
    is_genuine_it_vacancy,
    is_valid_http_url,
    normalize_employment_type,
    normalize_work_mode,
    strip_html_snippet,
)
from careerlens.providers.internship_intelligence import enrich_vacancy_internship_fields

JOBSFORCE_API_URL = "https://jobsforceindia.com/api/public/v1/jobs"


class JobsForceIndiaProvider:
    """Zero-auth public Indian IT adapter backed by jobsforceindia.com/openapi.json."""

    provider_name = "jobsforce"

    def __init__(
        self,
        settings: AppSettings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    def is_configured(self) -> bool:
        """JobsForce India public Jobs API requires no authentication."""
        return True

    def search(self, query: JobSearchQuery) -> ProviderSearchResponse:
        """Query open Indian IT vacancies on JobsForce India strictly within category=IT."""
        params: dict[str, Any] = {
            "category": "IT",
            "page": max(1, min(int(query.page), 10)),
            "per_page": max(1, min(int(query.results_per_page), 20)),
        }
        kw_parts: list[str] = []
        if query.keywords.strip():
            kw_parts.append(query.keywords.strip())
        elif query.category and query.category.strip():
            # Focus broad IT feed onto the requested IT specialization when no keyword entered
            kw_parts.append(query.category.replace(" and QA", "").strip())
        if kw_parts:
            params["q"] = " ".join(kw_parts)[:200]

        if query.location.strip() and query.location.strip().lower() not in {"all", "india"}:
            params["city"] = query.location.strip()[:80]
        if query.remote_only:
            params["work_mode"] = "remote"

        started = time.perf_counter()
        try:
            with httpx.Client(
                timeout=self._settings.http_timeout_seconds,
                transport=self._transport,
                trust_env=False,
            ) as client:
                response = client.get(JOBSFORCE_API_URL, params=params)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("JobsForce India API request timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderResponseError(f"JobsForce India HTTP transport error: {exc}") from exc

        latency_ms = int((time.perf_counter() - started) * 1000)

        if response.status_code == 429:
            raise ProviderRateLimitError("JobsForce India rate limit reached (HTTP 429).")
        if response.status_code >= 400:
            raise ProviderResponseError(
                f"JobsForce India API error (HTTP {response.status_code})."
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderResponseError("JobsForce India returned malformed JSON.") from exc

        if not isinstance(payload, dict):
            raise ProviderResponseError("JobsForce India JSON root must be an object.")

        raw_results = payload.get("results") or []
        if not isinstance(raw_results, list):
            raise ProviderResponseError("JobsForce India 'results' field must be a list.")

        vacancies: list[NormalizedVacancy] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue

            ext_id = str(item.get("id") or "").strip()
            title = strip_html_snippet(str(item.get("title") or ""), max_len=160)
            info_url = str(item.get("url") or item.get("apply_url") or "").strip()
            apply_link = str(item.get("apply_url") or item.get("url") or "").strip()
            if not ext_id or not title or not is_valid_http_url(apply_link):
                continue

            snippet = strip_html_snippet(item.get("summary"), max_len=800)
            if not is_genuine_it_vacancy(
                title,
                category_tag=str(item.get("category") or ""),
                description=snippet,
            ):
                continue

            hiring = item.get("hiring") if isinstance(item.get("hiring"), dict) else {}
            company_name = strip_html_snippet(
                str(
                    hiring.get("display")
                    or hiring.get("name")
                    or "JobsForce India (confidential client)"
                ),
                max_len=140,
            )

            loc_obj = item.get("location") if isinstance(item.get("location"), dict) else {}
            city_raw = str(loc_obj.get("city") or "").strip()
            state_raw = str(loc_obj.get("state") or "").strip()
            location_parts = [p for p in (city_raw, state_raw, "India") if p]
            location_raw = ", ".join(dict.fromkeys(location_parts)) or "India"
            canon_city, canon_state, all_cities = extract_all_indian_cities_and_states(location_raw)
            city = canon_city or (city_raw or None)
            state = canon_state or (state_raw or None)

            work_mode_raw = str(item.get("work_mode") or "").lower()
            w_mode = normalize_work_mode(
                location_raw,
                explicit_mode="remote" if loc_obj.get("remote") else work_mode_raw,
                title=title,
                description=snippet,
            )
            is_remote = bool(loc_obj.get("remote")) or w_mode == "remote"

            emp_type = normalize_employment_type(
                contract_raw=str(item.get("job_type") or ""),
                title=title,
                description=snippet,
            )
            exp_obj = item.get("experience") if isinstance(item.get("experience"), dict) else None
            exp_tier, min_yrs, max_yrs, edu_req = extract_experience_and_education(
                title,
                snippet,
                explicit_exp=exp_obj,
                employment_type=emp_type,
            )

            salary_obj = item.get("salary")
            sal_min: float | None = None
            sal_max: float | None = None
            sal_currency: str | None = None
            sal_period: str | None = None
            sal_predicted: int | None = None
            sal_verified = False

            if isinstance(salary_obj, dict):
                raw_min = salary_obj.get("min")
                raw_max = salary_obj.get("max")
                cur = str(salary_obj.get("currency") or "").strip().upper()
                period = str(salary_obj.get("period") or "").strip().lower()
                if cur == "INR" and (raw_min is not None or raw_max is not None):
                    mult = 12.0 if period == "monthly" else 1.0
                    sal_min = round(float(raw_min) * mult, 2) if raw_min is not None else None
                    sal_max = round(float(raw_max) * mult, 2) if raw_max is not None else None
                    sal_currency = "INR"
                    sal_period = "annual" if period in {"monthly", "annual", "yearly"} else period
                    sal_predicted = 0
                    sal_verified = True

            contract_parts = [
                p for p in (item.get("job_type"), item.get("work_mode")) if p
            ]
            vacancies.append(
                enrich_vacancy_internship_fields(
                    NormalizedVacancy(
                        provider_name="jobsforce",
                        external_job_id=ext_id,
                        dedup_hash=compute_vacancy_dedup_hash(
                            title, company_name, city or location_raw
                        ),
                        title=title,
                        company_name=company_name,
                        location_raw=location_raw,
                        city=city,
                        state=state,
                        country="India",
                        is_remote=is_remote,
                        category_tag=f"IT ({query.category})" if query.category else "IT",
                        description_snippet=snippet,
                        salary_min=sal_min,
                        salary_max=sal_max,
                        salary_currency=sal_currency,
                        salary_period=sal_period,
                        salary_is_predicted=sal_predicted,
                        salary_verified=sal_verified,
                        contract_type=" · ".join(str(p) for p in contract_parts) or None,
                        posted_at=str(item.get("posted_date") or "") or None,
                        redirect_url=info_url if is_valid_http_url(info_url) else apply_link,
                        apply_url=apply_link,
                        raw_payload_hash=compute_payload_hash(item),
                        work_mode=w_mode,
                        employment_type=emp_type,
                        experience_tier=exp_tier,
                        experience_min_years=min_yrs,
                        experience_max_years=max_yrs,
                        education_req=edu_req,
                        valid_through=str(item.get("valid_through") or "") or None,
                        city_aliases=all_cities,
                    )
                )
            )

        total_raw = payload.get("total")
        return ProviderSearchResponse(
            provider_name="jobsforce",
            total_available=int(total_raw) if isinstance(total_raw, int) else None,
            page=params["page"],
            vacancies=tuple(vacancies),
            attribution_text="Open Indian IT listings via JobsForce India Public API",
            attribution_url="https://jobsforceindia.com/developers",
            http_status=response.status_code,
            latency_ms=latency_ms,
        )
