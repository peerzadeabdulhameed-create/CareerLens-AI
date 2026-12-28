"""Opt-in, secret-free server-side performance telemetry for CareerLens AI.

Strictly disabled by default. Enable in staging or Streamlit Cloud by setting:
    CAREERLENS_PERF_LOG=1

Security contract:
- Never logs secrets, passwords, OTPs, tokens, emails, user IDs, usernames,
  resume contents, SQL statements, SQL parameters, or raw exception messages.
- Uses a random 8-hex-char correlation ID with zero user information.
- Distinguishes unmeasured metrics (`None` -> `unmeasured`) from `0.0`.
"""

from __future__ import annotations

import contextvars
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

_TRUTHY_FLAGS: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_SAFE_PAGE_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_LOGGER_NAME = "careerlens.perf"
_LOGGER_LOCK = threading.Lock()

_PERF_TRACE: contextvars.ContextVar[PerfTrace | None] = contextvars.ContextVar(
    "careerlens_perf_trace",
    default=None,
)


def _read_perf_flag_from_st_secrets() -> str:
    """Safely check top-level CAREERLENS_PERF_LOG in st.secrets once per rerun."""
    try:
        import streamlit as st

        raw = st.secrets.get("CAREERLENS_PERF_LOG", "")
        return "" if raw is None else str(raw)
    except Exception:
        return ""


def is_perf_log_enabled() -> bool:
    """Return True only when CAREERLENS_PERF_LOG is explicitly enabled."""
    env_val = os.environ.get("CAREERLENS_PERF_LOG")
    if env_val is not None:
        return env_val.strip().lower() in _TRUTHY_FLAGS
    return _read_perf_flag_from_st_secrets().strip().lower() in _TRUTHY_FLAGS


def sanitize_page_name(raw_page: str | None) -> str:
    """Normalize a route/url_path to a safe static token (drops query/fragment, fallback 'unknown')."""
    if not raw_page:
        return "unknown"
    no_query = str(raw_page).split("?", 1)[0].split("#", 1)[0]
    cleaned = _SAFE_PAGE_RE.sub("-", no_query.strip().strip("/")).strip("-")
    if not cleaned:
        return "unknown"
    return cleaned[:48].lower()


@dataclass(slots=True)
class PerfTrace:
    """Per-rerun aggregate timing container (contains zero user or SQL data)."""

    corr_id: str
    page: str = "unknown"
    db_backend: str = "unknown"
    status: str = "ok"
    error_type: str | None = None
    fp_ms: float | None = None
    css_ms: float | None = None
    auth_ms: float | None = None
    bundle_ms: float | None = None
    render_ms: float | None = None
    notifs_ms: float | None = None
    total_ms: float | None = None
    db_conns: int = 0
    db_queries: int | None = None
    db_open_ms: float | None = None
    db_sql_ms: float | None = None
    db_reset_ms: float | None = None
    _started_at: float = 0.0


def current_perf_trace() -> PerfTrace | None:
    """Return the active rerun's PerfTrace if telemetry is enabled, else None."""
    return _PERF_TRACE.get()


def _accumulate_ms(current: float | None, delta_ms: float) -> float:
    safe_delta = max(0.0, float(delta_ms))
    return safe_delta if current is None else current + safe_delta


def set_perf_page(page_name: str | None) -> None:
    """Record sanitized route/page name on the active trace."""
    trace = _PERF_TRACE.get()
    if trace is not None:
        trace.page = sanitize_page_name(page_name)


def record_perf_ms(field_name: str, elapsed_ms: float) -> None:
    """Accumulate elapsed milliseconds on a named timing field (no-op when disabled)."""
    trace = _PERF_TRACE.get()
    if trace is None:
        return
    if field_name == "fp_ms":
        trace.fp_ms = _accumulate_ms(trace.fp_ms, elapsed_ms)
    elif field_name == "css_ms":
        trace.css_ms = _accumulate_ms(trace.css_ms, elapsed_ms)
    elif field_name == "auth_ms":
        trace.auth_ms = _accumulate_ms(trace.auth_ms, elapsed_ms)
    elif field_name == "bundle_ms":
        trace.bundle_ms = _accumulate_ms(trace.bundle_ms, elapsed_ms)
    elif field_name == "render_ms":
        trace.render_ms = _accumulate_ms(trace.render_ms, elapsed_ms)
    elif field_name == "notifs_ms":
        trace.notifs_ms = _accumulate_ms(trace.notifs_ms, elapsed_ms)


def record_db_open(backend: str, elapsed_ms: float) -> None:
    """Record one database checkout/open-setup duration."""
    trace = _PERF_TRACE.get()
    if trace is None:
        return
    if backend in {"postgres", "sqlite"}:
        trace.db_backend = backend
    trace.db_conns += 1
    trace.db_open_ms = _accumulate_ms(trace.db_open_ms, elapsed_ms)


def record_db_sql(elapsed_ms: float) -> None:
    """Accumulate one SQL execute/executemany duration (never logs SQL text or params)."""
    trace = _PERF_TRACE.get()
    if trace is None:
        return
    trace.db_queries = 1 if trace.db_queries is None else trace.db_queries + 1
    trace.db_sql_ms = _accumulate_ms(trace.db_sql_ms, elapsed_ms)


def record_db_reset(elapsed_ms: float) -> None:
    """Accumulate one transaction exit / pool return reset duration."""
    trace = _PERF_TRACE.get()
    if trace is None:
        return
    trace.db_reset_ms = _accumulate_ms(trace.db_reset_ms, elapsed_ms)


def record_perf_error(exc: BaseException) -> None:
    """Record error status and exception class name only (never the exception message)."""
    trace = _PERF_TRACE.get()
    if trace is None:
        return
    trace.status = "error"
    trace.error_type = type(exc).__name__


def _fmt_ms(value: float | None) -> str:
    return "unmeasured" if value is None else f"{value:.1f}"


def _fmt_int(value: int | None) -> str:
    return "unmeasured" if value is None else str(int(value))


def format_perf_event(trace: PerfTrace) -> str:
    """Format one compact, secret-free telemetry summary line."""
    err_part = f" error_type={trace.error_type}" if trace.error_type else ""
    return (
        f"nav_perf corr={trace.corr_id} page={trace.page} backend={trace.db_backend} "
        f"status={trace.status}{err_part} total_ms={_fmt_ms(trace.total_ms)} "
        f"fp_ms={_fmt_ms(trace.fp_ms)} css_ms={_fmt_ms(trace.css_ms)} "
        f"auth_ms={_fmt_ms(trace.auth_ms)} bundle_ms={_fmt_ms(trace.bundle_ms)} "
        f"render_ms={_fmt_ms(trace.render_ms)} notifs_ms={_fmt_ms(trace.notifs_ms)} "
        f"db_conns={trace.db_conns} db_queries={_fmt_int(trace.db_queries)} "
        f"db_open_ms={_fmt_ms(trace.db_open_ms)} db_sql_ms={_fmt_ms(trace.db_sql_ms)} "
        f"db_reset_ms={_fmt_ms(trace.db_reset_ms)}"
    )


def get_perf_logger() -> logging.Logger:
    """Return the dedicated stdout/stderr perf logger visible in Streamlit Cloud logs."""
    logger = logging.getLogger(_LOGGER_NAME)
    with _LOGGER_LOCK:
        if not logger.handlers:
            handler = logging.StreamHandler(sys.stdout)
            handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
            logger.addHandler(handler)
            logger.setLevel(logging.INFO)
            logger.propagate = False
    return logger


def emit_perf_summary(trace: PerfTrace) -> None:
    """Emit the single aggregated telemetry line for this rerun."""
    try:
        get_perf_logger().info("%s", format_perf_event(trace))
    except Exception:
        # Telemetry must never disrupt application execution.
        return


@contextmanager
def begin_perf_request_scope() -> Iterator[PerfTrace | None]:
    """Scope one PerfTrace to a single Streamlit script run when CAREERLENS_PERF_LOG=1."""
    if not is_perf_log_enabled():
        yield None
        return
    trace = PerfTrace(corr_id=secrets.token_hex(4), _started_at=time.perf_counter())
    token = _PERF_TRACE.set(trace)
    try:
        yield trace
    except BaseException as exc:
        record_perf_error(exc)
        raise
    finally:
        trace.total_ms = (time.perf_counter() - trace._started_at) * 1000.0
        _PERF_TRACE.reset(token)
        emit_perf_summary(trace)
