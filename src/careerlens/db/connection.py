"""Dual-backend (SQLite 3 + pooled PostgreSQL) connection and transaction management."""

from __future__ import annotations

import importlib
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from careerlens.db.pg_adapter import (
    DbContext,
    PostgresConnectionAdapter,
    apply_pg_transaction_context,
    current_rls_context,
    get_pg_exception_types,
    get_postgres_pool_for_settings,
    rls_context,
)
from careerlens.telemetry import (
    current_perf_trace,
    record_db_open,
    record_db_reset,
)

if TYPE_CHECKING:
    from careerlens.config import AppSettings  # noqa: F401

type DbTarget = Path | AppSettings
type DbConnection = sqlite3.Connection | PostgresConnectionAdapter

__all__ = [
    "DbConnection",
    "DbContext",
    "DbTarget",
    "PostgresConnectionAdapter",
    "clear_table_columns_cache",
    "database_exists",
    "get_connection",
    "get_table_columns",
    "is_db_connection",
    "is_db_unavailable_error",
    "is_integrity_error",
    "is_operational_error",
    "is_postgres_connection",
    "is_postgres_target",
    "rls_context",
    "sql_iso_date_expr",
    "transaction",
]


def is_postgres_target(target: Any) -> bool:
    """Return True when target configures PostgreSQL rather than a SQLite path."""
    return not isinstance(target, Path) and bool(getattr(target, "has_postgres_config", False))


def is_postgres_connection(conn: Any) -> bool:
    """Return True when conn is a PostgreSQL connection adapter."""
    return isinstance(conn, PostgresConnectionAdapter) or bool(getattr(conn, "is_postgres", False))


def is_db_connection(obj: Any) -> bool:
    """Return True for either a SQLite connection or a PostgreSQL connection adapter."""
    return isinstance(obj, sqlite3.Connection) or is_postgres_connection(obj)


def is_integrity_error(exc: BaseException) -> bool:
    """Return True when exc represents a SQLite or PostgreSQL integrity constraint violation."""
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    _, pg_integrity, _ = get_pg_exception_types()
    return isinstance(exc, pg_integrity)


def is_operational_error(exc: BaseException) -> bool:
    """Return True when exc represents a SQLite or PostgreSQL operational error."""
    if isinstance(exc, sqlite3.OperationalError):
        return True
    _, _, pg_op = get_pg_exception_types()
    return isinstance(exc, pg_op)


def is_db_unavailable_error(exc: BaseException) -> bool:
    """Return True when exc indicates the database backend is unreachable or uninitialized."""
    if is_integrity_error(exc):
        return False
    if is_operational_error(exc) or isinstance(exc, (sqlite3.DatabaseError, OSError, TimeoutError)):
        return True
    try:
        psycopg = importlib.import_module("psycopg")
        if isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError)):
            return True
    except ImportError:
        pass
    if isinstance(exc, RuntimeError):
        msg = str(exc).lower()
        return "postgresql" in msg or "psycopg" in msg or "supabase" in msg or "migration" in msg
    return False


def database_exists(target: DbTarget) -> bool:
    """Return True if a SQLite DB file exists on disk, or True for configured Postgres targets."""
    if is_postgres_target(target):
        return True
    db_path = target if isinstance(target, Path) else target.db_path
    return db_path.resolve().is_file()


def sql_iso_date_expr(conn: DbConnection, column_expr: str) -> str:
    """Return a portable YYYY-MM-DD date slice expression for SQLite TEXT or PG TIMESTAMPTZ."""
    if is_postgres_connection(conn):
        return f"TO_CHAR(({column_expr}) AT TIME ZONE 'UTC', 'YYYY-MM-DD')"
    return f"SUBSTR({column_expr}, 1, 10)"


_TABLE_COLUMNS_LOCK = threading.Lock()
_TABLE_COLUMNS_CACHE: dict[tuple[bool, str, str], frozenset[str]] = {}


def clear_table_columns_cache() -> None:
    """Clear cached public table column metadata after schema initialization or migrations."""
    with _TABLE_COLUMNS_LOCK:
        _TABLE_COLUMNS_CACHE.clear()


def _table_columns_db_key(conn: DbConnection) -> tuple[bool, str]:
    """Return a secret-free cache key identifying backend and database target."""
    if is_postgres_connection(conn):
        pool = getattr(conn, "_pool", None)
        pool_key = f"pool:{id(pool)}" if pool is not None else f"direct:{id(conn)}"
        return True, pool_key
    db_rows = conn.execute("PRAGMA database_list;").fetchall()
    main_file = ""
    for row in db_rows:
        if str(row[1]) == "main":
            main_file = str(row[2] or "")
            break
    return False, f"sqlite:{main_file or id(conn)}"


def get_table_columns(conn: DbConnection, table_name: str) -> set[str]:
    """Return cached column names for a public table across SQLite and PostgreSQL."""
    is_pg, db_key = _table_columns_db_key(conn)
    # Never cache unnamed/in-memory SQLite connections keyed only by object id.
    cacheable = is_pg or db_key != f"sqlite:{id(conn)}"
    cache_key = (is_pg, db_key, table_name)
    if cacheable:
        with _TABLE_COLUMNS_LOCK:
            cached = _TABLE_COLUMNS_CACHE.get(cache_key)
            if cached is not None:
                return set(cached)

    if is_pg:
        rows = conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = ?;
            """,
            (table_name,),
        ).fetchall()
        cols = frozenset(str(r["column_name"]) for r in rows)
    else:
        rows = conn.execute(f"PRAGMA table_info({table_name});").fetchall()
        cols = frozenset(str(r["name"]) for r in rows)

    if cacheable and cols:
        with _TABLE_COLUMNS_LOCK:
            _TABLE_COLUMNS_CACHE[cache_key] = cols
    return set(cols)


def _resolve_sqlite_path(target: DbTarget) -> Path:
    if isinstance(target, Path):
        return target.resolve()
    return target.db_path.resolve()


def get_connection(
    target: DbTarget,
    *,
    read_only: bool = False,
    context: DbContext | None = None,
) -> DbConnection:
    """Open a configured SQLite or pooled PostgreSQL connection.

    Note: Prefer `transaction(...)` for all PostgreSQL work so transaction-local RLS GUCs
    (`set_config(..., is_local=true)`) and pool return cleanup happen deterministically.
    """
    if is_postgres_target(target):
        t_open = time.perf_counter() if current_perf_trace() is not None else None
        pool = get_postgres_pool_for_settings(target)  # type: ignore[arg-type]
        raw_conn = pool.getconn()
        adapter = PostgresConnectionAdapter(raw_conn, pool=pool, owns_pool_lease=True)
        adapter._perf_in_open = t_open is not None
        try:
            eff_ctx = context if context is not None else current_rls_context()
            if read_only:
                adapter.execute("SET TRANSACTION READ ONLY;")
            if eff_ctx is not None:
                apply_pg_transaction_context(adapter, eff_ctx)
        except Exception:
            adapter.rollback()
            adapter.close()
            raise
        finally:
            adapter._perf_in_open = False
            if t_open is not None:
                record_db_open("postgres", (time.perf_counter() - t_open) * 1000.0)
        return adapter

    t_open = time.perf_counter() if current_perf_trace() is not None else None
    resolved = _resolve_sqlite_path(target)
    if read_only:
        if not resolved.is_file():
            raise FileNotFoundError(
                f"Database file does not exist for read-only access: {resolved}"
            )
        conn = sqlite3.connect(
            f"{resolved.as_uri()}?mode=ro",
            uri=True,
            timeout=10.0,
            check_same_thread=False,
        )
    else:
        resolved.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            resolved,
            timeout=10.0,
            check_same_thread=False,
        )

    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    if not read_only:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
    if t_open is not None:
        record_db_open("sqlite", (time.perf_counter() - t_open) * 1000.0)
    return conn


@contextmanager
def transaction(
    target: DbTarget,
    *,
    read_only: bool = False,
    immediate: bool = False,
    context: DbContext | None = None,
) -> Iterator[DbConnection]:
    """Yield a connection wrapped in an atomic commit/rollback boundary."""
    conn = get_connection(target, read_only=read_only, context=context)
    is_pg = is_postgres_connection(conn)
    if is_pg:
        conn._perf_timed_by_tx = True  # type: ignore[attr-defined]
    t_exit: float | None = None
    try:
        if not read_only and immediate and not is_pg:
            conn.execute("BEGIN IMMEDIATE;")
        yield conn
        t_exit = time.perf_counter() if current_perf_trace() is not None else None
        if not read_only:
            conn.commit()
        elif is_pg:
            conn.rollback()
    except Exception:
        if t_exit is None and current_perf_trace() is not None:
            t_exit = time.perf_counter()
        if not read_only or is_pg:
            conn.rollback()
        raise
    finally:
        if t_exit is None and current_perf_trace() is not None:
            t_exit = time.perf_counter()
        conn.close()
        if t_exit is not None:
            record_db_reset((time.perf_counter() - t_exit) * 1000.0)
