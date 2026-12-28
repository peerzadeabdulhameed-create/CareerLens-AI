"""Streamlit runtime bootstrap, DB/taxonomy cached readers, and session auth helpers."""

from __future__ import annotations

import contextvars
import json
import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from careerlens.config import (
    AppSettings,
    compute_runtime_secrets_fingerprint,
    load_settings,
)
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db.admin_ops import (
    clear_session_timeout_cache,
    get_session_timeout_minutes,
)
from careerlens.db.connection import (
    DbContext,
    DbTarget,
    database_exists,
    is_db_unavailable_error,
    rls_context,
    transaction,
)
from careerlens.db.repositories import (
    get_active_dataset_metadata,
    get_active_taxonomy_counts,
    get_occupation_detail,
    get_taxonomy_quality_summary,
    list_active_occupations,
    list_active_skills,
    list_it_categories,
)
from careerlens.db.schema import init_database
from careerlens.nlp.matcher import CareerMatcher
from careerlens.nlp.roadmap import load_skill_metadata_map
from careerlens.nlp.skill_extractor import SkillMatchRule, load_active_skill_vocabulary
from careerlens.security.audit import record_audit_event
from careerlens.security.auth import (
    AuthenticatedUser,
    AuthorizationError,
    get_user_by_id,
    record_auth_event,
    require_role,
)
from careerlens.security.logging_utils import redact_sensitive_text, setup_logging
from careerlens.telemetry import current_perf_trace, record_perf_ms
from careerlens.ui.components import (
    build_careerlens_logo_svg,
    build_wifi_loader_overlay_html,
    esc,
)

SESSION_USER_ID_KEY = "careerlens_user_id"
SESSION_PORTAL_KEY = "careerlens_session_portal"
SESSION_LAST_ACTIVITY_KEY = "careerlens_last_activity_ts"
SESSION_PORTAL_MODE_KEY = "careerlens_portal_mode"
SESSION_FLASH_KEY = "careerlens_flash_msg"
SESSION_SELECTED_RESUME_ID = "careerlens_selected_resume_id"
SESSION_LAST_JOB_OUTCOME = "careerlens_last_job_outcome"
SESSION_ONBOARDING_DONE_USER_ID = "_cl_onboarding_done_user_id"


def get_db_target(settings: AppSettings) -> DbTarget:
    """Return the active database target (AppSettings for Postgres, Path for SQLite)."""
    return settings if settings.has_postgres_config else settings.db_path


def db_target_cache_key(settings: AppSettings) -> str:
    """Return a secret-free cache key string identifying the active database target."""
    if settings.has_postgres_config:
        return f"postgres:{settings.redacted_database_target()}"
    return str(settings.db_path)


def resolve_cached_db_target(db_path_str: str) -> DbTarget:
    """Rehydrate a DbTarget inside cached Streamlit helpers without putting secrets in keys."""
    if str(db_path_str).startswith("postgres:"):
        return load_settings()
    return Path(db_path_str)


_resolve_cached_db_target = resolve_cached_db_target


def _bootstrap_public_dataset_if_empty(settings: AppSettings) -> None:
    """Seed public ESCO ICT + India IT taxonomy automatically on first clean Cloud startup."""
    if settings.env == "testing":
        return
    db_target = get_db_target(settings)
    if get_active_dataset_metadata(db_target) is not None:
        return
    raw_path = settings.raw_data_dir / "esco_v1_2_1_ict_raw.json"
    if not raw_path.is_file():
        return

    from careerlens.data_pipeline.esco_loader import load_and_validate_esco_snapshot
    from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle

    processed_path = settings.processed_data_dir / "india_it_taxonomy_v1.json"
    bundle = load_and_validate_esco_snapshot(
        raw_path,
        processed_out_path=None if processed_path.is_file() else processed_path,
        strict_mode=False,
    )
    staged = stage_dataset_bundle(db_target, bundle, actor_username="system_bootstrap")
    activate_dataset_version(
        db_target,
        staged.dataset_version_id,
        actor_username="system_bootstrap",
    )


DB_ERROR_SESSION_KEY = "_cl_db_error"


def format_db_unavailable_message(settings: AppSettings, exc: BaseException) -> str:
    """Return a clean, secret-free user message describing a backend database outage."""
    safe_detail = redact_sensitive_text(str(exc), extra_secrets=settings.secret_values())
    lowered = safe_detail.lower()
    if "missing required tables" in lowered or "migrations require" in lowered or "untracked" in lowered:
        return (
            "Database schema is not initialized yet. Please apply PostgreSQL migrations "
            "and reload the page."
        )
    if settings.has_postgres_config:
        return (
            "Database connection is temporarily unavailable (PostgreSQL). "
            "Please verify database configuration and retry in a moment."
        )
    return (
        "Database is temporarily unavailable. Please check local storage permissions "
        "and retry in a moment."
    )


@st.cache_resource(show_spinner=False)
def _init_settings_for_target(
    db_override: str,
    env_override: str,
    uploads_override: str,
    backups_override: str,
    secrets_fingerprint: str = "",
) -> AppSettings:
    """Load validated settings, ensure runtime directories exist, and attach redacted logging."""
    del db_override, env_override, uploads_override, backups_override, secrets_fingerprint
    settings = load_settings()
    settings.ensure_runtime_directories()
    setup_logging(settings)
    return settings


@st.cache_resource(show_spinner=False)
def _init_db_for_target(
    db_cache_key: str,
    env_override: str,
    secrets_fingerprint: str = "",
) -> bool:
    """Initialize database schema and taxonomy once per target; exceptions are not cached."""
    del db_cache_key, env_override, secrets_fingerprint
    settings = load_settings()
    db_target = get_db_target(settings)
    init_database(db_target)
    if settings.env != "testing":
        loaded = ensure_active_dataset_loaded(
            db_target,
            processed_dir=settings.processed_data_dir,
            backups_dir=settings.backups_dir,
        )
        if loaded is None:
            _bootstrap_public_dataset_if_empty(settings)
    return True


def ensure_runtime_database_ready(
    settings: AppSettings,
    *,
    clear_existing_error: bool = True,
    secrets_fingerprint: str | None = None,
) -> str | None:
    """Ensure the active database schema/dataset is ready; return a safe error message if down."""
    env_override = os.environ.get("CAREERLENS_ENV", "")
    secrets_fp = (
        secrets_fingerprint
        if secrets_fingerprint is not None
        else compute_runtime_secrets_fingerprint()
    )
    try:
        _init_db_for_target(db_target_cache_key(settings), env_override, secrets_fp)
    except Exception as exc:
        if not is_db_unavailable_error(exc):
            raise
        safe_err = redact_sensitive_text(str(exc), extra_secrets=settings.secret_values())
        logging.getLogger(__name__).warning(
            "Database initialization unavailable (%s): %s",
            type(exc).__name__,
            safe_err[:300],
        )
        msg = format_db_unavailable_message(settings, exc)
        st.session_state[DB_ERROR_SESSION_KEY] = msg
        return msg
    if clear_existing_error:
        st.session_state.pop(DB_ERROR_SESSION_KEY, None)
    return None


@st.cache_resource(show_spinner=False)
def _init_runtime_for_target(
    db_override: str,
    env_override: str,
    uploads_override: str,
    backups_override: str,
    secrets_fingerprint: str = "",
) -> AppSettings:
    """Load settings, ensure directories/schema/dataset exist, and attach redacted file logging."""
    settings = _init_settings_for_target(
        db_override,
        env_override,
        uploads_override,
        backups_override,
        secrets_fingerprint,
    )
    _init_db_for_target(db_target_cache_key(settings), env_override, secrets_fingerprint)
    return settings


def get_runtime_settings(*, clear_db_error: bool = True) -> AppSettings:
    """Return validated runtime settings; degrades gracefully to login UI if DB is unreachable."""
    db_override = os.environ.get("CAREERLENS_DB_PATH", "")
    env_override = os.environ.get("CAREERLENS_ENV", "")
    uploads_override = os.environ.get("CAREERLENS_UPLOADS_DIR", "")
    backups_override = os.environ.get("CAREERLENS_BACKUPS_DIR", "")
    if current_perf_trace() is not None:
        t_fp = time.perf_counter()
        secrets_fp = compute_runtime_secrets_fingerprint()
        record_perf_ms("fp_ms", (time.perf_counter() - t_fp) * 1000.0)
    else:
        secrets_fp = compute_runtime_secrets_fingerprint()
    settings = _init_settings_for_target(
        db_override,
        env_override,
        uploads_override,
        backups_override,
        secrets_fp,
    )
    ensure_runtime_database_ready(
        settings,
        clear_existing_error=clear_db_error,
        secrets_fingerprint=secrets_fp,
    )
    return settings


def active_dataset_version_tag(dataset: dict[str, Any] | None) -> str:
    """Return a deterministic cache-key token for the active taxonomy dataset version."""
    if not dataset:
        return "none"
    return (
        f"{dataset.get('id', '')}:"
        f"{dataset.get('version_tag', '')}:"
        f"{dataset.get('checksum_sha256') or ''}:"
        f"{dataset.get('activated_at') or ''}"
    )


@st.cache_data(ttl=300, show_spinner=False)
def load_active_dataset_cached(db_path_str: str) -> dict[str, Any] | None:
    """Return cached metadata for the currently active taxonomy dataset."""
    return get_active_dataset_metadata(_resolve_cached_db_target(db_path_str))


@st.cache_data(ttl=300, show_spinner=False)
def load_taxonomy_counts_cached(
    db_path_str: str,
    dataset_version_tag: str = "",
) -> dict[str, int]:
    """Return cached counts for IT categories, active occupations, and skills."""
    del dataset_version_tag
    return get_active_taxonomy_counts(_resolve_cached_db_target(db_path_str))


@st.cache_data(ttl=300, show_spinner=False)
def load_it_categories_cached(
    db_path_str: str,
    dataset_version_tag: str = "",
) -> list[dict[str, Any]]:
    """Return cached list of the 18 strict India IT categories."""
    del dataset_version_tag
    return list_it_categories(_resolve_cached_db_target(db_path_str))


@st.cache_data(ttl=300, show_spinner=False)
def load_occupations_by_category_cached(
    db_path_str: str,
    category_name: str | None = None,
    dataset_version_tag: str = "",
) -> list[dict[str, Any]]:
    """Return cached active IT occupations filtered by category name."""
    del dataset_version_tag
    return list_active_occupations(
        _resolve_cached_db_target(db_path_str),
        category_name=category_name,
    )


@st.cache_data(ttl=300, show_spinner=False)
def load_active_skills_cached(
    db_path_str: str,
    dataset_version_tag: str = "",
    *,
    search_query: str | None = None,
    skill_type: str | None = None,
    limit: int = 1500,
) -> list[dict[str, Any]]:
    """Return cached public reference skills keyed by DB target and active dataset version."""
    del dataset_version_tag
    return list_active_skills(
        _resolve_cached_db_target(db_path_str),
        search_query=search_query,
        skill_type=skill_type,
        limit=limit,
    )


@st.cache_data(ttl=300, show_spinner=False)
def load_occupation_detail_cached(
    db_path_str: str,
    occupation_id: int,
    dataset_version_tag: str = "",
) -> dict[str, Any] | None:
    """Return cached public occupation detail keyed by DB target, role ID, and dataset version."""
    del dataset_version_tag
    return get_occupation_detail(
        _resolve_cached_db_target(db_path_str),
        int(occupation_id),
    )


@st.cache_data(ttl=300, show_spinner=False)
def load_taxonomy_quality_cached(
    db_path_str: str,
    dataset_version_tag: str = "",
) -> dict[str, int]:
    """Return cached taxonomy quality summary keyed by DB target and active dataset version."""
    del dataset_version_tag
    return get_taxonomy_quality_summary(_resolve_cached_db_target(db_path_str))


@st.cache_resource(show_spinner=False)
def get_career_matcher_cached(db_path_str: str, dataset_version_tag: str) -> CareerMatcher:
    """Return cached TF-IDF + skill matcher invalidated cleanly on active dataset changes."""
    del dataset_version_tag
    return CareerMatcher.from_database(_resolve_cached_db_target(db_path_str))


@st.cache_resource(show_spinner=False)
def get_skill_vocabulary_cached(
    db_path_str: str,
    dataset_version_tag: str,
) -> tuple[SkillMatchRule, ...]:
    """Return compiled active ESCO skill rules cached per active taxonomy version."""
    del dataset_version_tag
    return load_active_skill_vocabulary(_resolve_cached_db_target(db_path_str))


@st.cache_data(ttl=300, show_spinner=False)
def load_skill_metadata_cached(
    db_path_str: str,
    dataset_version_tag: str,
) -> dict[str, dict[str, Any]]:
    """Return cached active ESCO skill descriptions and types for roadmap generation."""
    del dataset_version_tag
    return load_skill_metadata_map(_resolve_cached_db_target(db_path_str))


def clear_taxonomy_caches() -> None:
    """Clear all public reference taxonomy caches after dataset activation or admin edits."""
    load_active_dataset_cached.clear()
    load_taxonomy_counts_cached.clear()
    load_it_categories_cached.clear()
    load_occupations_by_category_cached.clear()
    load_active_skills_cached.clear()
    load_occupation_detail_cached.clear()
    load_taxonomy_quality_cached.clear()
    get_career_matcher_cached.clear()
    get_skill_vocabulary_cached.clear()
    load_skill_metadata_cached.clear()
    clear_session_timeout_cache()


_AUTH_REQUEST_SCOPE: contextvars.ContextVar[
    dict[tuple[str, int, str], AuthenticatedUser] | None
] = contextvars.ContextVar("careerlens_auth_request_scope", default=None)

_NOTIFICATION_REQUEST_SCOPE: contextvars.ContextVar[
    dict[tuple[str, int], list[dict[str, Any]]] | None
] = contextvars.ContextVar("careerlens_notification_request_scope", default=None)


def _auth_scope_db_key(db_path: DbTarget) -> str:
    """Return a secret-free key identifying the DB target for same-rerun user reuse."""
    if isinstance(db_path, Path):
        return f"sqlite:{db_path.resolve()}"
    if getattr(db_path, "has_postgres_config", False):
        return f"postgres:{db_path.redacted_database_target()}"
    return f"sqlite:{db_path.db_path.resolve()}"


@contextmanager
def begin_auth_request_scope() -> Iterator[None]:
    """Scope validated AuthenticatedUser & notification reuse strictly to one Streamlit run."""
    auth_token = _AUTH_REQUEST_SCOPE.set({})
    notif_token = _NOTIFICATION_REQUEST_SCOPE.set({})
    try:
        yield
    finally:
        _NOTIFICATION_REQUEST_SCOPE.reset(notif_token)
        _AUTH_REQUEST_SCOPE.reset(auth_token)


def clear_auth_request_scope() -> None:
    """Immediately drop any request-scoped validated user and notifications."""
    scope = _AUTH_REQUEST_SCOPE.get()
    if scope is not None:
        scope.clear()
    notif_scope = _NOTIFICATION_REQUEST_SCOPE.get()
    if notif_scope is not None:
        notif_scope.clear()


def set_request_scoped_notifications(
    db_path: DbTarget,
    user: AuthenticatedUser | None,
    notifications: list[dict[str, Any]],
) -> None:
    """Store user's already-fetched notifications strictly for the current script run."""
    notif_scope = _NOTIFICATION_REQUEST_SCOPE.get()
    if notif_scope is None or user is None:
        return
    scope_key = (_auth_scope_db_key(db_path), int(user.id))
    notif_scope[scope_key] = [dict(n) for n in notifications]


def get_request_scoped_notifications(
    db_path: DbTarget,
    user: AuthenticatedUser | None,
) -> list[dict[str, Any]] | None:
    """Return user's same-rerun notifications if already fetched, else None."""
    notif_scope = _NOTIFICATION_REQUEST_SCOPE.get()
    if notif_scope is None or user is None:
        return None
    scope_key = (_auth_scope_db_key(db_path), int(user.id))
    cached = notif_scope.get(scope_key)
    return [dict(n) for n in cached] if cached is not None else None


def clear_request_scoped_notifications() -> None:
    """Drop same-rerun notifications (e.g., after marking a notification as read)."""
    notif_scope = _NOTIFICATION_REQUEST_SCOPE.get()
    if notif_scope is not None:
        notif_scope.clear()


def _get_session_timeout_minutes(db_path: DbTarget) -> int:
    return get_session_timeout_minutes(db_path)


def sign_in_session(user: AuthenticatedUser, *, portal: str | None = None) -> None:
    """Persist only the authenticated user ID, active portal, and fresh activity timestamp."""
    clear_auth_request_scope()
    st.session_state[SESSION_USER_ID_KEY] = int(user.id)
    st.session_state[SESSION_PORTAL_KEY] = portal or ("admin" if user.role == "admin" else "user")
    st.session_state[SESSION_LAST_ACTIVITY_KEY] = datetime.now(UTC).isoformat(timespec="seconds")
    st.session_state.pop("cl_auth_view_mode", None)
    st.session_state.pop("cl_mfa_challenge_id", None)


def sign_out_session(
    db_path: DbTarget | None = None,
    user: AuthenticatedUser | None = None,
) -> None:
    """Clear current authenticated session state safely and optionally audit logout."""
    clear_auth_request_scope()
    if db_path is not None and user is not None and database_exists(db_path):
        portal_val = str(st.session_state.get(SESSION_PORTAL_KEY) or user.role)
        safe_portal = "admin" if portal_val == "admin" else "user"
        actor_ctx = DbContext(user_id=user.id, role=user.role)
        with rls_context(actor_ctx):
            record_auth_event(
                db_path,
                user_id=user.id,
                identifier=user.username,
                portal=safe_portal,
                event_type="logout",
                status="success",
                context=actor_ctx,
            )
            record_audit_event(
                db_path,
                user_id=user.id,
                actor_username=user.username,
                action="logout",
                resource_type="auth",
                resource_id=str(user.id),
                status="success",
                details={"portal": safe_portal},
                context=actor_ctx,
            )
    for key in (
        SESSION_USER_ID_KEY,
        SESSION_PORTAL_KEY,
        SESSION_LAST_ACTIVITY_KEY,
        SESSION_SELECTED_RESUME_ID,
        SESSION_LAST_JOB_OUTCOME,
        "_cl_nav_pages",
        "cl_auth_view_mode",
        "cl_auth_status",
        "cl_mfa_challenge_id",
        "cl_coach_conv_id",
        "cl_coach_conv_owner",
        "cl_coach_conv_picker",
        "cl_coach_is_fresh_new_chat",
        "cl_coach_last_unavailable",
        "cl_coach_last_error_code",
        "cl_coach_last_error_hint",
        "cl_coach_last_error",
        "cl_coach_failed_prompt",
        "cl_coach_failed_conv_id",
        "cl_coach_copied_id",
        "cl_coach_last_composer_nonce",
        "cl_coach_submitted_nonce",
        "cl_coach_selected_resume_id",
        "cl_otp_reset_email",
        "cl_otp_reset_proof",
        "cl_otp_reset_sent_at",
        "cl_otp_reset_step",
        "cl_otp_reset_mode",
        "cl_resume_dl_cache",
        "_cl_privacy_export_bundle",
        SESSION_ONBOARDING_DONE_USER_ID,
    ):
        st.session_state.pop(key, None)


def set_flash_message(message: str) -> None:
    """Queue a one-time notice shown on the next page render."""
    st.session_state[SESSION_FLASH_KEY] = message


def consume_flash_message() -> str | None:
    """Pop and return queued flash notice if present."""
    msg = st.session_state.pop(SESSION_FLASH_KEY, None)
    return str(msg) if msg else None


def get_current_user(db_path: DbTarget) -> AuthenticatedUser | None:
    """Resolve active authenticated user from database, checking timeout & approval status."""
    raw_id = st.session_state.get(SESSION_USER_ID_KEY)
    if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
        return None

    sess_portal = st.session_state.get(SESSION_PORTAL_KEY)
    sess_portal_key = str(sess_portal) if sess_portal is not None else ""
    scope = _AUTH_REQUEST_SCOPE.get()
    scope_key = (_auth_scope_db_key(db_path), raw_id, sess_portal_key)
    if scope is not None:
        cached_user = scope.get(scope_key)
        if cached_user is not None:
            return cached_user

    last_ts = st.session_state.get(SESSION_LAST_ACTIVITY_KEY)
    if isinstance(last_ts, str) and last_ts:
        try:
            timeout_mins = _get_session_timeout_minutes(db_path)
            if datetime.now(UTC) > datetime.fromisoformat(last_ts) + timedelta(
                minutes=timeout_mins
            ):
                user_tmp = get_user_by_id(db_path, raw_id)
                if user_tmp is not None and database_exists(db_path):
                    timeout_ctx = DbContext(user_id=user_tmp.id, role=user_tmp.role)
                    with rls_context(timeout_ctx):
                        record_auth_event(
                            db_path,
                            user_id=user_tmp.id,
                            identifier=user_tmp.username,
                            portal="admin" if user_tmp.role == "admin" else "user",
                            event_type="session_expired",
                            status="denied",
                            reason="inactivity_timeout",
                            context=timeout_ctx,
                        )
                sign_out_session()
                set_flash_message("Your session expired due to inactivity. Please sign in again.")
                return None
        except ValueError:
            pass

    try:
        user = get_user_by_id(db_path, raw_id)
    except Exception as exc:
        if is_db_unavailable_error(exc):
            logging.getLogger(__name__).warning(
                "Session user lookup failed because database is unavailable (%s).",
                type(exc).__name__,
            )
            st.session_state[DB_ERROR_SESSION_KEY] = (
                "Database connection is temporarily unavailable. Please sign in again once connectivity recovers."
            )
            return None
        raise
    if user is None or not user.is_active or user.approval_status != "approved":
        sign_out_session()
        return None

    sess_portal = st.session_state.get(SESSION_PORTAL_KEY)
    if sess_portal == "admin" and user.role != "admin":
        sign_out_session()
        return None
    if sess_portal == "user" and user.role == "admin":
        sign_out_session()
        return None

    st.session_state[SESSION_LAST_ACTIVITY_KEY] = datetime.now(UTC).isoformat(timespec="seconds")
    if scope is not None:
        scope[scope_key] = user
    return user


def require_page_access(
    db_path: DbTarget,
    *,
    allowed_roles: tuple[str, ...] = ("user", "admin"),
    resource: str = "ui_page",
) -> AuthenticatedUser | None:
    """Enforce page-level RBAC with audit logging on unauthorized access."""
    user = get_current_user(db_path)
    try:
        return require_role(user, allowed_roles, db_path=db_path, resource=resource)
    except AuthorizationError:
        st.error("Authentication and appropriate permissions are required to access this page.")
        return None


def _initials_for_name(full_name: str) -> str:
    parts = [p[0].upper() for p in full_name.split() if p.strip()]
    if not parts:
        return "CL"
    if len(parts) == 1:
        return parts[0]
    return parts[0] + parts[-1]


def render_sidebar_brand(
    user: AuthenticatedUser | None,
    project_root: Path | None = None,
) -> None:
    """Render CareerLens AI crescent wordmark at the very top of the sidebar."""
    if user is None:
        return
    if project_root is not None:
        logo_svg = project_root / "assets" / "careerlens_logo_wordmark.svg"
        if logo_svg.is_file():
            st.logo(str(logo_svg), size="large")
            return
    with st.sidebar:
        admin_tag = (
            '<div class="cl-sidebar-role-tag">Administrator Portal</div>'
            if user.role == "admin"
            else ""
        )
        st.markdown(
            '<div class="cl-sidebar-brand">'
            f"{build_careerlens_logo_svg(32)}"
            '<div><div class="cl-sidebar-title">CareerLens <span>AI</span></div>'
            f"{admin_tag}</div></div>",
            unsafe_allow_html=True,
        )


def fetch_admin_pending_approval_count(db_target: DbTarget, user: AuthenticatedUser) -> int:
    """Return pending approval count strictly for admin users; returns 0 for non-admins."""
    if user.role != "admin" or not database_exists(db_target):
        return 0
    with transaction(db_target, read_only=True, context=DbContext(role="admin")) as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM users WHERE approval_status = 'pending';"
            ).fetchone()[0]
        )


def render_sidebar_footer(
    settings: AppSettings,
    user: AuthenticatedUser | None,
    dataset: dict[str, Any] | None,
    *,
    pending_approval_count: int | None = None,
) -> None:
    """Render user profile initials chip and Sign Out control cleanly below navigation."""
    if user is None:
        return

    with st.sidebar:
        role_label = "Admin" if user.role == "admin" else "Approved User"
        initials = _initials_for_name(user.full_name)
        st.markdown(
            '<div class="cl-user-chip">'
            f'<div class="cl-avatar-circle">{esc(initials)}</div>'
            '<div>'
            f'<div class="cl-user-name">{esc(user.full_name)}</div>'
            f'<div class="cl-user-meta">{esc(role_label)} &middot; @{esc(user.username)}</div>'
            "</div></div>",
            unsafe_allow_html=True,
        )

        db_target = get_db_target(settings)
        if user.role == "admin" and database_exists(db_target):
            p_cnt = (
                int(pending_approval_count)
                if pending_approval_count is not None
                else fetch_admin_pending_approval_count(db_target, user)
            )
            if p_cnt > 0:
                st.warning(f"{p_cnt} pending user approval(s) in queue.")

        if st.button("Sign Out", key="cl_sidebar_sign_out", use_container_width=True):
            sign_out_session(db_target, user)
            st.session_state[SESSION_PORTAL_MODE_KEY] = "admin" if user.role == "admin" else "user"
            set_flash_message("You have signed out cleanly.")
            st.rerun()

        if dataset:
            ver = esc(dataset.get("version_tag"))
            st.caption(f"ESCO + India IT ({ver})")


def render_sidebar_chrome(
    settings: AppSettings,
    user: AuthenticatedUser | None,
    dataset: dict[str, Any] | None,
) -> None:
    """Backward-compatible helper rendering both top brand and bottom profile footer."""
    render_sidebar_brand(user)
    render_sidebar_footer(settings, user, dataset)


def populate_topbar_notifications(
    bell_slot: Any,
    settings: AppSettings,
    user: AuthenticatedUser | None,
) -> None:
    """Populate the topbar notifications popover for non-admin users after main heading renders."""
    if bell_slot is None or user is None or user.role == "admin":
        return
    db_target = get_db_target(settings)
    cached_notifs = get_request_scoped_notifications(db_target, user)
    if cached_notifs is not None:
        notifs = cached_notifs
    else:
        from careerlens.db.repositories import list_user_notifications

        notifs = list_user_notifications(db_target, actor=user, target_user_id=user.id)
    unread = [n for n in notifs if not n["is_read"]]
    with bell_slot.container():
        with st.popover(f"🔔 {len(unread)}" if unread else "🔔", use_container_width=True):
            if not notifs:
                st.caption("All workspace notifications are clear.")
            for n in notifs[:4]:
                st.markdown(f"**{n['title']}** — {n['message']}")


def render_workspace_topbar(
    settings: AppSettings,
    user: AuthenticatedUser | None,
    *,
    pending_approval_count: int | None = None,
    defer_user_notifications: bool = False,
) -> Any | None:
    """Render functional top search, notifications bell, and user initials menu cleanly."""
    if user is None:
        return None

    bell_slot: Any | None = None
    c_search, c_bell, c_prof = st.columns([4.4, 0.85, 0.95], vertical_alignment="center")
    with c_search:
        placeholder = (
            "Search users, datasets, jobs..."
            if user.role == "admin"
            else "Search careers, skills, jobs..."
        )
        query = st.text_input(
            "Workspace search",
            placeholder=placeholder,
            label_visibility="collapsed",
            key="cl_topbar_search_q",
        )
        if query and query.strip():
            q_val = query.strip()
            st.session_state["cl_global_search_query"] = q_val
            pages = st.session_state.get("_cl_nav_pages")
            if user.role != "admin" and isinstance(pages, dict) and "explorer" in pages:
                if st.button(
                    f"Search '{q_val}' in Data Explorer →",
                    key="cl_topbar_search_go",
                ):
                    st.switch_page(pages["explorer"])
            else:
                st.caption(f"Filter active: {q_val}")

    with c_bell:
        db_target = get_db_target(settings)
        if user.role == "admin":
            p_cnt = (
                int(pending_approval_count)
                if pending_approval_count is not None
                else fetch_admin_pending_approval_count(db_target, user)
            )
            with st.popover(f"🔔 {p_cnt}" if p_cnt > 0 else "🔔", use_container_width=True):
                if p_cnt > 0:
                    st.warning(f"{p_cnt} pending registration(s) awaiting review.")
                else:
                    st.caption("No pending approval alerts.")
        else:
            bell_slot = st.empty()
            if defer_user_notifications:
                with bell_slot.container():
                    st.button("🔔", disabled=True, use_container_width=True, key="cl_bell_placeholder")
            else:
                populate_topbar_notifications(bell_slot, settings, user)

    with c_prof:
        initials = _initials_for_name(user.full_name)
        with st.popover(initials, use_container_width=True):
            st.markdown(f"**{user.full_name}**")
            st.caption(f"@{user.username} · {user.role.title()}")
            pages = st.session_state.get("_cl_nav_pages")
            if isinstance(pages, dict) and "settings" in pages:
                if st.button(
                    "Open Settings & Privacy",
                    key="cl_topbar_settings_btn",
                    use_container_width=True,
                ):
                    st.switch_page(pages["settings"])
    return bell_slot


def clear_authenticated_motion_chrome() -> None:
    """Ensure post-login FAB, WiFi overlay, and flags are absent on login/onboarding."""
    components.html(
        """
        <script>
        (function () {
          try {
            var pdoc = window.parent && window.parent.document;
            if (!pdoc) return;
            pdoc.documentElement.removeAttribute("data-cl-authed");
            pdoc.documentElement.removeAttribute("data-cl-loading");
            pdoc.documentElement.removeAttribute("data-cl-coach-busy");
            var fab = pdoc.getElementById("cl-fab-root");
            if (fab) fab.remove();
            var wifi = pdoc.getElementById("cl-global-wifi-overlay");
            if (wifi) wifi.remove();
            var plReveal = pdoc.getElementById("cl-post-login-brand-reveal");
            if (plReveal) plReveal.remove();
            var liveTyping = pdoc.getElementById("cl-coach-live-typing");
            if (liveTyping) liveTyping.remove();
            if (pdoc._clWifiTimer) {
              window.parent.clearTimeout(pdoc._clWifiTimer);
              pdoc._clWifiTimer = null;
            }
            if (pdoc._clWifiWatchdog) {
              window.parent.clearTimeout(pdoc._clWifiWatchdog);
              pdoc._clWifiWatchdog = null;
            }
            if (pdoc._clCoachTimer) {
              window.parent.clearTimeout(pdoc._clCoachTimer);
              pdoc._clCoachTimer = null;
            }
            if (pdoc._clCoachWatchdog) {
              window.parent.clearTimeout(pdoc._clCoachWatchdog);
              pdoc._clCoachWatchdog = null;
            }
            if (pdoc._clFabObserver) {
              pdoc._clFabObserver.disconnect();
              pdoc._clFabObserver = null;
            }
          } catch (_err) {}
        })();
        </script>
        """,
        height=0,
    )


def mount_authenticated_motion_and_fab(user: AuthenticatedUser) -> None:
    """Attach post-login Floating Menu and centered WiFi loader lifecycle controller."""
    wifi_overlay_json = json.dumps(
        build_wifi_loader_overlay_html(
            overlay_id="cl-global-wifi-overlay",
            hidden=True,
            loader_id="wifi-loader",
        )
    ).replace("</", "<\\/")
    if user.role == "admin":
        actions = [
            {"label": "Admin Dashboard", "path": "admin-dashboard", "icon": "shield"},
            {"label": "Approval Queue", "path": "admin-approvals", "icon": "check"},
            {"label": "Job Feeds & Cache", "path": "admin-job-feeds", "icon": "briefcase"},
            {"label": "AI & System Monitor", "path": "admin-monitoring", "icon": "pulse"},
        ]
    else:
        actions = [
            {"label": "Jobs", "path": "job-search", "icon": "briefcase"},
            {"label": "Internships", "path": "internship-finder", "icon": "grad"},
            {"label": "Resume & Skills", "path": "resume-skills", "icon": "doc"},
            {"label": "AI Career Coach", "path": "ai-coach", "icon": "spark"},
            {"label": "Career Analytics", "path": "analytics", "icon": "chart"},
        ]
    actions_json = json.dumps(actions).replace("</", "<\\/")
    svg_open = (
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        'stroke-linejoin="round">'
    )
    icons_js = json.dumps(
        {
            "briefcase": (
                svg_open
                + '<rect x="2" y="7" width="20" height="14" rx="2"/>'
                + '<path d="M16 7V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v2"/></svg>'
            ),
            "grad": (
                svg_open
                + '<path d="M22 10v6M2 10l10-5 10 5-10 5z"/>'
                + '<path d="M6 12v5c3 3 9 3 12 0v-5"/></svg>'
            ),
            "doc": (
                svg_open
                + '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>'
                + '<polyline points="14 2 14 8 20 8"/></svg>'
            ),
            "spark": (
                svg_open
                + '<path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9'
                + 'a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3'
                + 'L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/></svg>'
            ),
            "chart": (
                svg_open
                + '<line x1="18" y1="20" x2="18" y2="10"/>'
                + '<line x1="12" y1="20" x2="12" y2="4"/>'
                + '<line x1="6" y1="20" x2="6" y2="14"/></svg>'
            ),
            "shield": (
                svg_open + '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>'
            ),
            "check": svg_open + '<polyline points="20 6 9 17 4 12"/></svg>',
            "pulse": (
                svg_open + '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>'
            ),
        }
    ).replace("</", "<\\/")
    plus_svg = (
        '<svg class="cl-fab-plus" width="22" height="22" viewBox="0 0 24 24" '
        'fill="none" stroke="currentColor" stroke-width="2.4" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<line x1="12" y1="5" x2="12" y2="19"/>'
        '<line x1="5" y1="12" x2="19" y2="12"/></svg>'
    )
    components.html(
        f"""
        <script>
        (function () {{
          try {{
            var pdoc = window.parent && window.parent.document;
            if (!pdoc || !pdoc.body) return;
            pdoc.documentElement.setAttribute("data-cl-authed", "true");

            var ACTIONS = {actions_json};
            var ICONS = {icons_js};
            var WIFI_OVERLAY_HTML = {wifi_overlay_json};

            function ensureWifiOverlay() {{
              var existingWifi = pdoc.getElementById("cl-global-wifi-overlay");
              if (existingWifi) return existingWifi;
              var wrap = pdoc.createElement("div");
              wrap.innerHTML = WIFI_OVERLAY_HTML;
              var el = wrap.firstElementChild;
              if (el) pdoc.body.appendChild(el);
              return el;
            }}

            function isStreamlitBusy() {{
              var appEl = pdoc.querySelector('[data-testid="stApp"]');
              var rawState = appEl ? appEl.getAttribute("data-test-script-state") : "";
              var scriptState = String(rawState || "");
              if (scriptState === "running") return true;
              if (pdoc.querySelector(".cl-wifi-server-overlay")) return true;
              if (pdoc.querySelector('[data-testid="stStatusWidget"]')) return true;
              return false;
            }}

            function hideWifiLoader() {{
              var overlay = pdoc.getElementById("cl-global-wifi-overlay");
              if (overlay) overlay.hidden = true;
              pdoc.documentElement.removeAttribute("data-cl-loading");
              pdoc._clWifiState = {{ active: false, startedAt: 0, sawRunning: false }};
              if (pdoc._clWifiTimer) {{
                window.parent.clearTimeout(pdoc._clWifiTimer);
                pdoc._clWifiTimer = null;
              }}
              if (pdoc._clWifiWatchdog) {{
                window.parent.clearTimeout(pdoc._clWifiWatchdog);
                pdoc._clWifiWatchdog = null;
              }}
            }}

            function setWifiLoaderLabel(overlay, message) {{
              if (!overlay) return;
              var card = overlay.querySelector(".cl-wifi-card");
              var clean = String(message || "").replace(/\\s+/g, " ").trim();
              if (!clean) {{
                if (card) card.classList.remove("has-label");
                var existingLbl = overlay.querySelector(".cl-wifi-card-label");
                if (existingLbl) existingLbl.remove();
                overlay.setAttribute("aria-label", "Loading");
                return;
              }}
              if (!card) return;
              card.classList.add("has-label");
              var lbl = card.querySelector(".cl-wifi-card-label");
              if (!lbl) {{
                lbl = pdoc.createElement("div");
                lbl.className = "cl-wifi-card-label";
                card.appendChild(lbl);
              }}
              lbl.textContent = clean;
              overlay.setAttribute("aria-label", clean);
            }}

            function resolveNavLabel(linkEl) {{
              if (!linkEl) return "section";
              var raw = "";
              if (typeof linkEl.cloneNode === "function") {{
                var clone = linkEl.cloneNode(true);
                if (clone && typeof clone.querySelectorAll === "function") {{
                  var icons = clone.querySelectorAll(
                    '[data-testid="stIconMaterial"], [data-testid="stIconEmoji"], '
                    + '[data-testid*="Icon"], .material-symbols-rounded, '
                    + '.material-symbols-outlined, .material-icons, '
                    + 'svg, [aria-hidden="true"]'
                  );
                  for (var k = 0; k < icons.length; k++) {{
                    if (icons[k] && icons[k].parentNode) {{
                      icons[k].parentNode.removeChild(icons[k]);
                    }}
                  }}
                }}
                raw = String((clone && clone.textContent) || "");
              }} else {{
                raw = String(linkEl.textContent || "");
              }}
              raw = raw.replace(/\\s+/g, " ").trim();
              if (!raw) return "section";
              return raw.length > 36 ? raw.slice(0, 36).trim() : raw;
            }}

            function resolveButtonLabel(btn) {{
              var raw = String((btn && btn.textContent) || "").replace(/\\s+/g, " ").trim();
              var low = raw.toLowerCase();
              if (low.indexOf("internship") !== -1) return "Loading Internships...";
              if (low.indexOf("search") !== -1 || low.indexOf("job") !== -1) return "Searching jobs...";
              if (low.indexOf("refresh") !== -1 || low.indexOf("sync") !== -1) return "Refreshing live feeds...";
              return "Loading...";
            }}

            function isSameActiveNavLink(linkEl) {{
              if (!linkEl) return true;
              if (linkEl.getAttribute("aria-current") === "page") return true;
              try {{
                var rawHref = linkEl.getAttribute("href");
                if (!rawHref) return false;
                var targetUrl = new URL(rawHref, window.parent.location.href);
                var curPath = String(window.parent.location.pathname || "").replace(/\\/+$/, "");
                var tgtPath = String(targetUrl.pathname || "").replace(/\\/+$/, "");
                return Boolean(curPath && tgtPath && curPath === tgtPath);
              }} catch (_e) {{
                return false;
              }}
            }}

            function syncWifiState() {{
              var state = pdoc._clWifiState;
              if (!state || !state.active) return;
              if (isStreamlitBusy()) {{
                state.sawRunning = true;
                if (pdoc._clWifiTimer) {{
                  window.parent.clearTimeout(pdoc._clWifiTimer);
                  pdoc._clWifiTimer = null;
                }}
                return;
              }}
              var elapsed = Date.now() - Number(state.startedAt || 0);
              var waitMs = state.sawRunning ? 40 : Math.max(80, 420 - elapsed);
              if (!pdoc._clWifiTimer) {{
                pdoc._clWifiTimer = window.parent.setTimeout(function () {{
                  pdoc._clWifiTimer = null;
                  var cur = pdoc._clWifiState;
                  if (cur && cur.active && !isStreamlitBusy()) {{
                    hideWifiLoader();
                  }}
                }}, waitMs);
              }}
            }}

            function isCoachContext(target) {{
              var loc = String(window.parent.location.pathname || "");
              if (loc.indexOf("ai-coach") !== -1) return true;
              if (pdoc.querySelector(".cl-coach-page-marker")) return true;
              if (target && typeof target.closest === "function") {{
                if (
                  target.closest(
                    ".cl-coach-main-anchor, .cl-coach-ctx-anchor, "
                    + ".st-key-cl_coach_scroll_box, .st-key-cl_coach_composer_dock"
                  )
                ) {{
                  return true;
                }}
              }}
              return false;
            }}

            function isCoachChatActionButton(btn) {{
              if (!btn || typeof btn.closest !== "function") return false;
              if (!btn.closest(".st-key-cl_coach_scroll_box")) return false;
              if (btn.closest('[class*="st-key-cl_coach_copy_"]')) return false;
              if (btn.closest('[data-testid="stExpander"]')) return false;
              return true;
            }}

            function hideCoachTyping() {{
              var liveEl = pdoc.getElementById("cl-coach-live-typing");
              if (liveEl) liveEl.remove();
              pdoc.documentElement.removeAttribute("data-cl-coach-busy");
              pdoc._clCoachState = {{ active: false, startedAt: 0, sawRunning: false }};
              if (pdoc._clCoachTimer) {{
                window.parent.clearTimeout(pdoc._clCoachTimer);
                pdoc._clCoachTimer = null;
              }}
              if (pdoc._clCoachWatchdog) {{
                window.parent.clearTimeout(pdoc._clCoachWatchdog);
                pdoc._clCoachWatchdog = null;
              }}
            }}

            function syncCoachTypingState() {{
              var cstate = pdoc._clCoachState;
              if (!cstate || !cstate.active) return;
              if (!isCoachContext(null)) {{
                hideCoachTyping();
                return;
              }}
              var liveEl = pdoc.getElementById("cl-coach-live-typing");
              var serverTyping = pdoc.querySelector(
                ".st-key-cl_coach_scroll_box .cl-coach-typing-card[data-cl-server-typing='1']"
              );
              if (serverTyping && liveEl) {{
                liveEl.hidden = true;
              }}
              if (isStreamlitBusy() || serverTyping) {{
                cstate.sawRunning = true;
                if (pdoc._clCoachTimer) {{
                  window.parent.clearTimeout(pdoc._clCoachTimer);
                  pdoc._clCoachTimer = null;
                }}
                return;
              }}
              var elapsed = Date.now() - Number(cstate.startedAt || 0);
              var waitMs = cstate.sawRunning ? 95 : Math.max(140, 480 - elapsed);
              if (!pdoc._clCoachTimer) {{
                pdoc._clCoachTimer = window.parent.setTimeout(function () {{
                  pdoc._clCoachTimer = null;
                  var cur = pdoc._clCoachState;
                  var stillServer = pdoc.querySelector(
                    ".st-key-cl_coach_scroll_box .cl-coach-typing-card[data-cl-server-typing='1']"
                  );
                  if (cur && cur.active && !isStreamlitBusy() && !stillServer) {{
                    hideCoachTyping();
                  }}
                }}, waitMs);
              }}
            }}

            function showCoachTyping() {{
              hideWifiLoader();
              pdoc.documentElement.setAttribute("data-cl-coach-busy", "true");
              pdoc._clCoachState = {{
                active: true,
                startedAt: Date.now(),
                sawRunning: isStreamlitBusy()
              }};
              if (pdoc._clCoachWatchdog) {{
                window.parent.clearTimeout(pdoc._clCoachWatchdog);
              }}
              pdoc._clCoachWatchdog = window.parent.setTimeout(function () {{
                hideCoachTyping();
              }}, 30000);

              var serverTyping = pdoc.querySelector(
                ".st-key-cl_coach_scroll_box .cl-coach-typing-card[data-cl-server-typing='1']"
              );
              if (!serverTyping) {{
                var scrollBox = pdoc.querySelector(".st-key-cl_coach_scroll_box");
                var dock = pdoc.querySelector(".st-key-cl_coach_composer_dock");
                var liveEl = pdoc.getElementById("cl-coach-live-typing");
                if (!liveEl) {{
                  liveEl = pdoc.createElement("div");
                  liveEl.id = "cl-coach-live-typing";
                  liveEl.className = "cl-coach-typing-card cl-coach-typing-live";
                  liveEl.setAttribute("role", "status");
                  liveEl.setAttribute("aria-live", "polite");
                  liveEl.innerHTML =
                    '<span class="cl-coach-typing-badge">AI</span>' +
                    '<span class="cl-coach-typing-label">CareerLens AI is thinking</span>' +
                    '<span class="cl-typing-dots" aria-hidden="true">' +
                    "<span></span><span></span><span></span></span>";
                }}
                liveEl.hidden = false;
                if (dock && dock.parentElement && liveEl.parentElement !== dock.parentElement) {{
                  dock.parentElement.insertBefore(liveEl, dock);
                }} else if (
                  scrollBox &&
                  scrollBox.parentElement &&
                  liveEl.parentElement !== scrollBox.parentElement
                ) {{
                  scrollBox.parentElement.insertBefore(liveEl, scrollBox.nextSibling);
                }}
                if (scrollBox) {{
                  scrollBox.scrollTop = scrollBox.scrollHeight;
                }}
              }}
              syncCoachTypingState();
            }}

            function showWifiLoader(label, forceForNav) {{
              if (!forceForNav && isCoachContext(null)) {{
                hideWifiLoader();
                return;
              }}
              var overlay = ensureWifiOverlay();
              if (!overlay) return;
              if (forceForNav) hideCoachTyping();
              setWifiLoaderLabel(overlay, label || "Loading...");
              pdoc.documentElement.setAttribute("data-cl-loading", "true");
              overlay.hidden = false;
              pdoc._clWifiState = {{
                active: true,
                startedAt: Date.now(),
                sawRunning: isStreamlitBusy()
              }};
              if (pdoc._clWifiWatchdog) {{
                window.parent.clearTimeout(pdoc._clWifiWatchdog);
              }}
              pdoc._clWifiWatchdog = window.parent.setTimeout(function () {{
                hideWifiLoader();
              }}, 30000);
              syncWifiState();
            }}

            function isInstantUiTarget(target) {{
              if (!target || typeof target.closest !== "function") return true;
              var instantSel = [
                '[data-testid="stPopover"]',
                '[data-testid="stPopoverBody"]',
                '[data-testid="stExpander"] summary',
                '[data-testid="stExpanderToggleIcon"]',
                '[data-testid="stDownloadButton"]',
                '[role="tab"]',
                '[role="tablist"]',
                '[data-baseweb="tab"]',
                '[data-baseweb="select"]',
                '[role="combobox"]',
                '[role="listbox"]',
                '[role="option"]',
                '[role="menu"]',
                '[role="menuitem"]',
                '[data-testid="stSelectbox"]',
                '[data-testid="stMultiSelect"]',
                '[data-testid="stCheckbox"]',
                '[data-testid="stRadio"]',
                '#cl-fab-root',
                '[data-testid="stSidebarCollapseButton"]',
                '[data-testid="stExpandSidebarButton"]',
                '[data-testid="stBaseButton-header"]',
                '[data-testid="stBaseButton-headerNoPadding"]',
                '.cl-no-loader',
                'a[target="_blank"]'
              ].join(",");
              return Boolean(target.closest(instantSel));
            }}

            ensureWifiOverlay();

            if (pdoc._clWifiDocClick) {{
              pdoc.removeEventListener("click", pdoc._clWifiDocClick, true);
            }}
            pdoc._clWifiDocClick = function (ev) {{
              if (pdoc.documentElement.getAttribute("data-cl-loading") === "true") {{
                var activeOv = pdoc.getElementById("cl-global-wifi-overlay");
                if (activeOv && !activeOv.hidden) {{
                  ev.preventDefault();
                  ev.stopPropagation();
                  return;
                }}
              }}
              var t = ev.target;
              if (!t || typeof t.closest !== "function") return;
              var navLink = t.closest(
                'a[data-testid="stSidebarNavLink"], [data-testid="stSidebarNav"] a'
              );
              if (navLink) {{
                if (
                  ev.metaKey ||
                  ev.ctrlKey ||
                  ev.shiftKey ||
                  ev.altKey ||
                  (typeof ev.button === "number" && ev.button !== 0) ||
                  String(navLink.getAttribute("target") || "").toLowerCase() === "_blank"
                ) {{
                  return;
                }}
                if (isSameActiveNavLink(navLink)) return;
                var navLabel = resolveNavLabel(navLink);
                showWifiLoader("Loading " + navLabel + "...", true);
                return;
              }}
              var btn = t.closest(
                '[data-testid="stButton"] button, [data-testid="stFormSubmitButton"] button'
              );
              if (!btn) return;
              if (btn.disabled || btn.getAttribute("aria-disabled") === "true") return;
              if (btn.hasAttribute("aria-haspopup") || btn.hasAttribute("aria-expanded")) return;
              if (isCoachContext(btn)) {{
                if (isCoachChatActionButton(btn)) {{
                  if (pdoc.documentElement.getAttribute("data-cl-coach-busy") === "true") {{
                    ev.preventDefault();
                    ev.stopPropagation();
                    return;
                  }}
                  showCoachTyping();
                }}
                return;
              }}
              if (isInstantUiTarget(btn)) return;
              showWifiLoader(resolveButtonLabel(btn), false);
            }};
            pdoc.addEventListener("click", pdoc._clWifiDocClick, true);

            var pwin = window.parent;
            if (pwin._clWifiShowHandler) {{
              pwin.removeEventListener("cl:wifi-loader-show", pwin._clWifiShowHandler);
            }}
            pwin._clWifiShowHandler = function () {{
              if (isCoachContext(null)) return;
              showWifiLoader();
            }};
            pwin.addEventListener("cl:wifi-loader-show", pwin._clWifiShowHandler);

            if (pwin._clCoachTypingStartHandler) {{
              pwin.removeEventListener(
                "cl:coach-typing-start",
                pwin._clCoachTypingStartHandler
              );
            }}
            pwin._clCoachTypingStartHandler = function () {{
              showCoachTyping();
            }};
            pwin.addEventListener("cl:coach-typing-start", pwin._clCoachTypingStartHandler);

            if (pwin._clCoachTypingStopHandler) {{
              pwin.removeEventListener(
                "cl:coach-typing-stop",
                pwin._clCoachTypingStopHandler
              );
            }}
            pwin._clCoachTypingStopHandler = function () {{
              hideCoachTyping();
            }};
            pwin.addEventListener("cl:coach-typing-stop", pwin._clCoachTypingStopHandler);

            function syncFabPlacement() {{
              syncWifiState();
              syncCoachTypingState();
              var root = pdoc.getElementById("cl-fab-root");
              if (!root) return;
              var unauthedSel = [
                'iframe[title*="careerlens_auth"]',
                'iframe[title*="careerlens_onboarding_stage"]'
              ].join(",");
              var hasSidebar = !!pdoc.querySelector('[data-testid="stSidebarNavLink"]');
              if (pdoc.querySelector(unauthedSel) && !hasSidebar) {{
                root.remove();
                hideWifiLoader();
                pdoc.documentElement.removeAttribute("data-cl-authed");
                return;
              }}
              var loc = String(window.parent.location.pathname || "");
              if (loc.indexOf("ai-coach") !== -1) {{
                root.classList.add("is-coach-route");
              }} else {{
                root.classList.remove("is-coach-route");
              }}
            }}

            function bindObserver() {{
              if (typeof window.parent.MutationObserver !== "function") return;
              if (pdoc._clFabObserver) {{
                pdoc._clFabObserver.disconnect();
              }}
              pdoc._clFabObserver = new window.parent.MutationObserver(syncFabPlacement);
              pdoc._clFabObserver.observe(pdoc.body, {{
                childList: true,
                subtree: true,
                attributes: true,
                attributeFilter: ["data-test-script-state"]
              }});
            }}

            var existing = pdoc.getElementById("cl-fab-root");
            if (existing) {{
              existing.remove();
            }}

            var root = pdoc.createElement("div");
            root.id = "cl-fab-root";
            root.className = "cl-fab-root";

            var menu = pdoc.createElement("div");
            menu.className = "cl-fab-menu";
            menu.setAttribute("role", "menu");
            menu.hidden = true;

            ACTIONS.forEach(function (act, idx) {{
              var item = pdoc.createElement("button");
              item.type = "button";
              item.className = "cl-fab-item";
              item.style.setProperty("--i", String(idx));
              item.setAttribute("role", "menuitem");
              item.setAttribute("data-route", act.path);
              item.innerHTML =
                '<span class="cl-fab-item-icon">' + (ICONS[act.icon] || ICONS.spark) + "</span>" +
                '<span class="cl-fab-item-label">' + act.label + "</span>";
              item.addEventListener("click", function () {{
                closeMenu();
                var links = pdoc.querySelectorAll('[data-testid="stSidebarNavLink"]');
                for (var j = 0; j < links.length; j++) {{
                  var href = String(links[j].getAttribute("href") || "");
                  var lbl = links[j].textContent.trim();
                  if (href.endsWith("/" + act.path) || href === act.path || lbl === act.label) {{
                    links[j].click();
                    return;
                  }}
                }}
              }});
              menu.appendChild(item);
            }});

            var trigger = pdoc.createElement("button");
            trigger.id = "cl-fab-trigger";
            trigger.type = "button";
            trigger.className = "cl-fab-trigger";
            trigger.setAttribute("aria-label", "Quick navigation menu");
            trigger.setAttribute("aria-expanded", "false");
            trigger.innerHTML = '{plus_svg}';

            function openMenu() {{
              menu.hidden = false;
              root.classList.remove("is-closing");
              void menu.offsetWidth;
              root.classList.add("is-open");
              trigger.setAttribute("aria-expanded", "true");
            }}

            function closeMenu() {{
              if (!root.classList.contains("is-open")) return;
              root.classList.remove("is-open");
              root.classList.add("is-closing");
              trigger.setAttribute("aria-expanded", "false");
              window.parent.setTimeout(function () {{
                if (!root.classList.contains("is-open")) {{
                  menu.hidden = true;
                  root.classList.remove("is-closing");
                }}
              }}, 210);
            }}

            trigger.addEventListener("click", function (ev) {{
              ev.stopPropagation();
              if (root.classList.contains("is-open")) closeMenu();
              else openMenu();
            }});

            if (pdoc._clFabDocClick) {{
              pdoc.removeEventListener("click", pdoc._clFabDocClick);
            }}
            pdoc._clFabDocClick = function (ev) {{
              if (root.classList.contains("is-open") && !root.contains(ev.target)) {{
                closeMenu();
              }}
            }};
            pdoc.addEventListener("click", pdoc._clFabDocClick);

            if (pdoc._clFabDocKey) {{
              pdoc.removeEventListener("keydown", pdoc._clFabDocKey);
            }}
            pdoc._clFabDocKey = function (ev) {{
              if (ev.key === "Escape") closeMenu();
            }};
            pdoc.addEventListener("keydown", pdoc._clFabDocKey);

            root.appendChild(menu);
            root.appendChild(trigger);
            pdoc.body.appendChild(root);
            syncFabPlacement();
            bindObserver();
          }} catch (_err) {{}}
        }})();
        </script>
        """,
        height=0,
    )
