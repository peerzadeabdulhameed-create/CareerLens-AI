"""PostgreSQL (psycopg3 + psycopg_pool) adapter with Supavisor TLS & transaction-local RLS."""

from __future__ import annotations

import contextvars
import importlib
import logging
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from careerlens.telemetry import current_perf_trace, record_db_reset, record_db_sql

if TYPE_CHECKING:
    from careerlens.config import AppSettings


@dataclass(frozen=True, slots=True)
class DbContext:
    """Server-verified PostgreSQL transaction-local RLS security context."""

    user_id: int | None = None
    role: str | None = None
    system_scope: bool = False


_ACTIVE_RLS_CONTEXT: contextvars.ContextVar[DbContext | None] = contextvars.ContextVar(
    "careerlens_active_rls_context",
    default=None,
)


def current_rls_context() -> DbContext | None:
    """Return active task/thread RLS context if set."""
    return _ACTIVE_RLS_CONTEXT.get()


@contextmanager
def rls_context(
    user_id: int | None = None,
    role: str | None = None,
    *,
    system_scope: bool = False,
) -> Iterator[DbContext]:
    """Bind a scoped DbContext onto the current execution context cleanly."""
    ctx = DbContext(user_id=user_id, role=role, system_scope=system_scope)
    token = _ACTIVE_RLS_CONTEXT.set(ctx)
    try:
        yield ctx
    finally:
        _ACTIVE_RLS_CONTEXT.reset(token)


class CompatRow(Mapping[str, Any]):
    """Immutable row supporting both sqlite3.Row-style integer indexing and column dict access."""

    __slots__ = ("_columns", "_values", "_index")

    def __init__(self, columns: tuple[str, ...], values: tuple[Any, ...]) -> None:
        self._columns = columns
        self._values = values
        self._index = {col: idx for idx, col in enumerate(columns)}

    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return self._values[self._index[key]]

    def __iter__(self) -> Iterator[str]:
        return iter(self._columns)

    def __len__(self) -> int:
        return len(self._columns)

    def keys(self) -> tuple[str, ...]:  # type: ignore[override]
        return self._columns

    def __repr__(self) -> str:
        pairs = ", ".join(f"{k}={v!r}" for k, v in zip(self._columns, self._values, strict=False))
        return f"CompatRow({pairs})"


def translate_qmark_to_percent_s(sql: str, *, escape_percent: bool = True) -> str:
    """Convert SQLite '?' placeholders to psycopg '%s' while optionally escaping literal '%'.

    Ignores '?' inside single-quoted strings, double-quoted identifiers, and SQL comments
    so SQL string literals are never corrupted.
    """
    out: list[str] = []
    n = len(sql)
    i = 0

    def _pct(chunk: str) -> str:
        return chunk.replace("%", "%%") if escape_percent else chunk

    while i < n:
        ch = sql[i]

        # Line comment -- ...
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            end = sql.find("\n", i)
            if end == -1:
                out.append(_pct(sql[i:]))
                break
            out.append(_pct(sql[i : end + 1]))
            i = end + 1
            continue

        # Block comment /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                out.append(_pct(sql[i:]))
                break
            out.append(_pct(sql[i : end + 2]))
            i = end + 2
            continue

        # Single-quoted string literal '...' (handles escaped '')
        if ch == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(_pct(sql[i:j]))
            i = j
            continue

        # Double-quoted identifier "..."
        if ch == '"':
            j = i + 1
            while j < n:
                if sql[j] == '"':
                    if j + 1 < n and sql[j + 1] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(_pct(sql[i:j]))
            i = j
            continue

        if ch == "?":
            out.append("%s")
            i += 1
            continue

        if ch == "%" and escape_percent:
            out.append("%%")
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _normalize_pg_params(params: Sequence[Any] | Mapping[str, Any] | None) -> Any:
    if params is None:
        return ()
    if isinstance(params, Mapping):
        return params
    return tuple(params)


class PostgresCursorAdapter:
    """Minimal cursor wrapper matching sqlite3.Cursor ergonomics (.fetchone/.fetchall/.rowcount)."""

    def __init__(self, raw_cursor: Any, *, fetched_lastrowid: int | None = None) -> None:
        self._raw = raw_cursor
        self._lastrowid = fetched_lastrowid
        self._columns: tuple[str, ...] = tuple(
            getattr(col, "name", str(col)) for col in (raw_cursor.description or ())
        )

    @property
    def rowcount(self) -> int:
        return int(getattr(self._raw, "rowcount", -1) or 0)

    @property
    def lastrowid(self) -> int | None:
        return self._lastrowid

    def _wrap(self, raw_row: Any) -> CompatRow | None:
        if raw_row is None:
            return None
        if isinstance(raw_row, CompatRow):
            return raw_row
        if isinstance(raw_row, Mapping):
            cols = tuple(raw_row.keys())
            return CompatRow(cols, tuple(raw_row[k] for k in cols))
        cols = self._columns or tuple(f"col_{idx}" for idx in range(len(raw_row)))
        return CompatRow(cols, tuple(raw_row))

    def fetchone(self) -> CompatRow | None:
        return self._wrap(self._raw.fetchone())

    def fetchall(self) -> list[CompatRow]:
        rows = self._raw.fetchall()
        return [wrapped for r in rows if (wrapped := self._wrap(r)) is not None]

    def close(self) -> None:
        self._raw.close()


class PostgresConnectionAdapter:
    """Connection adapter wrapping a psycopg3 connection cleanly."""

    is_postgres: bool = True

    def __init__(
        self,
        raw_conn: Any,
        *,
        pool: Any | None = None,
        owns_pool_lease: bool = False,
    ) -> None:
        self._raw = raw_conn
        self._pool = pool
        self._owns_pool_lease = owns_pool_lease
        self._closed = False
        self._perf_in_open = False
        self._perf_timed_by_tx = False

    def execute(
        self,
        sql: str,
        params: Sequence[Any] | Mapping[str, Any] = (),
    ) -> PostgresCursorAdapter:
        norm_params = _normalize_pg_params(params)
        pg_sql = translate_qmark_to_percent_s(sql, escape_percent=bool(norm_params))
        cur = self._raw.cursor()
        t_sql = (
            time.perf_counter()
            if (not self._perf_in_open and current_perf_trace() is not None)
            else None
        )
        try:
            if norm_params:
                cur.execute(pg_sql, norm_params)
            else:
                cur.execute(pg_sql)
        finally:
            if t_sql is not None:
                record_db_sql((time.perf_counter() - t_sql) * 1000.0)
        return PostgresCursorAdapter(cur)

    def executemany(
        self,
        sql: str,
        seq_of_params: Sequence[Sequence[Any]],
    ) -> PostgresCursorAdapter:
        pg_sql = translate_qmark_to_percent_s(sql, escape_percent=True)
        cur = self._raw.cursor()
        t_sql = (
            time.perf_counter()
            if (not self._perf_in_open and current_perf_trace() is not None)
            else None
        )
        try:
            cur.executemany(pg_sql, [tuple(p) for p in seq_of_params])
        finally:
            if t_sql is not None:
                record_db_sql((time.perf_counter() - t_sql) * 1000.0)
        return PostgresCursorAdapter(cur)

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        t_close = (
            time.perf_counter()
            if (not self._perf_timed_by_tx and current_perf_trace() is not None)
            else None
        )
        try:
            if self._pool is not None and self._owns_pool_lease:
                self._pool.putconn(self._raw)
            else:
                self._raw.close()
        finally:
            if t_close is not None:
                record_db_reset((time.perf_counter() - t_close) * 1000.0)


def _load_psycopg() -> tuple[Any, Any]:
    """Import psycopg and psycopg_pool lazily so SQLite installs never require them."""
    try:
        psycopg = importlib.import_module("psycopg")
        psycopg_pool = importlib.import_module("psycopg_pool")
    except ImportError as exc:
        raise RuntimeError(
            "PostgreSQL backend selected, but 'psycopg[binary]' and 'psycopg_pool' are not "
            "installed. Install runtime requirements before connecting to PostgreSQL."
        ) from exc
    return psycopg, psycopg_pool


def build_pg_conninfo(dsn: str, *, sslmode: str = "require") -> tuple[str, bool]:
    """Ensure sslmode is applied cleanly and detect Supavisor transaction mode (port 6543)."""
    parsed = urlsplit(dsn.strip())
    query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query_items.setdefault("sslmode", sslmode)
    normalized = urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(query_items), parsed.fragment)
    )
    is_tx_pooler = parsed.port == 6543
    return normalized, is_tx_pooler


_POOL_LOCK = threading.Lock()
_POOL_REGISTRY: dict[tuple[str, int, int, float], Any] = {}


def get_postgres_pool(
    dsn: str,
    *,
    sslmode: str = "require",
    min_size: int = 1,
    max_size: int = 5,
    timeout_seconds: float = 10.0,
) -> Any:
    """Return a cached bounded ConnectionPool for Supavisor IPv4 connections."""
    conninfo, is_tx_pooler = build_pg_conninfo(dsn, sslmode=sslmode)
    cache_key = (conninfo, min_size, max_size, timeout_seconds)
    with _POOL_LOCK:
        existing = _POOL_REGISTRY.get(cache_key)
        if existing is not None:
            return existing

        _, psycopg_pool = _load_psycopg()
        kwargs: dict[str, Any] = {"autocommit": False}
        if is_tx_pooler:
            # Supavisor transaction pooling (port 6543) requires prepared statements disabled.
            kwargs["prepare_threshold"] = None

        def _reset_session(conn: Any) -> None:
            log = logging.getLogger(__name__)
            try:
                conn.rollback()
            except Exception as exc:
                log.debug("Postgres pool reset rollback skipped (%s)", type(exc).__name__)
            try:
                conn.execute("RESET ALL;")
                conn.commit()
            except Exception as exc:
                log.debug("Postgres pool RESET ALL failed (%s)", type(exc).__name__)

        pool = psycopg_pool.ConnectionPool(
            conninfo=conninfo,
            min_size=min_size,
            max_size=max_size,
            timeout=timeout_seconds,
            kwargs=kwargs,
            reset=_reset_session,
            open=True,
        )
        _POOL_REGISTRY[cache_key] = pool
        return pool


def get_postgres_pool_for_settings(settings: AppSettings) -> Any:
    """Build or retrieve the pooled Supavisor ConnectionPool from AppSettings."""
    if settings.db_url is None:
        raise ValueError("CAREERLENS_DB_URL is required for PostgreSQL connections.")
    return get_postgres_pool(
        settings.db_url.get_secret_value(),
        sslmode=settings.db_sslmode,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        timeout_seconds=settings.db_pool_timeout_seconds,
    )


def close_all_postgres_pools() -> None:
    """Cleanly close all cached PostgreSQL pools (used in tests and shutdown)."""
    with _POOL_LOCK:
        pools = list(_POOL_REGISTRY.values())
        _POOL_REGISTRY.clear()
    for pool in pools:
        try:
            pool.close()
        except Exception as exc:
            logging.getLogger(__name__).debug(
                "Closing Postgres connection pool failed (%s)", type(exc).__name__
            )


def apply_pg_transaction_context(adapter: PostgresConnectionAdapter, ctx: DbContext | None) -> None:
    """Bind transaction-local RLS settings (`set_config(..., is_local=true)`) on a PG tx."""
    uid_val = "" if (ctx is None or ctx.user_id is None) else str(int(ctx.user_id))
    role_val = "" if (ctx is None or not ctx.role) else str(ctx.role)
    sys_val = "true" if (ctx is not None and ctx.system_scope) else "false"
    adapter.execute(
        "SELECT set_config('app.current_user_id', ?, true), "
        "set_config('app.current_user_role', ?, true), "
        "set_config('app.system_scope', ?, true);",
        (uid_val, role_val, sys_val),
    )


def get_pg_exception_types() -> tuple[type[BaseException], type[BaseException], type[BaseException]]:
    """Return (Error, IntegrityError, OperationalError) dynamically if psycopg is available."""
    try:
        psycopg = importlib.import_module("psycopg")
        return (
            psycopg.Error,
            psycopg.errors.IntegrityError,
            psycopg.errors.OperationalError,
        )
    except ImportError:
        return (RuntimeError, RuntimeError, RuntimeError)
