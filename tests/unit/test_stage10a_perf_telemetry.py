"""Focused unit tests for Stage 10-A opt-in production performance telemetry."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from careerlens import telemetry as tel_mod
from careerlens.db.connection import DbContext, transaction
from careerlens.db.repositories import load_user_workspace_bundle
from careerlens.db.schema import init_database
from careerlens.security.auth import AuthorizationError, register_user


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


def _attach_capture_handler() -> _ListHandler:
    logger = tel_mod.get_perf_logger()
    handler = _ListHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    return handler


def _detach_capture_handler(handler: _ListHandler) -> None:
    tel_mod.get_perf_logger().removeHandler(handler)


def test_perf_telemetry_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CAREERLENS_PERF_LOG", raising=False)
    handler = _attach_capture_handler()
    try:
        with patch.object(tel_mod, "_read_perf_flag_from_st_secrets", return_value=""):
            assert tel_mod.is_perf_log_enabled() is False
            with tel_mod.begin_perf_request_scope() as trace:
                assert trace is None
                tel_mod.record_perf_ms("fp_ms", 12.3)
                tel_mod.record_db_open("sqlite", 2.0)
                tel_mod.record_db_sql(3.0)
                tel_mod.record_db_reset(1.0)
        assert handler.messages == []
    finally:
        _detach_capture_handler(handler)


def test_perf_telemetry_enabled_logs_structured_fields_and_unmeasured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CAREERLENS_PERF_LOG", "1")
    handler = _attach_capture_handler()
    try:
        with tel_mod.begin_perf_request_scope() as trace:
            assert trace is not None
            tel_mod.set_perf_page("/career-recommendations/")
            tel_mod.record_perf_ms("fp_ms", 8.2)
            tel_mod.record_perf_ms("auth_ms", 14.5)
            tel_mod.record_perf_ms("bundle_ms", 42.1)
            tel_mod.record_db_open("postgres", 110.4)
            tel_mod.record_db_sql(65.7)
            tel_mod.record_db_reset(88.9)

        assert len(handler.messages) == 1
        line = handler.messages[0]
        assert "nav_perf corr=" in line
        assert "page=career-recommendations" in line
        assert "backend=postgres" in line
        assert "status=ok" in line
        assert "fp_ms=8.2" in line
        assert "auth_ms=14.5" in line
        assert "bundle_ms=42.1" in line
        assert "db_conns=1" in line
        assert "db_queries=1" in line
        assert "db_open_ms=110.4" in line
        assert "db_sql_ms=65.7" in line
        assert "db_reset_ms=88.9" in line
        # Unmeasured fields must say 'unmeasured', never '0.0'
        assert "render_ms=unmeasured" in line
        assert "notifs_ms=unmeasured" in line
        assert "css_ms=unmeasured" in line
        assert "total_ms=" in line and "total_ms=unmeasured" not in line
    finally:
        _detach_capture_handler(handler)


def test_perf_telemetry_exception_logs_class_only_and_never_leaks_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CAREERLENS_PERF_LOG", "1")
    secret_sentinel = "SECRET_PW_TOKEN_user@example.in_999"
    handler = _attach_capture_handler()
    try:
        with pytest.raises(RuntimeError, match="SECRET_PW_TOKEN"):
            with tel_mod.begin_perf_request_scope():
                tel_mod.set_perf_page("analytics")
                raise RuntimeError(f"boom {secret_sentinel}")

        assert len(handler.messages) == 1
        line = handler.messages[0]
        assert "status=error" in line
        assert "error_type=RuntimeError" in line
        assert secret_sentinel not in line
        assert "user@example.in" not in line
        assert "boom" not in line
    finally:
        _detach_capture_handler(handler)


def test_perf_telemetry_preserves_auth_rls_and_db_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "perf_tel.db"
    init_database(db_path)
    u1 = register_user(
        db_path,
        username="tel_user_one",
        email="tel1.private@example.in",
        full_name="Telemetry One",
        password="StrongPassword2026!",
        role="user",
        require_manual_approval=False,
    )
    u2 = register_user(
        db_path,
        username="tel_user_two",
        email="tel2.private@example.in",
        full_name="Telemetry Two",
        password="StrongPassword2026!",
        role="user",
        require_manual_approval=False,
    )

    monkeypatch.setenv("CAREERLENS_PERF_LOG", "1")
    handler = _attach_capture_handler()
    try:
        with tel_mod.begin_perf_request_scope():
            tel_mod.set_perf_page("dashboard")
            ws = load_user_workspace_bundle(
                db_path,
                actor=u1,
                target_user_id=u1.id,
                include_profile=True,
                include_notifications=True,
            )
            assert ws["profile"] is not None
            with transaction(db_path, read_only=True, context=DbContext(user_id=u1.id, role="user")) as conn:
                assert conn.execute("SELECT 1;").fetchone()[0] == 1

            # Cross-user access must still be denied identically with telemetry enabled
            with pytest.raises(AuthorizationError):
                load_user_workspace_bundle(
                    db_path,
                    actor=u1,
                    target_user_id=u2.id,
                    include_profile=True,
                )

        assert len(handler.messages) == 1
        line = handler.messages[0]
        assert "backend=sqlite" in line
        assert "db_conns=" in line and "db_conns=0" not in line
        assert "bundle_ms=" in line and "bundle_ms=unmeasured" not in line
        # SQLite does not wrap raw sqlite3.Connection -> honestly reported as unmeasured
        assert "db_sql_ms=unmeasured" in line
        assert "db_queries=unmeasured" in line
        # Zero PII / user identifiers / secrets in emitted telemetry line
        for forbidden in (
            "tel_user_one",
            "tel_user_two",
            "tel1.private@example.in",
            "tel2.private@example.in",
            "StrongPassword2026!",
            f"user_id={u1.id}",
            f"user_id={u2.id}",
            "SELECT",
        ):
            assert forbidden not in line
    finally:
        _detach_capture_handler(handler)


def test_perf_telemetry_aggregates_multiple_pg_queries_without_sql_spam(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PostgresConnectionAdapter aggregates query count/time without per-query logs."""
    from careerlens.db.pg_adapter import PostgresConnectionAdapter

    class _FakeCursor:
        description = ()
        rowcount = 0

        def execute(self, sql, params=None):
            del sql, params

        def executemany(self, sql, seq):
            del sql, seq

        def fetchone(self):
            return None

        def fetchall(self):
            return []

    class _FakeRawConn:
        def cursor(self):
            return _FakeCursor()

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setenv("CAREERLENS_PERF_LOG", "1")
    handler = _attach_capture_handler()
    try:
        with tel_mod.begin_perf_request_scope():
            tel_mod.set_perf_page("analytics")
            adapter = PostgresConnectionAdapter(_FakeRawConn())
            adapter._perf_in_open = True
            adapter.execute("SET TRANSACTION READ ONLY;")
            adapter._perf_in_open = False
            for idx in range(5):
                adapter.execute("SELECT * FROM users WHERE email = ?;", (f"p{idx}@secret.in",))
            adapter.close()

        assert len(handler.messages) == 1
        line = handler.messages[0]
        # Only the 5 application queries counted (open setup statement excluded)
        assert "db_queries=5" in line
        assert "db_sql_ms=" in line and "db_sql_ms=unmeasured" not in line
        assert "db_reset_ms=" in line and "db_reset_ms=unmeasured" not in line
        assert "@secret.in" not in line
        assert "SELECT" not in line
    finally:
        _detach_capture_handler(handler)


def test_perf_telemetry_st_secrets_fallback_and_page_sanitization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CAREERLENS_PERF_LOG", raising=False)
    with patch.object(tel_mod, "_read_perf_flag_from_st_secrets", return_value="1"):
        assert tel_mod.is_perf_log_enabled() is True
    assert tel_mod.sanitize_page_name("/foo/bar?email=a@b.com") == "foo-bar"
    assert tel_mod.sanitize_page_name("/analytics#section") == "analytics"
    assert tel_mod.sanitize_page_name("") == "unknown"
