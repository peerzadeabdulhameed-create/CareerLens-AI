"""Regression tests for PostgreSQL DatatypeMismatch in JobSearchManager._store_provider_response."""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import careerlens.providers.manager as mgr_mod
from careerlens.config import load_settings
from careerlens.db.schema import init_database
from careerlens.providers.base import (
    JobSearchQuery,
    NormalizedVacancy,
    ProviderSearchResponse,
)
from careerlens.providers.manager import JobSearchManager, list_cached_vacancies

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _sample_vacancy(*, ext_id: str = "ext-101") -> NormalizedVacancy:
    return NormalizedVacancy(
        provider_name="greenhouse",
        external_job_id=ext_id,
        dedup_hash=f"dedup-{ext_id}",
        title="Backend Python Intern",
        company_name="Acme India",
        location_raw="Bengaluru, India",
        city="Bengaluru",
        state="Karnataka",
        country="India",
        is_remote=False,
        category_tag="IT",
        description_snippet="Python and FastAPI internship.",
        salary_min=25000.0,
        salary_max=35000.0,
        salary_currency="INR",
        salary_period="month",
        salary_is_predicted=False,
        salary_verified=True,
        contract_type="internship",
        posted_at="2026-12-26",
        redirect_url="https://example.com/jobs/101",
        apply_url="https://example.com/jobs/101/apply",
        raw_payload_hash="raw-101",
        work_mode="onsite",
        employment_type="internship",
        experience_tier="fresher",
        compensation_status="confirmed_paid",
        compensation_type="range",
        compensation_raw_text="INR 25,000-35,000/month",
        compensation_source="provider_structured",
        stipend_monthly_inr=30000.0,
        university_nomination_required=False,
        safety_status="verified_official",
        fee_status="confirmed_no_fee",
        fetched_at=datetime.now(UTC).isoformat(timespec="seconds"),
        expires_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )


def _extract_insert_pairs(sql: str) -> list[tuple[str, str]]:
    """Pair every INSERT INTO job_vacancies column name with its VALUES expression."""
    m = re.search(
        r"INSERT\s+INTO\s+job_vacancies\s*\((.*?)\)\s*VALUES\s*\((.*?)\)\s*ON\s+CONFLICT",
        sql,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert m is not None, "Could not locate INSERT INTO job_vacancies VALUES clause."
    cols = [c.strip() for c in m.group(1).split(",") if c.strip()]
    vals = [v.strip() for v in m.group(2).split(",") if v.strip()]
    assert len(cols) == len(vals), f"Column count ({len(cols)}) != VALUES count ({len(vals)})"
    return list(zip(cols, vals, strict=True))


def test_store_provider_response_uses_postgres_safe_boolean_types(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject literal integer 1/0 or Python int values for PostgreSQL BOOLEAN columns."""
    settings = load_settings(project_root=PROJECT_ROOT, environ={"CAREERLENS_ENV": "testing"})
    mgr = JobSearchManager(settings, providers={})

    captured_calls: list[tuple[str, str, list[Any]]] = []

    class _StrictPgConn:
        def executemany(self, sql: str, params_seq: Any) -> None:
            captured_calls.append(("executemany", sql, list(params_seq)))

        def execute(self, sql: str, params: Any = ()) -> None:
            captured_calls.append(("execute", sql, list(params)))

    @contextmanager
    def _fake_tx(_target: Any, **_kw: Any):
        yield _StrictPgConn()

    monkeypatch.setattr(mgr_mod, "transaction", _fake_tx)
    monkeypatch.setattr(mgr_mod, "invalidate_vacancy_analytics_cache", lambda: None)

    resp = ProviderSearchResponse(
        provider_name="greenhouse",
        vacancies=(_sample_vacancy(),),
        page=1,
        http_status=200,
        latency_ms=42,
        attribution_text="Greenhouse",
        attribution_url="https://example.com",
    )
    mgr._store_provider_response(
        tmp_path / "unused.db",
        "greenhouse",
        JobSearchQuery(keywords="Python", location="Bengaluru"),
        resp,
    )

    assert len(captured_calls) == 2
    kind, vac_sql, rows = captured_calls[0]
    assert kind == "executemany"
    assert len(rows) == 1
    params = rows[0]

    pairs = _extract_insert_pairs(vac_sql)
    pg_bool_cols = {
        "is_remote",
        "salary_is_predicted",
        "salary_verified",
        "is_active",
        "university_nomination_required",
    }

    p_idx = 0
    for col, expr in pairs:
        if expr == "?":
            val = params[p_idx]
            p_idx += 1
            if col in pg_bool_cols:
                assert val is None or type(val) is bool, (
                    f"PG BOOLEAN column {col!r} received {type(val).__name__} ({val!r}); "
                    "expected bool or None."
                )
        elif col in pg_bool_cols:
            assert expr.upper() in {"TRUE", "FALSE", "NULL"}, (
                f"PG BOOLEAN column {col!r} used non-boolean SQL literal {expr!r} "
                "(causes psycopg.errors.DatatypeMismatch on PostgreSQL)."
            )
    assert p_idx == len(params), f"Unconsumed parameters: {p_idx} != {len(params)}"


def test_store_provider_response_sqlite_roundtrip_and_cache_hit(tmp_path: Path) -> None:
    """Verify SQLite insert, ON CONFLICT update, is_active=TRUE, and search cache hit."""
    db_path = tmp_path / "vac_fix.db"
    init_database(db_path)
    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={"CAREERLENS_DB_PATH": str(db_path), "CAREERLENS_ENV": "testing"},
    )
    mgr = JobSearchManager(settings, providers={})
    query = JobSearchQuery(keywords="Python", location="Bengaluru")
    vac = _sample_vacancy(ext_id="ext-202")
    resp = ProviderSearchResponse(
        provider_name="greenhouse",
        vacancies=(vac,),
        page=1,
        http_status=200,
        latency_ms=35,
        attribution_text="Greenhouse",
        attribution_url="https://example.com",
    )

    # First insert
    mgr._store_provider_response(db_path, "greenhouse", query, resp)
    # Conflict upsert
    mgr._store_provider_response(db_path, "greenhouse", query, resp)

    cached = list_cached_vacancies(db_path, employment_type="internship", limit=10)
    assert len(cached) == 1
    assert cached[0].external_job_id == "ext-202"

    hit = mgr._get_cached_search(db_path, "greenhouse", query)
    assert hit is not None
    assert [v.external_job_id for v in hit[0]] == ["ext-202"]


def test_sync_user_notifications_uses_postgres_safe_boolean_literal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject literal integer 0 for PostgreSQL BOOLEAN column user_notifications.is_read."""
    import careerlens.db.repositories as repos
    from careerlens.db.repositories import list_user_notifications, sync_user_notifications
    from careerlens.security.auth import register_user

    db_path = tmp_path / "notif_fix.db"
    init_database(db_path)
    user = register_user(
        db_path,
        username="notif_bool_u",
        full_name="Notif Bool",
        email="notifbool@example.in",
        password="StrongPassword!123",
    )

    executed_sql: list[str] = []
    orig_tx = repos.transaction

    @contextmanager
    def _proxy_tx(*args: Any, **kwargs: Any):
        with orig_tx(*args, **kwargs) as conn:
            class _Proxy:
                def execute(self, sql: str, *a: Any, **kw: Any) -> Any:
                    executed_sql.append(sql)
                    return conn.execute(sql, *a, **kw)

                def __getattr__(self, name: str) -> Any:
                    return getattr(conn, name)

            yield _Proxy()

    monkeypatch.setattr(repos, "transaction", _proxy_tx)

    sync_user_notifications(
        db_path,
        actor=user,
        target_user_id=user.id,
        notifications=[
            {
                "notif_key": "welcome_check",
                "title": "Welcome",
                "message": "Profile ready",
                "severity": "info",
                "target_url_path": "dashboard",
            }
        ],
    )
    insert_sqls = [s for s in executed_sql if "INSERT INTO user_notifications" in s]
    assert len(insert_sqls) == 1
    assert "FALSE" in insert_sqls[0].upper()
    assert ", 0," not in insert_sqls[0]

    monkeypatch.setattr(repos, "transaction", orig_tx)
    rows = list_user_notifications(db_path, actor=user, target_user_id=user.id)
    assert len(rows) == 1
    assert bool(rows[0]["is_read"]) is False
