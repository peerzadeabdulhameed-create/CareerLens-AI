"""PostgreSQL (Supabase) schema provisioning, migration tracking, and advisory locking."""

from __future__ import annotations

import hashlib
import importlib
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from careerlens.db.pg_adapter import (
    DbContext,
    PostgresConnectionAdapter,
    apply_pg_transaction_context,
    build_pg_conninfo,
)
from careerlens.security.logging_utils import redact_sensitive_text

if TYPE_CHECKING:
    from careerlens.config import AppSettings

_LOGGER = logging.getLogger(__name__)
PG_MIGRATION_LOCK_KEY = "careerlens_pg_schema_migration_v1"

_SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS public.schema_migrations (
    migration_name TEXT PRIMARY KEY,
    checksum_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'applied', 'failed')),
    error_message TEXT NOT NULL DEFAULT '',
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    applied_at TIMESTAMPTZ NULL
);
"""

_NON_TX_PATTERN = re.compile(
    r"(?i)\b(?:CREATE\s+INDEX\s+CONCURRENTLY|DROP\s+INDEX\s+CONCURRENTLY"
    r"|REINDEX\s+CONCURRENTLY|VACUUM|CLUSTER|ALTER\s+SYSTEM"
    r"|CREATE\s+DATABASE|DROP\s+DATABASE)\b"
)


def _sql_dir(project_root: Path | None = None) -> Path:
    root = project_root if project_root is not None else Path(__file__).resolve().parents[3]
    return root / "supabase" / "sql"


def compute_migration_checksum(sql_text: str) -> str:
    """Return deterministic SHA-256 checksum for a SQL migration script."""
    return hashlib.sha256(sql_text.encode("utf-8")).hexdigest()


def requires_non_transactional_execution(sql_text: str) -> bool:
    """Return True if a migration contains PostgreSQL statements disallowed inside BEGIN/COMMIT."""
    cleaned_lines = []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("--"):
            continue
        cleaned_lines.append(line)
    return bool(_NON_TX_PATTERN.search("\n".join(cleaned_lines)))


def ordered_pg_migration_names(
    *,
    include_rls_and_helpers: bool = True,
    include_storage_bucket: bool = True,
) -> tuple[str, ...]:
    """Return canonical ordered Supabase PostgreSQL migration script filenames."""
    ordered = ["001_schema.sql"]
    if include_rls_and_helpers:
        ordered.extend(["002_roles_and_rls.sql", "003_auth_helpers.sql"])
    if include_storage_bucket:
        ordered.append("004_storage_bucket.sql")
    return tuple(ordered)


def load_pg_sql_scripts(project_root: Path | None = None) -> dict[str, str]:
    """Load ordered PostgreSQL schema, RLS, auth-helper, and storage bucket SQL scripts."""
    base = _sql_dir(project_root)
    names = ordered_pg_migration_names(include_rls_and_helpers=True, include_storage_bucket=True)
    loaded: dict[str, str] = {}
    for name in names:
        path = base / name
        if not path.is_file():
            raise FileNotFoundError(f"Required Supabase SQL migration file not found: {path}")
        loaded[name] = path.read_text(encoding="utf-8")
    return loaded


def get_pg_table_names(conn: PostgresConnectionAdapter) -> list[str]:
    """Return sorted public domain table names from a PostgreSQL connection."""
    rows = conn.execute(
        """
        SELECT tablename
        FROM pg_tables
        WHERE schemaname = 'public'
          AND tablename <> 'schema_migrations'
        ORDER BY tablename;
        """
    ).fetchall()
    return [str(r["tablename"]) for r in rows]


def _get_migration_statuses(
    conn: PostgresConnectionAdapter,
) -> dict[str, tuple[str, str, str]]:
    reg_row = conn.execute(
        "SELECT to_regclass('public.schema_migrations') AS tbl;"
    ).fetchone()
    if reg_row is None or not reg_row["tbl"]:
        return {}
    rows = conn.execute(
        """
        SELECT migration_name, checksum_sha256, status, error_message
        FROM public.schema_migrations;
        """
    ).fetchall()
    return {
        str(r["migration_name"]): (
            str(r["status"]),
            str(r["checksum_sha256"]),
            str(r["error_message"] or ""),
        )
        for r in rows
    }


_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z0-9_]*\$")


def _split_top_level_statements(sql_text: str) -> list[str]:
    """Split top-level SQL statements safely while respecting strings, comments, and $$ blocks."""
    stmts: list[str] = []
    buf: list[str] = []
    n = len(sql_text)
    i = 0
    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False
    dollar_tag: str | None = None

    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                buf.append(ch)
            i += 1
            continue

        if in_block_comment:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append(nxt)
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue

        if dollar_tag is not None:
            if sql_text.startswith(dollar_tag, i):
                buf.append(dollar_tag)
                i += len(dollar_tag)
                dollar_tag = None
                continue
            buf.append(ch)
            i += 1
            continue

        if in_single:
            buf.append(ch)
            if ch == "'" and nxt == "'":
                buf.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            buf.append(ch)
            if ch == '"' and nxt == '"':
                buf.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "-" and nxt == "-":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            buf.append("/*")
            in_block_comment = True
            i += 2
            continue
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue
        if ch == "$":
            match = _DOLLAR_TAG_RE.match(sql_text, i)
            if match is not None:
                dollar_tag = match.group(0)
                buf.append(dollar_tag)
                i += len(dollar_tag)
                continue

        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(f"{stmt};")
            buf.clear()
            i += 1
            continue

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def ensure_migration_owner_conninfo(owner_url: str, *, sslmode: str) -> str:
    """Validate owner migration DSN requires a session/direct connection (not pooler :6543)."""
    conninfo, is_tx_pooler = build_pg_conninfo(owner_url, sslmode=sslmode)
    if is_tx_pooler:
        raise RuntimeError(
            "PostgreSQL schema migrations require a direct or session-mode connection "
            "(for example Supabase port 5432), not Supavisor transaction pooling (port 6543), "
            "because migrations acquire session-level pg_advisory_lock."
        )
    return conninfo


def apply_pg_migrations_with_owner_conn(
    raw_owner: Any,
    *,
    scripts: dict[str, str],
    ordered_names: tuple[str, ...],
    seed_fn: Any | None = None,
    extra_secrets: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Execute pending/changed PostgreSQL migrations under session advisory lock atomically."""
    applied_now: list[str] = []
    adapter = PostgresConnectionAdapter(raw_owner, owns_pool_lease=False)

    raw_owner.execute(_SCHEMA_MIGRATIONS_DDL)
    raw_owner.commit()

    raw_owner.execute(
        "SELECT pg_advisory_lock(hashtext(%s));",
        (PG_MIGRATION_LOCK_KEY,),
    )
    raw_owner.commit()

    try:
        for script_name in ordered_names:
            sql_text = scripts[script_name]
            checksum = compute_migration_checksum(sql_text)
            cur = raw_owner.cursor()
            try:
                cur.execute(
                    """
                    SELECT status, checksum_sha256
                    FROM public.schema_migrations
                    WHERE migration_name = %s;
                    """,
                    (script_name,),
                )
                existing_row = cur.fetchone()
            finally:
                cur.close()

            if (
                existing_row is not None
                and str(existing_row[0]) == "applied"
                and str(existing_row[1]) == checksum
            ):
                raw_owner.commit()
                continue

            raw_owner.execute(
                """
                INSERT INTO public.schema_migrations (
                    migration_name, checksum_sha256, status, error_message, started_at, applied_at
                ) VALUES (%s, %s, 'running', '', NOW(), NULL)
                ON CONFLICT (migration_name) DO UPDATE SET
                    checksum_sha256 = EXCLUDED.checksum_sha256,
                    status = 'running',
                    error_message = '',
                    started_at = NOW(),
                    applied_at = NULL;
                """,
                (script_name, checksum),
            )
            raw_owner.commit()

            non_tx = requires_non_transactional_execution(sql_text)
            try:
                if non_tx:
                    prev_ac = getattr(raw_owner, "autocommit", False)
                    raw_owner.autocommit = True
                    try:
                        for stmt in _split_top_level_statements(sql_text):
                            raw_owner.execute(stmt)
                    finally:
                        raw_owner.autocommit = prev_ac
                else:
                    raw_owner.execute(sql_text)

                raw_owner.execute(
                    """
                    UPDATE public.schema_migrations
                    SET status = 'applied',
                        checksum_sha256 = %s,
                        error_message = '',
                        applied_at = NOW()
                    WHERE migration_name = %s;
                    """,
                    (checksum, script_name),
                )
                raw_owner.commit()
                applied_now.append(script_name)
            except Exception as exc:
                try:
                    raw_owner.rollback()
                except Exception as rb_exc:
                    _LOGGER.debug("Migration rollback cleanup failed (%s)", type(rb_exc).__name__)
                safe_err = redact_sensitive_text(str(exc), extra_secrets=extra_secrets)[:500]
                try:
                    raw_owner.execute(
                        """
                        UPDATE public.schema_migrations
                        SET status = 'failed',
                            error_message = %s,
                            applied_at = NULL
                        WHERE migration_name = %s;
                        """,
                        (safe_err or type(exc).__name__, script_name),
                    )
                    raw_owner.commit()
                except Exception as status_exc:
                    _LOGGER.debug(
                        "Failed persisting migration failure state (%s)",
                        type(status_exc).__name__,
                    )
                    try:
                        raw_owner.rollback()
                    except Exception as rb_exc:
                        _LOGGER.debug(
                            "Migration error-path rollback failed (%s)",
                            type(rb_exc).__name__,
                        )
                raise RuntimeError(
                    f"PostgreSQL migration '{script_name}' failed: {safe_err or type(exc).__name__}"
                ) from exc

        if seed_fn is not None:
            apply_pg_transaction_context(adapter, DbContext(system_scope=True))
            seed_fn(adapter)
            raw_owner.commit()
        return tuple(applied_now)
    finally:
        try:
            raw_owner.rollback()
        except Exception as rb_exc:
            _LOGGER.debug("Migration final rollback skipped (%s)", type(rb_exc).__name__)
        try:
            raw_owner.execute(
                "SELECT pg_advisory_unlock(hashtext(%s));",
                (PG_MIGRATION_LOCK_KEY,),
            )
            raw_owner.commit()
        except Exception as unlock_exc:
            _LOGGER.debug("Migration advisory unlock failed (%s)", type(unlock_exc).__name__)


def init_pg_database(
    settings: AppSettings,
    *,
    expected_tables: tuple[str, ...],
    seed_fn: Any,
    include_rls_and_helpers: bool = True,
    include_storage_bucket: bool = True,
) -> None:
    """Verify or provision PostgreSQL schema, RLS, helpers, and Storage bucket cleanly."""
    from careerlens.db.connection import transaction

    scripts = load_pg_sql_scripts(settings.project_root)
    ordered = ordered_pg_migration_names(
        include_rls_and_helpers=include_rls_and_helpers,
        include_storage_bucket=include_storage_bucket,
    )
    expected_checksums = {name: compute_migration_checksum(scripts[name]) for name in ordered}

    with transaction(
        settings,
        read_only=True,
        context=DbContext(system_scope=True),
    ) as conn:
        assert isinstance(conn, PostgresConnectionAdapter)
        existing = set(get_pg_table_names(conn))
        mig_statuses = _get_migration_statuses(conn)

    all_tables_present = set(expected_tables).issubset(existing)
    failed_or_running = [
        name
        for name, (status, _cs, _err) in mig_statuses.items()
        if status in {"failed", "running"}
    ]
    migrations_current = bool(mig_statuses) and all(
        mig_statuses.get(name, ("", "", ""))[0] == "applied"
        and mig_statuses.get(name, ("", "", ""))[1] == expected_checksums[name]
        for name in ordered
    )

    if all_tables_present and migrations_current:
        with transaction(
            settings,
            read_only=True,
            context=DbContext(system_scope=True),
        ) as check_conn:
            cat_count = int(check_conn.execute("SELECT COUNT(*) FROM it_categories;").fetchone()[0])
            sys_count = int(
                check_conn.execute("SELECT COUNT(*) FROM system_settings;").fetchone()[0]
            )
        if cat_count >= 18 and sys_count >= 4:
            return
        with transaction(settings, context=DbContext(system_scope=True)) as write_conn:
            seed_fn(write_conn)
        return

    if settings.db_owner_url is None:
        if not all_tables_present:
            missing = sorted(set(expected_tables) - existing)
            raise RuntimeError(
                "PostgreSQL schema is missing required tables "
                f"({', '.join(missing[:5])}{'...' if len(missing) > 5 else ''}) and "
                "CAREERLENS_DB_OWNER_URL is not configured to provision schema automatically. "
                "Apply supabase/sql/001_schema.sql through 004_storage_bucket.sql as database "
                "owner first."
            )
        if failed_or_running:
            raise RuntimeError(
                "PostgreSQL migration state is incomplete or failed "
                f"({', '.join(sorted(failed_or_running))}) and CAREERLENS_DB_OWNER_URL is not "
                "configured for recovery."
            )
        if not mig_statuses:
            raise RuntimeError(
                "Legacy or untracked PostgreSQL database detected: domain tables exist, "
                "but public.schema_migrations has no verified records for migrations "
                f"({', '.join(ordered)}) and CAREERLENS_DB_OWNER_URL is not configured. "
                "Run migrations using a direct/session owner connection (not port 6543)."
            )
        pending = [
            n
            for n in ordered
            if mig_statuses.get(n, ("", "", ""))[:2] != ("applied", expected_checksums[n])
        ]
        raise RuntimeError(
            "PostgreSQL migrations require verification or update "
            f"({', '.join(pending)}) and CAREERLENS_DB_OWNER_URL is not configured."
        )

    owner_url = settings.db_owner_url.get_secret_value()
    conninfo = ensure_migration_owner_conninfo(
        owner_url,
        sslmode=settings.db_sslmode,
    )
    psycopg = importlib.import_module("psycopg")
    raw_owner = psycopg.connect(conninfo, autocommit=False)
    try:
        apply_pg_migrations_with_owner_conn(
            raw_owner,
            scripts=scripts,
            ordered_names=ordered,
            seed_fn=seed_fn,
            extra_secrets=(owner_url,),
        )
    finally:
        raw_owner.close()
