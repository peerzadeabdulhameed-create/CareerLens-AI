"""Adzuna India (`country=in`, `category=it-jobs`) job provider adapter."""

from __future__ import annotations

import time
from typing import Any

import httpx

from careerlens.config import AppSettings
from careerlens.providers.base import (
    JobSearchQuery,
    NormalizedVacancy,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderSearchResponse,
    ProviderTimeoutError,
    compute_payload_hash,
    compute_vacancy_dedup_hash,
    extract_indian_city_and_state,
    is_valid_http_url,
    normalize_employment_type,
    strip_html_snippet,
)
from careerlens.providers.internship_intelligence import enrich_vacancy_internship_fields
from careerlens.security.logging_utils import redact_sensitive_text

ADZUNA_BASE_URL = "https://api.adzuna.com/v1/api/jobs/in/search"


class AdzunaIndiaProvider:
    """Verified adapter for Adzuna India IT vacancies (`category=it-jobs`)."""

    provider_name = "adzuna"

    def __init__(
        self,
        settings: AppSettings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    def is_configured(self) -> bool:
        """Return True when both ADZUNA_APP_ID and ADZUNA_APP_KEY are configured."""
        return self._settings.has_adzuna_credentials

    def search(self, query: JobSearchQuery) -> ProviderSearchResponse:
        """Query Adzuna India IT jobs endpoint with strict timeouts and salary validation."""
        if not self.is_configured():
            raise ProviderNotConfiguredError(
                "Adzuna API credentials (ADZUNA_APP_ID / ADZUNA_APP_KEY) are not configured."
            )

        assert self._settings.adzuna_app_id is not None
        assert self._settings.adzuna_app_key is not None
        app_id = self._settings.adzuna_app_id.get_secret_value()
        app_key = self._settings.adzuna_app_key.get_secret_value()

        endpoint = f"{ADZUNA_BASE_URL}/{query.page}"
        params: dict[str, Any] = {
            "app_id": app_id,
            "app_key": app_key,
            "results_per_page": query.results_per_page,
            "category": "it-jobs",
        }
        if query.keywords.strip():
            params["what"] = query.keywords.strip()
        if query.location.strip():
            params["where"] = query.location.strip()

        started = time.perf_counter()
        try:
            with httpx.Client(
                timeout=self._settings.http_timeout_seconds,
                transport=self._transport,
            ) as client:
                response = client.get(endpoint, params=params)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Adzuna API request timed out.") from exc
        except httpx.HTTPError as exc:
            safe_msg = redact_sensitive_text(str(exc), (app_id, app_key))
            raise ProviderResponseError(f"Adzuna HTTP transport error: {safe_msg}") from exc

        latency_ms = int((time.perf_counter() - started) * 1000)

        if response.status_code == 429:
            raise ProviderRateLimitError("Adzuna API rate limit exceeded (HTTP 429).")
        if response.status_code in {401, 403}:
            raise ProviderResponseError(
                f"Adzuna API authentication/authorization rejected (HTTP {response.status_code})."
            )
        if response.status_code >= 400:
            raise ProviderResponseError(
                f"Adzuna API returned error status HTTP {response.status_code}."
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderResponseError("Adzuna API returned malformed JSON.") from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ProviderResponseError("Adzuna API payload missing 'results' list.")

        vacancies: list[NormalizedVacancy] = []
        for item in payload["results"]:
            if not isinstance(item, dict):
                continue
            ext_id = str(item.get("id") or "").strip()
            title = " ".join(str(item.get("title") or "").split())
            redirect_url = str(item.get("redirect_url") or "").strip()
            if not ext_id or not title or not is_valid_http_url(redirect_url):
                continue

            company_obj = item.get("company") or {}
            company_name = (
                " ".join(str(company_obj.get("display_name") or "").split())
                if isinstance(company_obj, dict)
                else ""
            ) or "Undisclosed Employer"

            loc_obj = item.get("location") or {}
            loc_display = (
                " ".join(str(loc_obj.get("display_name") or "").split())
                if isinstance(loc_obj, dict)
                else ""
            ) or "India"

            city, state = extract_indian_city_and_state(loc_display)
            if city is None and isinstance(loc_obj, dict) and isinstance(loc_obj.get("area"), list):
                area_joined = ", ".join(str(part) for part in loc_obj["area"] if part)
                city, state = extract_indian_city_and_state(area_joined)

            is_remote = "remote" in f"{title} {loc_display}".lower()
            if query.remote_only and not is_remote:
                continue

            # Strict salary verification gate: never expose predicted salaries as factual
            raw_pred = item.get("salary_is_predicted")
            is_predicted = int(raw_pred) if raw_pred in {0, 1, "0", "1"} else None
            raw_min = item.get("salary_min")
            raw_max = item.get("salary_max")

            sal_min = float(raw_min) if isinstance(raw_min, (int, float)) and raw_min > 0 else None
            sal_max = float(raw_max) if isinstance(raw_max, (int, float)) and raw_max > 0 else None
            salary_verified = is_predicted == 0 and (sal_min is not None or sal_max is not None)

            if not salary_verified:
                sal_min = None
                sal_max = None
                sal_currency = None
                sal_period = None
            else:
                sal_currency = "INR"
                sal_period = "annual"

            cat_obj = item.get("category") or {}
            category_tag = (
                str(cat_obj.get("tag") or "it-jobs") if isinstance(cat_obj, dict) else "it-jobs"
            )
            contract_parts = [
                str(item.get("contract_type") or "").strip(),
                str(item.get("contract_time") or "").strip(),
            ]
            contract_type = ", ".join(p for p in contract_parts if p) or None

            snippet = strip_html_snippet(item.get("description"))
            emp_type = normalize_employment_type(
                contract_raw=contract_type or "",
                title=title,
                description=snippet,
            )
            vacancies.append(
                enrich_vacancy_internship_fields(
                    NormalizedVacancy(
                        provider_name="adzuna",
                        external_job_id=ext_id,
                        dedup_hash=compute_vacancy_dedup_hash(
                            title, company_name, city or loc_display
                        ),
                        title=title,
                        company_name=company_name,
                        location_raw=loc_display,
                        city=city,
                        state=state,
                        country="India",
                        is_remote=is_remote,
                        category_tag=category_tag,
                        description_snippet=snippet,
                        salary_min=sal_min,
                        salary_max=sal_max,
                        salary_currency=sal_currency,
                        salary_period=sal_period,
                        salary_is_predicted=is_predicted,
                        salary_verified=salary_verified,
                        contract_type=contract_type,
                        posted_at=str(item.get("created") or "").strip() or None,
                        redirect_url=redirect_url,
                        apply_url=redirect_url,
                        raw_payload_hash=compute_payload_hash(item),
                        work_mode="remote" if is_remote else "unspecified",
                        employment_type=emp_type,
                        experience_tier="internship" if emp_type == "internship" else "unspecified",
                    )
                )
            )

        raw_count = payload.get("count")
        total_avail = int(raw_count) if isinstance(raw_count, int) and raw_count >= 0 else None

        return ProviderSearchResponse(
            provider_name="adzuna",
            total_available=total_avail,
            page=query.page,
            vacancies=tuple(vacancies),
            attribution_text="Jobs by Adzuna",
            attribution_url="https://www.adzuna.in",
            http_status=response.status_code,
            latency_ms=latency_ms,
        )
