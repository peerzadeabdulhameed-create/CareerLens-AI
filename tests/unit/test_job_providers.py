"""Unit tests for job provider adapters, normalization, salary suppression, and error handling."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from careerlens.config import AppSettings, load_settings
from careerlens.providers.adzuna import AdzunaIndiaProvider
from careerlens.providers.base import (
    JobSearchQuery,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    compute_vacancy_dedup_hash,
    extract_indian_city_and_state,
    is_valid_http_url,
    strip_html_snippet,
)
from careerlens.providers.jooble import JoobleIndiaProvider
from careerlens.providers.remotive import RemotiveRemoteProvider


def _settings_with_keys(tmp_path: Path) -> AppSettings:
    return load_settings(
        project_root=tmp_path,
        environ={
            "ADZUNA_APP_ID": "test_app_id_123",
            "ADZUNA_APP_KEY": "test_secret_key_456",
            "JOOBLE_API_KEY": "jooble_secret_789",
        },
    )


def test_base_helpers_city_html_url_and_dedup() -> None:
    """Base helpers normalize Indian IT cities, strip HTML, validate URLs, and hash dedup."""
    assert extract_indian_city_and_state("Bangalore, Karnataka") == ("Bengaluru", "Karnataka")
    assert extract_indian_city_and_state("Gurgaon, Haryana") == ("Gurugram", "Haryana")
    assert extract_indian_city_and_state("New Delhi, India") == ("Delhi NCR", "Delhi")
    assert extract_indian_city_and_state("Remote") == (None, None)

    assert strip_html_snippet("<p>Python &amp; <b>SQL</b></p>") == "Python & SQL"
    assert len(strip_html_snippet("x" * 600, max_len=100)) == 100

    assert is_valid_http_url("https://www.adzuna.in/land/ad/123") is True
    assert is_valid_http_url("javascript:alert(1)") is False
    assert is_valid_http_url("") is False

    h1 = compute_vacancy_dedup_hash("Python Developer", "Acme Tech", "Bengaluru")
    h2 = compute_vacancy_dedup_hash("  python   developer ", "acme tech", "bengaluru")
    assert h1 == h2


def test_adzuna_provider_normalization_salary_gate_and_errors(tmp_path: Path) -> None:
    """Adzuna adapter enforces verified-salary gate, India IT filtering, and error mapping."""
    no_key_settings = load_settings(project_root=tmp_path, environ={})
    unconfigured = AdzunaIndiaProvider(no_key_settings)
    assert unconfigured.is_configured() is False
    with pytest.raises(ProviderNotConfiguredError):
        unconfigured.search(JobSearchQuery(keywords="Python"))

    settings = _settings_with_keys(tmp_path)
    captured_params: dict[str, str] = {}

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured_params.update(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "count": 2,
                "results": [
                    {
                        "id": "ad-1",
                        "title": "Python Backend Engineer",
                        "description": "<p>Build <b>FastAPI</b> services.</p>",
                        "created": "2026-11-28T10:00:00Z",
                        "redirect_url": "https://www.adzuna.in/land/ad/1",
                        "company": {"display_name": "Bengaluru Systems"},
                        "location": {"display_name": "Bangalore, Karnataka"},
                        "category": {"tag": "it-jobs"},
                        "contract_type": "permanent",
                        "contract_time": "full_time",
                        "salary_min": 1200000.0,
                        "salary_max": 1800000.0,
                        "salary_is_predicted": 0,
                    },
                    {
                        "id": "ad-2",
                        "title": "Java Developer",
                        "description": "Spring Boot microservices",
                        "redirect_url": "https://www.adzuna.in/land/ad/2",
                        "company": {"display_name": "Pune Corp"},
                        "location": {"display_name": "Pune, Maharashtra"},
                        "salary_min": 900000.0,
                        "salary_max": 1200000.0,
                        "salary_is_predicted": 1,  # Predicted must NEVER be treated as verified
                    },
                    {
                        "id": "ad-bad-url",
                        "title": "XSS Trap",
                        "redirect_url": "javascript:alert(1)",
                    },
                ],
            },
        )

    provider = AdzunaIndiaProvider(settings, transport=httpx.MockTransport(_ok_handler))
    res = provider.search(JobSearchQuery(keywords="Python", location="Bengaluru", page=2))

    assert captured_params["category"] == "it-jobs"
    assert captured_params["what"] == "Python"
    assert captured_params["where"] == "Bengaluru"
    assert res.total_available == 2
    assert res.page == 2
    assert len(res.vacancies) == 2  # XSS URL item rejected

    v1, v2 = res.vacancies
    assert v1.city == "Bengaluru"
    assert v1.state == "Karnataka"
    assert v1.salary_verified is True
    assert v1.salary_currency == "INR"
    assert v1.salary_period == "annual"
    assert v1.salary_min == 1200000.0
    assert v1.description_snippet == "Build FastAPI services."

    assert v2.city == "Pune"
    assert v2.salary_is_predicted == 1
    assert v2.salary_verified is False
    assert v2.salary_min is None
    assert v2.salary_max is None

    # Error handling matrix
    for status, exc_cls in [
        (429, ProviderRateLimitError),
        (401, ProviderResponseError),
        (503, ProviderResponseError),
    ]:
        p_err = AdzunaIndiaProvider(
            settings,
            transport=httpx.MockTransport(lambda req, s=status: httpx.Response(s)),
        )
        with pytest.raises(exc_cls):
            p_err.search(JobSearchQuery(keywords="Python"))

    p_bad_json = AdzunaIndiaProvider(
        settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text="not json")),
    )
    with pytest.raises(ProviderResponseError, match="malformed JSON"):
        p_bad_json.search(JobSearchQuery(keywords="Python"))

    def _timeout_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    p_timeout = AdzunaIndiaProvider(settings, transport=httpx.MockTransport(_timeout_handler))
    with pytest.raises(ProviderTimeoutError):
        p_timeout.search(JobSearchQuery(keywords="Python"))

    def _secret_err_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Failed connecting to {req.url}")

    p_sec = AdzunaIndiaProvider(settings, transport=httpx.MockTransport(_secret_err_handler))
    with pytest.raises(ProviderResponseError) as exc_info:
        p_sec.search(JobSearchQuery(keywords="Python"))
    assert "test_secret_key_456" not in str(exc_info.value)


def test_jooble_provider_normalization_and_secret_scrubbing(tmp_path: Path) -> None:
    """Jooble adapter sends POST JSON, scrubs API key on errors, and omits unverified salaries."""
    unconfigured = JoobleIndiaProvider(load_settings(project_root=tmp_path, environ={}))
    with pytest.raises(ProviderNotConfiguredError):
        unconfigured.search(JobSearchQuery(keywords="Java"))

    settings = _settings_with_keys(tmp_path)
    seen_body: dict[str, object] = {}

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        seen_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "totalCount": 1,
                "jobs": [
                    {
                        "id": "j-101",
                        "title": "DevOps Engineer",
                        "company": "Hyderabad Cloud Labs",
                        "location": "Hyderabad, Telangana",
                        "snippet": "<b>Kubernetes</b> and Terraform CI/CD",
                        "salary": "Competitive",
                        "type": "Full-time",
                        "link": "https://in.jooble.org/desc/101",
                        "updated": "2026-11-29T08:00:00",
                    }
                ],
            },
        )

    provider = JoobleIndiaProvider(settings, transport=httpx.MockTransport(_ok_handler))
    res = provider.search(JobSearchQuery(keywords="DevOps", location="Hyderabad"))
    assert seen_body["keywords"] == "DevOps IT"
    assert seen_body["location"] == "Hyderabad"
    assert len(res.vacancies) == 1
    assert res.vacancies[0].city == "Hyderabad"
    assert res.vacancies[0].salary_verified is False
    assert res.vacancies[0].salary_min is None

    def _leak_url_err(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Connection reset at {req.url}")

    p_err = JoobleIndiaProvider(settings, transport=httpx.MockTransport(_leak_url_err))
    with pytest.raises(ProviderResponseError) as exc_info:
        p_err.search(JobSearchQuery(keywords="DevOps"))
    assert "jooble_secret_789" not in str(exc_info.value)


def test_remotive_provider_filters_it_categories_and_india_eligibility(tmp_path: Path) -> None:
    """Remotive adapter excludes non-IT categories and non-India locations cleanly."""
    settings = load_settings(project_root=tmp_path, environ={})

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["category"] == "data"
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "Senior Python Data Engineer",
                        "company_name": "Global Data Co",
                        "category": "Data and Analytics",
                        "job_type": "full_time",
                        "publication_date": "2026-11-28T12:00:00",
                        "candidate_required_location": "Worldwide",
                        "salary": "$100k",
                        "description": "<p>Python SQL ETL pipelines</p>",
                        "url": "https://remotive.com/remote-jobs/data/1",
                    },
                    {
                        "id": 2,
                        "title": "Python Data Engineer",
                        "company_name": "EU Only Co",
                        "category": "Data and Analytics",
                        "candidate_required_location": "Europe, EMEA",
                        "description": "Python SQL",
                        "url": "https://remotive.com/remote-jobs/data/2",
                    },
                    {
                        "id": 3,
                        "title": "Customer Support Specialist",
                        "company_name": "Support Co",
                        "category": "Customer Service",
                        "candidate_required_location": "India",
                        "description": "Python support",
                        "url": "https://remotive.com/remote-jobs/cs/3",
                    },
                ]
            },
        )

    provider = RemotiveRemoteProvider(settings, transport=httpx.MockTransport(_handler))
    res = provider.search(
        JobSearchQuery(keywords="Python", category="Data Science", page=1, results_per_page=10)
    )
    assert res.total_available == 1
    assert len(res.vacancies) == 1
    v = res.vacancies[0]
    assert v.external_job_id == "1"
    assert v.is_remote is True
    assert v.city == "Remote (India-Eligible)"
    assert v.salary_verified is False
