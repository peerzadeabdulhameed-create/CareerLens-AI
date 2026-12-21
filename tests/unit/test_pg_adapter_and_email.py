"""Unit tests for PostgreSQL adapter, SQL migration scripts, and transactional Email providers."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

import httpx
import pytest

from careerlens.config import load_settings
from careerlens.db import pg_schema as pg_schema_mod
from careerlens.db.pg_adapter import (
    CompatRow,
    DbContext,
    PostgresConnectionAdapter,
    apply_pg_transaction_context,
    build_pg_conninfo,
    translate_qmark_to_percent_s,
)
from careerlens.db.pg_schema import (
    PG_MIGRATION_LOCK_KEY,
    _split_top_level_statements,
    apply_pg_migrations_with_owner_conn,
    ensure_migration_owner_conninfo,
    init_pg_database,
    load_pg_sql_scripts,
    ordered_pg_migration_names,
    requires_non_transactional_execution,
)
from careerlens.db.schema import EXPECTED_TABLES
from careerlens.security.auth import _normalize_login_identifier
from careerlens.security.email_provider import (
    DisabledEmailProvider,
    EmailDeliveryError,
    ResendEmailProvider,
    SmtpEmailProvider,
    build_email_provider,
)


def test_translate_qmark_preserves_quoted_strings_and_escapes_percent() -> None:
    """qmark->%s rewrites placeholders while protecting string literals, comments, and LIKE."""
    sql = (
        "SELECT '?' AS q, \"%pct\" FROM t WHERE a = ? AND note LIKE '%py%' /* ? */ -- ?\nAND b = ?"
    )
    translated = translate_qmark_to_percent_s(sql, escape_percent=True)
    assert translated.count("%s") == 2
    assert "'?'" in translated
    assert '"%%pct"' in translated
    assert "'%%py%%'" in translated

    raw_ddl = translate_qmark_to_percent_s("CREATE INDEX x ON t(a) WHERE a LIKE '%?%';", escape_percent=False)
    assert "'%?%'" in raw_ddl
    assert "%%" not in raw_ddl


def test_compat_row_and_pg_conninfo_supavisor_detection() -> None:
    """CompatRow supports positional & dict indexing; port 6543 enables transaction pooler mode."""
    row = CompatRow(("id", "email"), (42, "dev@example.in"))
    assert row[0] == 42
    assert row["id"] == 42
    assert dict(row) == {"id": 42, "email": "dev@example.in"}
    assert list(row.keys()) == ["id", "email"]

    tx_dsn, is_tx = build_pg_conninfo(
        "postgresql://careerlens_app_user:secret@aws-0-ap-south-1.pooler.supabase.com:6543/postgres",
        sslmode="require",
    )
    assert is_tx is True
    assert "sslmode=require" in tx_dsn

    sess_dsn, is_tx_sess = build_pg_conninfo(
        "postgres://postgres:secret@aws-0-ap-south-1.pooler.supabase.com:5432/postgres?sslmode=verify-full",
        sslmode="require",
    )
    assert is_tx_sess is False
    assert "sslmode=verify-full" in sess_dsn


class _FakePgCursor:
    def __init__(self, executed: list[tuple[str, Any]]) -> None:
        self.description: list[Any] = []
        self.rowcount = 1
        self._executed = executed

    def execute(self, sql: str, params: Any = None) -> None:
        self._executed.append((sql, params))

    def executemany(self, sql: str, seq: Any) -> None:
        self._executed.append((sql, list(seq)))

    def fetchone(self) -> Any:
        return None

    def fetchall(self) -> list[Any]:
        return []

    def close(self) -> None:
        return None


class _FakePgRawConn:
    def __init__(self) -> None:
        self.executed: list[tuple[str, Any]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self) -> _FakePgCursor:
        return _FakePgCursor(self.executed)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


def test_apply_pg_transaction_context_binds_local_rls_config() -> None:
    """apply_pg_transaction_context binds set_config(..., is_local=true) cleanly."""
    raw = _FakePgRawConn()
    adapter = PostgresConnectionAdapter(raw)
    apply_pg_transaction_context(adapter, DbContext(user_id=9, role="user", system_scope=False))
    sql, params = raw.executed[-1]
    assert "set_config('app.current_user_id', %s, true)" in sql
    assert "set_config('app.current_user_role', %s, true)" in sql
    assert "set_config('app.system_scope', %s, true)" in sql
    assert params == ("9", "user", "false")

    adapter.commit()
    adapter.rollback()
    adapter.close()
    assert raw.commits == 1
    assert raw.rollbacks == 1
    assert raw.closed is True


def test_pg_sql_scripts_cover_all_expected_tables_and_security_definer_helpers() -> None:
    """Supabase SQL migration bundle defines every table, FORCE RLS, and SECURITY DEFINER RPC."""
    root = Path(__file__).resolve().parents[2]
    scripts = load_pg_sql_scripts(root)
    schema_sql = scripts["001_schema.sql"]
    rls_sql = scripts["002_roles_and_rls.sql"]
    helpers_sql = scripts["003_auth_helpers.sql"]
    bucket_sql = scripts["004_storage_bucket.sql"]

    assert "ENABLE ROW LEVEL SECURITY" in rls_sql
    assert "FORCE ROW LEVEL SECURITY" in rls_sql
    for table in EXPECTED_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS public.{table}" in schema_sql
        assert f"'{table}'" in rls_sql

    for fn_name in (
        "fn_auth_lookup_login",
        "fn_auth_record_login_result",
        "fn_auth_register_user",
        "fn_auth_change_password",
        "fn_auth_issue_reset_otp",
        "fn_auth_lock_active_otp",
        "fn_auth_record_otp_verify_outcome",
        "fn_auth_complete_otp_reset",
    ):
        assert fn_name in helpers_sql
    assert "SECURITY DEFINER" in helpers_sql
    assert "careerlens-resumes" in bucket_sql

    # Task 1: Storage bucket policy must be RESTRICTIVE and avoid permissive bucket_id <>
    assert "AS RESTRICTIVE" in bucket_sql
    assert "bucket_id IS DISTINCT FROM 'careerlens-resumes'" in bucket_sql
    assert "USING (bucket_id <> 'careerlens-resumes')" not in bucket_sql

    # Task 2 & Task 5: auth_events/audit_logs/user_approval_history/api_usage_log append-only
    assert "auth_events_insert_scoped" in rls_sql
    for tbl in ("audit_logs", "auth_events", "user_approval_history", "api_usage_log"):
        assert f"REVOKE ALL ON TABLE public.{tbl} FROM careerlens_app_user;" in rls_sql
        assert f"GRANT SELECT, INSERT ON TABLE public.{tbl} TO careerlens_app_user;" in rls_sql
    assert "CREATE POLICY user_approval_history_admin_only" not in rls_sql
    assert "user_approval_history_select_admin" in rls_sql
    assert "user_approval_history_insert_admin" in rls_sql

    # Task 5: Ordinary users must not write job_vacancies or job_search_cache
    for removed_policy in (
        "CREATE POLICY job_vacancies_runtime_upsert",
        "CREATE POLICY job_vacancies_runtime_update",
        "CREATE POLICY job_search_cache_runtime_write",
    ):
        assert removed_policy not in rls_sql

    # Task 3: Privileged column protection on public.users (grants + trigger + RPC)
    assert "REVOKE UPDATE ON TABLE public.users FROM careerlens_app_user;" in rls_sql
    assert "fn_users_protect_privileged_columns" in rls_sql
    assert "trg_users_protect_privileged_columns" in rls_sql
    assert "GRANT EXECUTE ON FUNCTION public.fn_auth_change_password" in helpers_sql

    # Task 4: Verification of migration order, non-tx detection, and storage provisioning
    assert ordered_pg_migration_names() == (
        "001_schema.sql",
        "002_roles_and_rls.sql",
        "003_auth_helpers.sql",
        "004_storage_bucket.sql",
    )
    for script_sql in scripts.values():
        assert requires_non_transactional_execution(script_sql) is False
    assert requires_non_transactional_execution("CREATE INDEX CONCURRENTLY ix ON t(a);") is True
    assert "storage_bucket" in schema_sql
    assert "storage_object_key" in schema_sql

    # Task 5: Registration notification in 003_auth_helpers.sql must mask p_email
    assert "SPLIT_PART(p_email, '@', 1)" in helpers_sql
    assert "' (' || p_email || ')'" not in helpers_sql

    # Task 2: BOOLEAN queries in ingestor.py and matcher.py must use TRUE, not = 1
    ingestor_src = (root / "src" / "careerlens" / "data_pipeline" / "ingestor.py").read_text(
        encoding="utf-8"
    )
    matcher_src = (root / "src" / "careerlens" / "nlp" / "matcher.py").read_text(
        encoding="utf-8"
    )
    assert "is_active = 1" not in ingestor_src
    assert "is_active = 1" not in matcher_src


def test_pg_migration_runner_locking_idempotency_and_failure_tracking() -> None:
    """Migrations acquire advisory lock, skip applied checksums, and record failures cleanly."""
    recorded_statuses: dict[str, tuple[str, str]] = {}
    executed_sql: list[str] = []
    lock_events: list[str] = []

    class _FakeMigrationCursor:
        def __init__(self) -> None:
            self._row: tuple[str, str] | None = None
            self.description: list[Any] = []
            self.rowcount = 1

        def execute(self, sql: str, params: Any = None) -> None:
            executed_sql.append(sql)
            if "FROM public.schema_migrations" in sql and params:
                name = str(params[0])
                st = recorded_statuses.get(name)
                self._row = (st[0], st[1]) if st else None

        def fetchone(self) -> Any:
            return self._row

        def close(self) -> None:
            return None

    class _FakeOwnerConn:
        def __init__(self, *, fail_on: str | None = None) -> None:
            self.autocommit = False
            self.fail_on = fail_on
            self.rollbacks = 0
            self.commits = 0

        def cursor(self) -> _FakeMigrationCursor:
            return _FakeMigrationCursor()

        def execute(self, sql: str, params: Any = None) -> None:
            executed_sql.append(sql)
            if "pg_advisory_lock" in sql:
                assert params == (PG_MIGRATION_LOCK_KEY,)
                lock_events.append("lock")
            elif "pg_advisory_unlock" in sql:
                assert params == (PG_MIGRATION_LOCK_KEY,)
                lock_events.append("unlock")
            elif "INSERT INTO public.schema_migrations" in sql and params:
                recorded_statuses[str(params[0])] = ("running", str(params[1]))
            elif "SET status = 'applied'" in sql and params:
                recorded_statuses[str(params[1])] = ("applied", str(params[0]))
            elif "SET status = 'failed'" in sql and params:
                recorded_statuses[str(params[1])] = ("failed", "")
            elif self.fail_on and self.fail_on in sql:
                raise RuntimeError(f"boom with postgresql://u:s3cr3tpass@host:5432/db in {sql}")

        def commit(self) -> None:
            self.commits += 1

        def rollback(self) -> None:
            self.rollbacks += 1

    scripts = {
        "001_schema.sql": "CREATE TABLE t1 (id BIGINT);",
        "002_roles_and_rls.sql": "ALTER TABLE t1 ENABLE ROW LEVEL SECURITY;",
        "003_auth_helpers.sql": "CREATE FUNCTION fn1() RETURNS VOID AS $$ $$ LANGUAGE sql;",
        "004_storage_bucket.sql": "INSERT INTO storage.buckets VALUES ('careerlens-resumes');",
    }
    ordered = tuple(scripts.keys())

    # 1. Failing 004_storage_bucket.sql must record status='failed', redact secret, and unlock
    failing_conn = _FakeOwnerConn(fail_on="storage.buckets")
    with pytest.raises(RuntimeError, match="004_storage_bucket.sql"):
        apply_pg_migrations_with_owner_conn(
            failing_conn, scripts=scripts, ordered_names=ordered
        )
    assert recorded_statuses["001_schema.sql"][0] == "applied"
    assert recorded_statuses["004_storage_bucket.sql"][0] == "failed"
    assert lock_events == ["lock", "unlock"]

    # 2. Recovery re-runs only incomplete/failed migration (004) and skips 001-003
    executed_sql.clear()
    lock_events.clear()
    seed_calls: list[bool] = []
    ok_conn = _FakeOwnerConn()
    applied = apply_pg_migrations_with_owner_conn(
        ok_conn,
        scripts=scripts,
        ordered_names=ordered,
        seed_fn=lambda _conn: seed_calls.append(True),
    )
    assert applied == ("004_storage_bucket.sql",)
    assert recorded_statuses["004_storage_bucket.sql"][0] == "applied"
    assert seed_calls == [True]
    assert lock_events == ["lock", "unlock"]

    # 3. Third run skips all already-applied checksums cleanly
    applied_again = apply_pg_migrations_with_owner_conn(
        ok_conn, scripts=scripts, ordered_names=ordered
    )
    assert applied_again == ()


def test_resend_provider_httpx_mock_and_secret_scrubbing(tmp_path: Path) -> None:
    """ResendEmailProvider posts valid JSON via httpx and scrubs secrets/OTPs from errors."""
    captured: list[dict[str, Any]] = []
    secret_key = "re_live_super_secret_token_987654"
    otp = "739204"

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("Authorization"),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json={"id": "email_123"})

    provider = ResendEmailProvider(
        api_key=secret_key,
        from_address="noreply@careerlens.example.in",
        transport=httpx.MockTransport(_ok_handler),
    )
    result = provider.send_password_reset_otp(
        to_email="candidate@example.in", otp_code=otp, expires_minutes=5
    )
    assert result.ok is True
    assert result.message_id == "email_123"
    assert captured[0]["auth"] == f"Bearer {secret_key}"
    assert captured[0]["body"]["to"] == ["candidate@example.in"]
    assert otp in captured[0]["body"]["text"]

    def _err_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            500,
            text=f"Upstream rejected key {secret_key} while sending code {otp}",
        )

    failing = ResendEmailProvider(
        api_key=secret_key,
        from_address="noreply@careerlens.example.in",
        transport=httpx.MockTransport(_err_handler),
    )
    with pytest.raises(EmailDeliveryError) as exc_info:
        failing.send_password_reset_otp(
            to_email="candidate@example.in", otp_code=otp, expires_minutes=5
        )
    assert secret_key not in str(exc_info.value)
    assert otp not in str(exc_info.value)

    settings_disabled = load_settings(
        environ={"CAREERLENS_ENV": "testing", "CAREERLENS_DB_PATH": str(tmp_path / "t.db")}
    )
    assert isinstance(build_email_provider(settings_disabled), DisabledEmailProvider)

    settings_smtp = load_settings(
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_PATH": str(tmp_path / "t.db"),
            "EMAIL_PROVIDER": "smtp",
            "EMAIL_FROM_ADDRESS": "noreply@careerlens.example.in",
            "SMTP_HOST": "smtp.example.in",
            "SMTP_PASSWORD": "smtp_secret_password_999",
            "CAREERLENS_OTP_PEPPER": secrets.token_urlsafe(32),
        }
    )
    assert isinstance(build_email_provider(settings_smtp), SmtpEmailProvider)


def test_sql_and_python_login_identifier_normalization() -> None:
    """Verify SQL login/reset normalization mirrors Python identifier rules strictly."""
    root = Path(__file__).resolve().parents[2]
    helpers_sql = (root / "supabase" / "sql" / "003_auth_helpers.sql").read_text(encoding="utf-8")

    # Reject buggy LTRIM(..., '@') stripping on SQL helpers
    assert "LTRIM(COALESCE(p_identifier, ''), '@')" not in helpers_sql

    for fn_name in ("fn_auth_lookup_login", "fn_auth_redeem_password_reset"):
        start = helpers_sql.index(f"CREATE OR REPLACE FUNCTION public.{fn_name}")
        end = helpers_sql.index("$$;", start)
        fn_body = helpers_sql[start:end]
        assert "BTRIM(COALESCE(p_identifier, ''), E' \\t\\r\\n\\v\\f')" in fn_body
        assert (
            "LEFT(v_trimmed, 1) = '@' AND POSITION('@' IN SUBSTRING(v_trimmed FROM 2)) = 0"
            in fn_body
        )

    def _sql_normalize_sim(raw: str | None) -> str:
        trimmed = (raw or "").strip(" \t\r\n\v\f")
        if trimmed.startswith("@") and "@" not in trimmed[1:]:
            return trimmed[1:].strip(" \t\r\n\v\f").lower()
        return trimmed.lower()

    cases = [
        ("  alice  ", "alice"),
        ("  @Alice  ", "alice"),
        ("  @ Alice  ", "alice"),
        ("  @@alice  ", "@@alice"),
        ("@alice@example.in", "@alice@example.in"),
        ("  Alice@Example.COM  ", "alice@example.com"),
        ("  @  ", ""),
        ("   ", ""),
    ]
    for raw, expected in cases:
        assert _normalize_login_identifier(raw) == expected
        assert _sql_normalize_sim(raw) == expected


def test_pg_migration_pooler_rejection_legacy_detection_and_dollar_splitting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject pooler :6543, block legacy untracked DBs, and split $$ cleanly."""
    # 1. Supavisor transaction pooler (:6543) must be rejected before pg_advisory_lock
    with pytest.raises(RuntimeError, match="6543"):
        ensure_migration_owner_conninfo(
            "postgresql://postgres:secret@aws-0-ap-south-1.pooler.supabase.com:6543/postgres",
            sslmode="require",
        )
    direct_conninfo = ensure_migration_owner_conninfo(
        "postgresql://postgres:secret@db.example.supabase.co:5432/postgres",
        sslmode="require",
    )
    assert "5432" in direct_conninfo

    # 2. Dollar-quoted PL/pgSQL and quoted semicolons must not split prematurely
    sql_bundle = """
    -- comment; should be ignored
    CREATE FUNCTION public.demo_fn() RETURNS TEXT AS $body$
    BEGIN
        RETURN 'a;b';
    END;
    $body$ LANGUAGE plpgsql;
    DO $$ BEGIN RAISE NOTICE 'x;y'; END $$;
    CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_demo ON public.users(username);
    """
    stmts = _split_top_level_statements(sql_bundle)
    assert len(stmts) == 3
    assert "RETURN 'a;b';" in stmts[0]
    assert "$body$ LANGUAGE plpgsql;" in stmts[0]
    assert "DO $$ BEGIN RAISE NOTICE 'x;y'; END $$;" == stmts[1]
    assert "CREATE INDEX CONCURRENTLY" in stmts[2]

    # 3. init_pg_database must fail closed for legacy untracked DBs and pooler owner URLs
    class _StubPgConn:
        def __init__(self, *a, **kw) -> None:
            del a, kw

    class _TxCtx:
        def __init__(self, *a, **kw) -> None:
            del a, kw
            self._conn = _StubPgConn()

        def __enter__(self) -> _StubPgConn:
            return self._conn

        def __exit__(self, *exc: Any) -> bool:
            return False

    monkeypatch.setattr("careerlens.db.connection.transaction", _TxCtx)
    monkeypatch.setattr(pg_schema_mod, "PostgresConnectionAdapter", _StubPgConn)
    monkeypatch.setattr(pg_schema_mod, "get_pg_table_names", lambda _c: EXPECTED_TABLES)

    # Legacy untracked DB (all 33 tables exist, schema_migrations empty) with no owner URL
    monkeypatch.setattr(pg_schema_mod, "_get_migration_statuses", lambda _c: {})
    no_owner_settings = load_settings(
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_BACKEND": "postgres",
            "CAREERLENS_DB_URL": "postgresql://careerlens_app_user:pw@db.example.co:6543/postgres",
        }
    )
    with pytest.raises(RuntimeError, match="Legacy or untracked"):
        init_pg_database(
            no_owner_settings,
            expected_tables=EXPECTED_TABLES,
            seed_fn=lambda _c: None,
        )

    # Pooler :6543 owner URL must fail closed before psycopg.connect
    pooler_owner_settings = load_settings(
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_BACKEND": "postgres",
            "CAREERLENS_DB_URL": "postgresql://careerlens_app_user:pw@db.example.co:6543/postgres",
            "CAREERLENS_DB_OWNER_URL": "postgresql://postgres:pw@aws-0.pooler.supabase.com:6543/postgres",
        }
    )
    with pytest.raises(RuntimeError, match="6543"):
        init_pg_database(
            pooler_owner_settings,
            expected_tables=EXPECTED_TABLES,
            seed_fn=lambda _c: None,
        )


def test_ensure_active_dataset_loaded_skips_sqlite_backup_on_postgres(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dataset bootstrap uses system_scope on Postgres and never invokes SQLite backups."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    from careerlens.config import load_settings
    from careerlens.data_pipeline import ingestor as ingestor_mod
    from careerlens.security import backup as backup_mod

    processed_dir = tmp_path / "processed"
    processed_dir.mkdir(parents=True)
    (processed_dir / "india_it_taxonomy_v2.json").write_text("{}", encoding="utf-8")

    pg_settings = load_settings(
        project_root=tmp_path,
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_BACKEND": "postgres",
            "CAREERLENS_DB_URL": "postgresql://careerlens_app_user:pw@localhost:5432/postgres",
        },
    )

    from careerlens.data_pipeline.validators import ValidationSummary

    fake_summary = ValidationSummary(
        input_occupations=1,
        accepted_occupations=1,
        duplicate_occupations_removed=0,
        input_skills=1,
        accepted_skills=1,
        duplicate_skills_removed=0,
        input_relations=1,
        accepted_relations=1,
        duplicate_relations_removed=0,
        orphan_relations_removed=0,
        rejected_invalid_count=0,
        covered_categories=["Software Development"],
        missing_categories=[],
        rejection_samples=[],
    )
    fake_bundle = SimpleNamespace(checksum_sha256="abc123", version_tag="v2.0.0", summary=fake_summary)
    monkeypatch.setattr(ingestor_mod, "load_processed_dataset_bundle", lambda _p: fake_bundle)

    captured_contexts: list[Any] = []

    class _FakeCursor:
        def __init__(self, row: Any) -> None:
            self._row = row

        def fetchone(self) -> Any:
            return self._row

    class _FakeConn:
        def execute(self, sql: str, _params: tuple[Any, ...] = ()) -> _FakeCursor:
            if "FROM dataset_versions" in sql:
                return _FakeCursor(None)
            if "FROM users" in sql:
                return _FakeCursor((5,))
            if "FROM resumes" in sql:
                return _FakeCursor((2,))
            raise AssertionError(f"Unexpected SQL: {sql}")

    @contextmanager
    def _fake_tx(_target: Any, *, read_only: bool = False, context: Any = None):
        assert read_only is True
        captured_contexts.append(context)
        yield _FakeConn()

    monkeypatch.setattr(ingestor_mod, "transaction", _fake_tx)
    monkeypatch.setattr(
        backup_mod,
        "create_verified_backup",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("SQLite backup must not run")),
    )
    monkeypatch.setattr(
        ingestor_mod,
        "stage_dataset_bundle",
        lambda *_a, **_kw: ingestor_mod.DatasetIngestResult(
            dataset_version_id=7,
            validation_status="staged",
            already_existed=False,
            summary=fake_summary,
        ),
    )
    activated: list[int] = []
    monkeypatch.setattr(
        ingestor_mod,
        "activate_dataset_version",
        lambda _db, vid, **_kw: activated.append(int(vid)),
    )

    res = ingestor_mod.ensure_active_dataset_loaded(
        pg_settings,
        processed_dir=processed_dir,
        backups_dir=tmp_path / "backups",
    )
    assert res is not None
    assert res.validation_status == "active"
    assert activated == [7]
    assert len(captured_contexts) == 1
    assert captured_contexts[0] is not None
    assert captured_contexts[0].system_scope is True
