"""Integration tests for JobSearchManager caching, dedup, quota guard, and fallback."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from careerlens.config import load_settings
from careerlens.db.connection import get_connection, transaction
from careerlens.db.schema import init_database
from careerlens.providers.adzuna import AdzunaIndiaProvider
from careerlens.providers.base import JobSearchQuery
from careerlens.providers.jooble import JoobleIndiaProvider
from careerlens.providers.manager import (
    JobSearchManager,
    clear_vacancy_cache,
    get_api_usage_summary,
    get_vacancy_analytics_summary,
    list_cached_vacancies,
)
from careerlens.providers.remotive import RemotiveRemoteProvider


def test_unconfigured_fallback_never_creates_fake_vacancies(tmp_path: Path) -> None:
    """Auto mode runs public zero-key providers without API keys; empty manager falls back cleanly."""
    db_path = tmp_path / "jobs_offline.db"
    init_database(db_path)
    settings = load_settings(project_root=tmp_path, environ={})

    # When no providers are operational at all -> safe honest fallback, zero fake jobs
    empty_manager = JobSearchManager(settings, providers={})
    outcome = empty_manager.search_jobs(
        db_path,
        JobSearchQuery(keywords="Python", location="Bengaluru"),
        provider_mode="auto",
        include_remote_supplement=False,
    )
    assert outcome.status == "unconfigured_fallback"
    assert outcome.vacancies == ()
    assert "temporarily unavailable" in outcome.status_message.lower()

    # In default auto mode without Adzuna/Jooble keys, operational zero-key providers are selected
    from careerlens.providers.jobsforce import JobsForceIndiaProvider

    auto_mgr = JobSearchManager(
        settings,
        providers={
            "jobsforce": JobsForceIndiaProvider(
                settings,
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(
                        200,
                        json={
                            "results": [
                                {
                                    "id": "jf-auto-1",
                                    "title": "Python Backend Developer",
                                    "summary": "FastAPI PostgreSQL role",
                                    "category": "IT",
                                    "city": "Bengaluru",
                                    "company": "FinServe India",
                                    "url": "https://jobsforceindia.com/jobs/jf-auto-1",
                                    "apply_url": "https://jobsforceindia.com/jobs/jf-auto-1",
                                }
                            ]
                        },
                    )
                ),
            ),
            "adzuna": AdzunaIndiaProvider(settings),
            "jooble": JoobleIndiaProvider(settings),
        },
    )
    auto_out = auto_mgr.search_jobs(
        db_path,
        JobSearchQuery(keywords="Python Backend", location="Bengaluru"),
        provider_mode="auto",
        include_remote_supplement=False,
    )
    assert auto_out.status == "live"
    assert "jobsforce" in auto_out.providers_queried
    assert len(auto_out.vacancies) == 1
    assert "not configured" not in auto_out.status_message.lower()


def test_caching_pagination_deduplication_and_salary_analytics(tmp_path: Path) -> None:
    """Manager caches hits, paginates, deduplicates across providers, and gates salaries."""
    db_path = tmp_path / "jobs_cache.db"
    init_database(db_path)
    settings = load_settings(
        project_root=tmp_path,
        environ={
            "ADZUNA_APP_ID": "id1",
            "ADZUNA_APP_KEY": "key1",
            "JOOBLE_API_KEY": "jkey1",
        },
    )

    adzuna_calls = 0
    jooble_calls = 0

    def _adzuna_handler(request: httpx.Request) -> httpx.Response:
        nonlocal adzuna_calls
        adzuna_calls += 1
        page = request.url.path.rsplit("/", 1)[-1]
        if page == "2":
            return httpx.Response(
                200,
                json={
                    "count": 3,
                    "results": [
                        {
                            "id": "ad-page2",
                            "title": "Cloud Engineer",
                            "description": "AWS Kubernetes Terraform",
                            "redirect_url": "https://www.adzuna.in/land/ad/p2",
                            "company": {"display_name": "CloudNine India"},
                            "location": {"display_name": "Pune, Maharashtra"},
                            "salary_min": 1400000.0,
                            "salary_max": 1800000.0,
                            "salary_is_predicted": 1,  # Predicted: excluded from salary stats
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "count": 3,
                "results": [
                    {
                        "id": "ad-1",
                        "title": "Python Backend Developer",
                        "description": "FastAPI PostgreSQL Bengaluru",
                        "redirect_url": "https://www.adzuna.in/land/ad/1",
                        "company": {"display_name": "Acme Tech India"},
                        "location": {"display_name": "Bangalore, Karnataka"},
                        "salary_min": 1000000.0,
                        "salary_max": 1600000.0,
                        "salary_is_predicted": 0,  # Verified INR annual
                    },
                    {
                        "id": "ad-2",
                        "title": "Remote Data Scientist",
                        "description": "Remote ML Python Hyderabad",
                        "redirect_url": "https://www.adzuna.in/land/ad/2",
                        "company": {"display_name": "DataWorks"},
                        "location": {"display_name": "Remote, India"},
                        "salary_is_predicted": None,
                    },
                ],
            },
        )

    def _jooble_handler(request: httpx.Request) -> httpx.Response:
        nonlocal jooble_calls
        jooble_calls += 1
        return httpx.Response(
            200,
            json={
                "totalCount": 1,
                "jobs": [
                    {
                        "id": "jb-dup-1",
                        # Exact cross-provider duplicate of ad-1!
                        "title": "Python Backend Developer",
                        "company": "Acme Tech India",
                        "location": "Bengaluru, Karnataka",
                        "snippet": "FastAPI PostgreSQL role",
                        "link": "https://in.jooble.org/desc/dup1",
                    }
                ],
            },
        )

    manager = JobSearchManager(
        settings,
        providers={
            "adzuna": AdzunaIndiaProvider(settings, transport=httpx.MockTransport(_adzuna_handler)),
            "jooble": JoobleIndiaProvider(settings, transport=httpx.MockTransport(_jooble_handler)),
            "remotive": RemotiveRemoteProvider(settings),
        },
    )

    # First call hits both Adzuna & Jooble and removes 1 cross-provider duplicate
    q1 = JobSearchQuery(keywords="Python", location="Bengaluru", page=1)
    out1 = manager.search_jobs(db_path, q1, provider_mode="auto")
    assert out1.status == "live"
    assert out1.cache_hit is False
    assert adzuna_calls == 1
    assert jooble_calls == 1
    assert out1.duplicates_removed == 1
    assert len(out1.vacancies) == 2

    # Second identical call serves strictly from SQLite cache (0 extra upstream calls)
    out_cached = manager.search_jobs(db_path, q1, provider_mode="auto")
    assert out_cached.status == "cached"
    assert out_cached.cache_hit is True
    assert adzuna_calls == 1
    assert jooble_calls == 1
    assert len(out_cached.vacancies) == 2

    # Pagination page=2 hits upstream cleanly
    out_p2 = manager.search_jobs(
        db_path,
        JobSearchQuery(keywords="Python", location="Bengaluru", page=2),
        provider_mode="adzuna",
    )
    assert out_p2.status == "live"
    assert adzuna_calls == 2
    assert out_p2.vacancies[0].city == "Pune"
    assert out_p2.vacancies[0].salary_verified is False

    # Parameterized filters over stored vacancies
    assert len(list_cached_vacancies(db_path, city="Bengaluru")) == 2
    assert len(list_cached_vacancies(db_path, remote_only=True)) == 1
    assert len(list_cached_vacancies(db_path, verified_salary_only=True)) == 1

    # Strict separation: occupations table remains empty (zero vacancy pollution)
    conn = get_connection(db_path, read_only=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM occupations;").fetchone()[0] == 0
    finally:
        conn.close()

    # Analytics summary includes only verified INR salaries (ad-1), excludes predicted (ad-page2)
    summary = get_vacancy_analytics_summary(db_path)
    assert summary["total_active_vacancies"] == 4
    sal = summary["verified_salary_stats"]
    assert sal is not None
    assert sal["verified_count"] == 1
    assert sal["currency"] == "INR"
    assert sal["period"] == "annual"
    assert sal["avg_min_inr"] == 1000000.0
    assert sal["avg_max_inr"] == 1600000.0

    usage = {u["provider_name"]: u for u in get_api_usage_summary(db_path)}
    assert usage["adzuna"]["successful_calls"] == 2
    assert usage["jooble"]["successful_calls"] == 1


def test_quota_guard_error_fallback_and_cache_expiration(tmp_path: Path) -> None:
    """Manager enforces daily quota ceiling, falls back on 429/timeout, and purges expired rows."""
    db_path = tmp_path / "jobs_quota.db"
    init_database(db_path)
    settings = load_settings(project_root=tmp_path, environ={})

    remotive_calls = 0

    def _remotive_handler(request: httpx.Request) -> httpx.Response:
        nonlocal remotive_calls
        remotive_calls += 1
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 500 + idx,
                        "title": f"Remote Dev #{idx}",
                        "company_name": "Remote Org",
                        "category": "Software Development",
                        "candidate_required_location": "India",
                        "description": "Python remote role",
                        "url": f"https://remotive.com/remote-jobs/{idx}",
                    }
                    for idx in range(1, 6)
                ]
            },
        )

    manager = JobSearchManager(
        settings,
        providers={
            "remotive": RemotiveRemoteProvider(
                settings, transport=httpx.MockTransport(_remotive_handler)
            )
        },
    )

    # Remotive cap is 4 calls/24h -> 4 distinct cache-bypassed searches succeed, 5th is blocked!
    for page in range(1, 5):
        out = manager.search_jobs(
            db_path,
            JobSearchQuery(keywords="Python", page=page, results_per_page=1),
            provider_mode="remotive",
            bypass_cache=True,
        )
        assert out.status == "live"
    assert remotive_calls == 4

    blocked = manager.search_jobs(
        db_path,
        JobSearchQuery(keywords="Python", page=5, results_per_page=1),
        provider_mode="remotive",
        bypass_cache=True,
    )
    assert remotive_calls == 4  # Quota guard prevented upstream HTTP call!
    assert blocked.status == "provider_error_fallback"
    assert "quota" in blocked.status_message.lower()
    # Falls back to cached Remotive vacancies safely
    assert len(blocked.vacancies) >= 1

    # Verify expiration purge cleans expired records cleanly
    past_iso = (datetime.now(UTC) - timedelta(days=2)).isoformat(timespec="seconds")
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE job_vacancies SET expires_at = ? WHERE external_job_id = '501';",
            (past_iso,),
        )
    purged = clear_vacancy_cache(db_path, expired_only=True)
    assert purged == 1
    assert clear_vacancy_cache(db_path, expired_only=False) == 3
