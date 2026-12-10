"""Jooble India (`in.jooble.org`) REST API job provider adapter."""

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

JOOBLE_IN_API_BASE = "https://in.jooble.org/api"


class JoobleIndiaProvider:
    """Optional secondary adapter for Jooble India REST API (`POST in.jooble.org/api/<key>`)."""

    provider_name = "jooble"

    def __init__(
        self,
        settings: AppSettings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    def is_configured(self) -> bool:
        """Return True when JOOBLE_API_KEY is configured."""
        return self._settings.has_jooble_credentials

    def search(self, query: JobSearchQuery) -> ProviderSearchResponse:
        """Query Jooble India endpoint with strict key redaction and error handling."""
        if not self.is_configured():
            raise ProviderNotConfiguredError("Jooble India API key (JOOBLE_API_KEY) is not set.")

        assert self._settings.jooble_api_key is not None
        api_key = self._settings.jooble_api_key.get_secret_value()
        endpoint = f"{JOOBLE_IN_API_BASE}/{api_key}"

        keywords = query.keywords.strip() or "software developer"
        if "developer" not in keywords.lower() and "engineer" not in keywords.lower():
            # Keep Jooble queries IT-anchored when user searches a single broad tech keyword
            keywords = f"{keywords} IT"

        body: dict[str, Any] = {
            "keywords": keywords,
            "location": query.location.strip() or "India",
            "page": query.page,
            "ResultOnPage": query.results_per_page,
        }

        started = time.perf_counter()
        try:
            with httpx.Client(
                timeout=self._settings.http_timeout_seconds,
                transport=self._transport,
            ) as client:
                response = client.post(endpoint, json=body)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Jooble India API request timed out.") from exc
        except httpx.HTTPError as exc:
            safe_msg = redact_sensitive_text(str(exc), (api_key,))
            raise ProviderResponseError(f"Jooble HTTP transport error: {safe_msg}") from exc

        latency_ms = int((time.perf_counter() - started) * 1000)

        if response.status_code == 429:
            raise ProviderRateLimitError("Jooble API daily/rate limit exceeded (HTTP 429).")
        if response.status_code in {401, 403}:
            raise ProviderResponseError(
                f"Jooble API key rejected (HTTP {response.status_code})."
            )
        if response.status_code >= 400:
            raise ProviderResponseError(
                f"Jooble API returned error status HTTP {response.status_code}."
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderResponseError("Jooble API returned malformed JSON.") from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise ProviderResponseError("Jooble API payload missing 'jobs' list.")

        vacancies: list[NormalizedVacancy] = []
        for item in payload["jobs"]:
            if not isinstance(item, dict):
                continue
            title = " ".join(str(item.get("title") or "").split())
            link = str(item.get("link") or "").strip()
            ext_id = str(item.get("id") or "").strip() or compute_payload_hash(item)[:24]
            if not title or not is_valid_http_url(link):
                continue

            company_name = (
                " ".join(str(item.get("company") or "").split()) or "Undisclosed Employer"
            )
            location_raw = " ".join(str(item.get("location") or "").split()) or "India"
            city, state = extract_indian_city_and_state(location_raw)
            is_remote = "remote" in f"{title} {location_raw}".lower()
            if query.remote_only and not is_remote:
                continue

            # Jooble returns unparsed free-text salaries without structured currency/period -> omit
            snippet = strip_html_snippet(item.get("snippet"))
            contract_str = str(item.get("type") or "").strip() or None
            emp_type = normalize_employment_type(
                contract_raw=contract_str or "",
                title=title,
                description=snippet,
            )
            vacancies.append(
                enrich_vacancy_internship_fields(
                    NormalizedVacancy(
                        provider_name="jooble",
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
                        category_tag="it-jobs",
                        description_snippet=snippet,
                        salary_min=None,
                        salary_max=None,
                        salary_currency=None,
                        salary_period=None,
                        salary_is_predicted=None,
                        salary_verified=False,
                        contract_type=contract_str,
                        posted_at=str(item.get("updated") or "").strip() or None,
                        redirect_url=link,
                        apply_url=link,
                        raw_payload_hash=compute_payload_hash(item),
                        work_mode="remote" if is_remote else "unspecified",
                        employment_type=emp_type,
                        experience_tier="internship" if emp_type == "internship" else "unspecified",
                    )
                )
            )

        raw_total = payload.get("totalCount")
        total_avail = int(raw_total) if isinstance(raw_total, int) and raw_total >= 0 else None

        return ProviderSearchResponse(
            provider_name="jooble",
            total_available=total_avail,
            page=query.page,
            vacancies=tuple(vacancies),
            attribution_text="Jobs powered by Jooble India",
            attribution_url="https://in.jooble.org",
            http_status=response.status_code,
            latency_ms=latency_ms,
        )
