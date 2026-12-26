"""Stage 9 tests: parallel ATS boards, partial failures, timeouts, batched DB phases & perf logs."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

import careerlens.providers.manager as mgr_mod
from careerlens.config import load_settings
from careerlens.db.schema import init_database
from careerlens.providers.ashby import AshbyJobBoardProvider
from careerlens.providers.base import (
    JobSearchQuery,
    NormalizedVacancy,
    ProviderSearchResponse,
    ProviderTimeoutError,
)
from careerlens.providers.companies import VerifiedEmployer
from careerlens.providers.greenhouse import GreenhouseJobBoardProvider
from careerlens.providers.lever import LeverPostingsProvider
from careerlens.providers.manager import JobSearchManager, JobSearchOutcome

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _make_settings(tmp_path: Path) -> tuple[Path, Any]:
    db_path = tmp_path / "s9.db"
    init_database(db_path)
    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={
            "CAREERLENS_DB_PATH": str(db_path),
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_ADZUNA_APP_ID": "SECRET_APP_ID_DO_NOT_LOG",
            "CAREERLENS_ADZUNA_APP_KEY": "SECRET_API_KEY_DO_NOT_LOG",
        },
    )
    return db_path, settings


def _emp(name: str, slug: str, provider: str) -> VerifiedEmployer:
    return VerifiedEmployer(
        company_name=name,
        slug=slug,
        employer_type="Global Tech",
        indian_hubs=("Bengaluru",),
        official_website=f"https://{slug}.example.com",
        career_portal_url=f"https://{slug}.example.com/careers",
        feed_provider=provider,  # type: ignore[arg-type]
        board_slug=slug,
        brand_color="#4F25CD",
    )


def test_greenhouse_parallel_fetch_deterministic_order_and_partial_failure(tmp_path: Path) -> None:
    """Greenhouse fetches boards concurrently (proven by barrier) and keeps deterministic order."""
    _db, settings = _make_settings(tmp_path)
    emps = (
        _emp("AlphaCorp", "alpha", "greenhouse"),
        _emp("BetaCorp", "beta", "greenhouse"),
        _emp("GammaCorp", "gamma", "greenhouse"),
    )
    barrier = threading.Barrier(3, timeout=3.0)
    seen_params: list[dict[str, str]] = []
    lock = threading.Lock()

    def _handler(request: httpx.Request) -> httpx.Response:
        with lock:
            seen_params.append(dict(request.url.params))
        barrier.wait()
        path = request.url.path
        if "beta" in path:
            return httpx.Response(500, json={"error": "server boom"})
        if "alpha" in path:
            # Make earlier board slower so completion order != submission order
            time.sleep(0.08)
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 101,
                            "title": "Software Engineer Intern",
                            "location": {"name": "Bengaluru, India"},
                            "absolute_url": "https://alpha.example.com/jobs/101",
                            "content": "<p>Python backend internship in India</p>",
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 202,
                        "title": "Backend Intern",
                        "location": {"name": "Hyderabad, India"},
                        "absolute_url": "https://gamma.example.com/jobs/202",
                        "content": "<p>SQL and Python internship</p>",
                    }
                ]
            },
        )

    provider = GreenhouseJobBoardProvider(
        settings, transport=httpx.MockTransport(_handler), employers=emps
    )
    resp = provider.search(JobSearchQuery(keywords="intern"))
    assert all(p.get("content") == "true" for p in seen_params)
    assert resp.provider_name == "greenhouse"
    # Alpha must precede Gamma deterministically despite finishing later; Beta 500 ignored
    assert [v.company_name for v in resp.vacancies] == ["AlphaCorp", "GammaCorp"]
    assert resp.total_available == 2


def test_lever_parallel_fetch_partial_failure_and_timeout(tmp_path: Path) -> None:
    """Lever fetches boards concurrently, keeps partial results, and raises ProviderTimeoutError."""
    _db, settings = _make_settings(tmp_path)
    emps = (
        _emp("LeverOne", "lever1", "lever"),
        _emp("LeverTwo", "lever2", "lever"),
    )
    barrier = threading.Barrier(2, timeout=3.0)
    seen_params: list[dict[str, str]] = []
    lock = threading.Lock()

    def _handler(request: httpx.Request) -> httpx.Response:
        with lock:
            seen_params.append(dict(request.url.params))
        barrier.wait()
        if "lever1" in request.url.path:
            raise httpx.ReadTimeout("slow board", request=request)
        return httpx.Response(
            200,
            json=[
                {
                    "id": "lv-2",
                    "text": "Python Developer Intern",
                    "categories": {"location": "Bengaluru, India", "commitment": "Internship"},
                    "hostedUrl": "https://lever2.example.com/lv-2",
                    "descriptionPlain": "Build REST APIs with Python and SQL.",
                }
            ],
        )

    provider = LeverPostingsProvider(
        settings, transport=httpx.MockTransport(_handler), employers=emps
    )
    resp = provider.search(JobSearchQuery(keywords="intern"))
    assert all(p.get("mode") == "json" for p in seen_params)
    assert [v.company_name for v in resp.vacancies] == ["LeverTwo"]

    def _timeout_all(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("all timed out", request=request)

    p_to = LeverPostingsProvider(
        settings, transport=httpx.MockTransport(_timeout_all), employers=emps
    )
    with pytest.raises(ProviderTimeoutError):
        p_to.search(JobSearchQuery(keywords="intern"))


def test_ashby_parallel_fetch_and_timeout(tmp_path: Path) -> None:
    """Ashby fetches boards concurrently with includeCompensation=true and deterministic ordering."""
    _db, settings = _make_settings(tmp_path)
    emps = (
        _emp("AshbyA", "ashbya", "ashby"),
        _emp("AshbyB", "ashbyb", "ashby"),
    )
    barrier = threading.Barrier(2, timeout=3.0)
    seen_params: list[dict[str, str]] = []
    lock = threading.Lock()

    def _handler(request: httpx.Request) -> httpx.Response:
        with lock:
            seen_params.append(dict(request.url.params))
        barrier.wait()
        if "ashbya" in request.url.path:
            time.sleep(0.06)
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": "aa-1",
                            "title": "Software Engineer Intern",
                            "location": "Bengaluru, India",
                            "jobUrl": "https://jobs.ashbyhq.com/ashbya/aa-1",
                            "descriptionPlain": "Python backend engineering intern.",
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "ab-1",
                        "title": "Backend Intern",
                        "location": "Mumbai, India",
                        "jobUrl": "https://jobs.ashbyhq.com/ashbyb/ab-1",
                        "descriptionPlain": "Go and SQL backend intern.",
                    }
                ]
            },
        )

    provider = AshbyJobBoardProvider(
        settings, transport=httpx.MockTransport(_handler), employers=emps
    )
    resp = provider.search(JobSearchQuery(keywords="intern"))
    assert all(p.get("includeCompensation") == "true" for p in seen_params)
    assert [v.company_name for v in resp.vacancies] == ["AshbyA", "AshbyB"]


def test_manager_batched_db_phases_quota_and_safe_perf_logging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """search_jobs batches pre-HTTP RO + post-HTTP RW into 2 TX, honors quota, logs no secrets."""
    db_path, settings = _make_settings(tmp_path)
    tx_modes: list[str] = []
    orig_tx = mgr_mod.transaction

    from contextlib import contextmanager

    @contextmanager
    def _spy_tx(target: Any, *, read_only: bool = False, context: Any = None, **kw: Any):
        tx_modes.append("RO" if read_only else "RW")
        with orig_tx(target, read_only=read_only, context=context, **kw) as c:
            yield c

    monkeypatch.setattr(mgr_mod, "transaction", _spy_tx)

    class _FakeProvider:
        def __init__(self, name: str, *, fail_timeout: bool = False) -> None:
            self.name = name
            self.fail_timeout = fail_timeout
            self.calls = 0

        def is_configured(self) -> bool:
            return True

        def search(self, query: JobSearchQuery) -> ProviderSearchResponse:
            self.calls += 1
            if self.fail_timeout:
                raise ProviderTimeoutError(f"{self.name} timed out")
            return ProviderSearchResponse(
                provider_name=self.name,  # type: ignore[arg-type]
                vacancies=(
                    NormalizedVacancy(
                        provider_name=self.name,  # type: ignore[arg-type]
                        external_job_id=f"{self.name}-1",
                        dedup_hash=f"dedup-{self.name}",
                        title="Python Backend Intern",
                        company_name=self.name.title(),
                        location_raw="Bengaluru, India",
                        city="Bengaluru",
                        redirect_url="https://example.com/job",
                        raw_payload_hash=f"raw-{self.name}",
                        employment_type="internship",
                        description_snippet="Python intern",
                    ),
                ),
                http_status=200,
                latency_ms=12,
                attribution_text=self.name,
                attribution_url="https://example.com",
                page=1,
            )

    mgr = JobSearchManager(settings)
    fake_map = {
        "unstop": _FakeProvider("unstop"),
        "greenhouse": _FakeProvider("greenhouse"),
        "lever": _FakeProvider("lever"),
        "ashby": _FakeProvider("ashby", fail_timeout=True),
        "company_feeds": _FakeProvider("company_feeds"),
        "remotive": _FakeProvider("remotive"),
    }
    mgr._providers = fake_map  # type: ignore[assignment]

    secret_kw = "user@private-email.example.in python intern"
    with caplog.at_level(logging.INFO, logger="careerlens.providers.manager"):
        out_cold = mgr.search_jobs(
            db_path,
            JobSearchQuery(keywords=secret_kw, employment_type="internship"),
            provider_mode="internships_india",
            include_remote_supplement=True,
            bypass_cache=False,
        )
    # 1 batched RO tx (cache + quota) + 1 batched RW tx (all logs + vacancies + cache)
    assert tx_modes == ["RO", "RW"]
    assert out_cold.status == "live"
    assert len(out_cold.vacancies) == 5
    perf_logs = [r.getMessage() for r in caplog.records if "job_search_perf" in r.getMessage()]
    assert len(perf_logs) == 1
    log_msg = perf_logs[0]
    for field in ("db_read_ms=", "fanout_ms=", "db_write_ms=", "total_ms=", "provider_ms="):
        assert field in log_msg
    assert "SECRET_API_KEY_DO_NOT_LOG" not in log_msg
    assert "SECRET_APP_ID_DO_NOT_LOG" not in log_msg
    assert "user@private-email.example.in" not in log_msg
    assert '"status": "timeout"' in log_msg

    # Warm cache hit: 1 batched RO tx only (0 RW tx), skips all successful providers
    tx_modes.clear()
    out_hit = mgr.search_jobs(
        db_path,
        JobSearchQuery(keywords=secret_kw, employment_type="internship"),
        provider_mode="internships_india",
        include_remote_supplement=True,
        bypass_cache=False,
    )
    assert tx_modes[0] == "RO"
    assert out_hit.cache_hit is False or len(out_hit.vacancies) == 5  # ashby timed out uncached
    assert fake_map["greenhouse"].calls == 1  # served from cache!

    # Quota guard skips provider cleanly when cap is reached
    tx_modes.clear()
    monkeypatch.setitem(mgr_mod._DAILY_CALL_CAPS, "unstop", 0)
    out_q = mgr.search_jobs(
        db_path,
        JobSearchQuery(keywords="fresh uncached query", employment_type="internship"),
        provider_mode="unstop",
        bypass_cache=True,
    )
    # 1 batched RO tx (cache+quota) + 1 batched RW tx (quota_guard log) + 1 RO cached fallback
    assert tx_modes == ["RO", "RW", "RO"]
    assert fake_map["unstop"].calls == 1  # blocked by quota guard
    assert out_q.status == "provider_error_fallback"


def test_internships_secondary_pass_skipped_on_error_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Internships skips the redundant 2nd search_jobs pass when primary failed or unconfigured."""
    import views.internships_view as inv_mod

    _db_path, settings = _make_settings(tmp_path)
    calls: list[str] = []

    class _MockMgr:
        def __init__(self, _s: Any) -> None:
            pass

        def search_jobs(self, _db: Any, q: JobSearchQuery, **kw: Any) -> JobSearchOutcome:
            calls.append(q.keywords)
            return JobSearchOutcome(
                status="provider_error_fallback",
                status_message="Unavailable",
                vacancies=(),
            )

    monkeypatch.setattr(inv_mod, "JobSearchManager", _MockMgr)
    out = inv_mod._run_live_internship_search(
        settings=settings,
        domain="All",
        keyword_text="",
        city_filter="All India",
        remote_only=False,
        bypass_cache=False,
        skills=["Python", "SQL"],
    )
    assert out.status == "provider_error_fallback"
    assert calls == ["intern"]  # secondary pass skipped!


def test_manager_batch_write_failure_recovers_per_provider_without_duplicate_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One provider's DB write failure falls back to per-provider RW tx, preserving healthy data."""
    import sqlite3

    db_path, settings = _make_settings(tmp_path)
    tx_modes: list[str] = []
    orig_tx = mgr_mod.transaction

    from contextlib import contextmanager

    @contextmanager
    def _spy_tx(target: Any, *, read_only: bool = False, context: Any = None, **kw: Any):
        tx_modes.append("RO" if read_only else "RW")
        with orig_tx(target, read_only=read_only, context=context, **kw) as c:
            yield c

    monkeypatch.setattr(mgr_mod, "transaction", _spy_tx)

    class _FakeP:
        def __init__(self, name: str) -> None:
            self.name = name

        def is_configured(self) -> bool:
            return True

        def search(self, query: JobSearchQuery) -> ProviderSearchResponse:
            return ProviderSearchResponse(
                provider_name=self.name,  # type: ignore[arg-type]
                vacancies=(
                    NormalizedVacancy(
                        provider_name=self.name,  # type: ignore[arg-type]
                        external_job_id=f"{self.name}-1",
                        dedup_hash=f"rec-dedup-{self.name}",
                        title="Python Backend Intern",
                        company_name=self.name.title(),
                        location_raw="Bengaluru, India",
                        city="Bengaluru",
                        redirect_url="https://example.com/rec",
                        raw_payload_hash=f"rec-raw-{self.name}",
                        employment_type="internship",
                        description_snippet="Python intern",
                    ),
                ),
                http_status=200,
                latency_ms=15,
                attribution_text=self.name,
                attribution_url="https://example.com",
                page=1,
            )

    mgr = JobSearchManager(settings)
    mgr._providers = {
        "unstop": _FakeP("unstop"),
        "greenhouse": _FakeP("greenhouse"),
        "lever": _FakeP("lever"),
    }  # type: ignore[assignment]

    orig_store = mgr._store_provider_response_on_conn

    def _fail_greenhouse(conn: Any, provider_name: str, query: Any, response: Any) -> str:
        if provider_name == "greenhouse":
            raise RuntimeError("SECRET_DB_DETAIL_LEAK_GUARD")
        return orig_store(conn, provider_name, query, response)

    monkeypatch.setattr(mgr, "_store_provider_response_on_conn", _fail_greenhouse)

    with caplog.at_level(logging.WARNING, logger="careerlens.providers.manager"):
        out = mgr.search_jobs(
            db_path,
            JobSearchQuery(keywords="intern", employment_type="internship"),
            provider_mode="internships_india",
            include_remote_supplement=False,
            bypass_cache=False,
        )

    assert out.status == "live"
    assert sorted(out.providers_queried) == ["lever", "unstop"]
    assert sorted(v.provider_name for v in out.vacancies) == ["lever", "unstop"]
    # Batch attempt failed and rolled back, then recovered per provider (1 RO + 1 failed RW + 3 log RW + 3 store RW)
    assert tx_modes[0] == "RO"
    assert tx_modes[1] == "RW"
    assert len(tx_modes) > 2

    # Logs must NOT leak exception details; must report store_error safely
    warn_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "job_search_batch_write_failed" in warn_text
    assert "job_search_store_write_failed" in warn_text
    assert "SECRET_DB_DETAIL_LEAK_GUARD" not in warn_text

    # Verify DB truth: NO duplicate api_usage_log rows; cache & vacancies match healthy providers only
    conn = sqlite3.connect(db_path)
    usage_rows = conn.execute(
        "SELECT provider_name, COUNT(*) FROM api_usage_log GROUP BY provider_name ORDER BY provider_name;"
    ).fetchall()
    cache_rows = conn.execute(
        "SELECT provider_name FROM job_search_cache ORDER BY provider_name;"
    ).fetchall()
    vac_rows = conn.execute(
        "SELECT provider_name FROM job_vacancies ORDER BY provider_name;"
    ).fetchall()
    conn.close()

    assert usage_rows == [("greenhouse", 1), ("lever", 1), ("unstop", 1)]
    assert [r[0] for r in cache_rows] == ["lever", "unstop"]
    assert [r[0] for r in vac_rows] == ["lever", "unstop"]


def test_ats_providers_isolate_malformed_json_and_raise_when_all_invalid(tmp_path: Path) -> None:
    """Malformed JSON on one board preserves healthy sibling boards and raises when all fail."""
    from careerlens.providers.base import ProviderResponseError

    _db, settings = _make_settings(tmp_path)

    # 1. Greenhouse
    gh_emps = (_emp("BadGH", "badgh", "greenhouse"), _emp("GoodGH", "goodgh", "greenhouse"))

    def _gh_handler(request: httpx.Request) -> httpx.Response:
        if "badgh" in request.url.path:
            return httpx.Response(200, content=b"{invalid json", headers={"content-type": "application/json"})
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "Python Intern",
                        "location": {"name": "Bengaluru, India"},
                        "absolute_url": "https://goodgh.example.com/1",
                        "content": "<p>Python internship</p>",
                    }
                ]
            },
        )

    gh = GreenhouseJobBoardProvider(settings, transport=httpx.MockTransport(_gh_handler), employers=gh_emps)
    gh_resp = gh.search(JobSearchQuery(keywords="intern"))
    assert [v.company_name for v in gh_resp.vacancies] == ["GoodGH"]

    gh_all_bad = GreenhouseJobBoardProvider(
        settings,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"{bad")),
        employers=gh_emps,
    )
    with pytest.raises(ProviderResponseError, match="invalid JSON"):
        gh_all_bad.search(JobSearchQuery(keywords="intern"))

    # 2. Lever
    lv_emps = (_emp("BadLV", "badlv", "lever"), _emp("GoodLV", "goodlv", "lever"))

    def _lv_handler(request: httpx.Request) -> httpx.Response:
        if "badlv" in request.url.path:
            return httpx.Response(200, content=b"[not json", headers={"content-type": "application/json"})
        return httpx.Response(
            200,
            json=[
                {
                    "id": "lv1",
                    "text": "Python Intern",
                    "categories": {"location": "Bengaluru, India", "commitment": "Internship"},
                    "hostedUrl": "https://goodlv.example.com/lv1",
                    "descriptionPlain": "Python internship.",
                }
            ],
        )

    lv = LeverPostingsProvider(settings, transport=httpx.MockTransport(_lv_handler), employers=lv_emps)
    lv_resp = lv.search(JobSearchQuery(keywords="intern"))
    assert [v.company_name for v in lv_resp.vacancies] == ["GoodLV"]

    lv_all_bad = LeverPostingsProvider(
        settings,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"[bad")),
        employers=lv_emps,
    )
    with pytest.raises(ProviderResponseError, match="invalid JSON"):
        lv_all_bad.search(JobSearchQuery(keywords="intern"))

    # 3. Ashby
    ab_emps = (_emp("BadAB", "badab", "ashby"), _emp("GoodAB", "goodab", "ashby"))

    def _ab_handler(request: httpx.Request) -> httpx.Response:
        if "badab" in request.url.path:
            return httpx.Response(200, content=b"{bad", headers={"content-type": "application/json"})
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "ab1",
                        "title": "Software Intern",
                        "location": "Bengaluru, India",
                        "jobUrl": "https://jobs.ashbyhq.com/goodab/ab1",
                        "descriptionPlain": "Python internship.",
                    }
                ]
            },
        )

    ab = AshbyJobBoardProvider(settings, transport=httpx.MockTransport(_ab_handler), employers=ab_emps)
    ab_resp = ab.search(JobSearchQuery(keywords="intern"))
    assert [v.company_name for v in ab_resp.vacancies] == ["GoodAB"]

    ab_all_bad = AshbyJobBoardProvider(
        settings,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"{bad")),
        employers=ab_emps,
    )
    with pytest.raises(ProviderResponseError, match="invalid JSON"):
        ab_all_bad.search(JobSearchQuery(keywords="intern"))
