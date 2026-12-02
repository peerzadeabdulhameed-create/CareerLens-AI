"""Streamlit runtime bootstrap, DB/taxonomy cached readers, and session auth helpers."""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import streamlit as st

from careerlens.config import AppSettings, load_settings
from careerlens.constants import DEFAULT_SESSION_TIMEOUT_MINUTES
from careerlens.db.connection import get_connection
from careerlens.db.repositories import (
    get_active_dataset_metadata,
    get_active_taxonomy_counts,
    list_active_occupations,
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
from careerlens.security.logging_utils import setup_logging
from careerlens.ui.components import build_careerlens_logo_svg, esc

SESSION_USER_ID_KEY = "careerlens_user_id"
SESSION_PORTAL_KEY = "careerlens_session_portal"
SESSION_LAST_ACTIVITY_KEY = "careerlens_last_activity_ts"
SESSION_PORTAL_MODE_KEY = "careerlens_portal_mode"
SESSION_FLASH_KEY = "careerlens_flash_msg"
SESSION_SELECTED_RESUME_ID = "careerlens_selected_resume_id"
SESSION_LAST_JOB_OUTCOME = "careerlens_last_job_outcome"


def _bootstrap_public_dataset_if_empty(settings: AppSettings) -> None:
    """Seed public ESCO ICT + India IT taxonomy automatically on first clean Cloud startup."""
    if settings.env == "testing":
        return
    if get_active_dataset_metadata(settings.db_path) is not None:
        return
    raw_path = settings.raw_data_dir / "esco_v1_2_1_ict_raw.json"
    if not raw_path.is_file():
        return

    from careerlens.data_pipeline.esco_loader import load_and_validate_esco_snapshot
    from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle

    processed_path = settings.processed_data_dir / "india_it_taxonomy_v1.json"
    bundle = load_and_validate_esco_snapshot(
        raw_path,
        processed_out_path=processed_path,
        strict_mode=False,
    )
    staged = stage_dataset_bundle(settings.db_path, bundle, actor_username="system_bootstrap")
    activate_dataset_version(
        settings.db_path,
        staged.dataset_version_id,
        actor_username="system_bootstrap",
    )


@st.cache_resource(show_spinner=False)
def _init_runtime_for_target(
    db_override: str,
    env_override: str,
    uploads_override: str,
    backups_override: str,
) -> AppSettings:
    """Load settings, ensure directories/schema/dataset exist, and attach redacted logging."""
    del db_override, env_override, uploads_override, backups_override
    settings = load_settings()
    settings.ensure_runtime_directories()
    init_database(settings.db_path)
    _bootstrap_public_dataset_if_empty(settings)
    setup_logging(settings)
    return settings


def get_runtime_settings() -> AppSettings:
    """Return validated runtime settings scoped by active environment overrides."""
    db_override = os.environ.get("CAREERLENS_DB_PATH", "")
    env_override = os.environ.get("CAREERLENS_ENV", "")
    uploads_override = os.environ.get("CAREERLENS_UPLOADS_DIR", "")
    backups_override = os.environ.get("CAREERLENS_BACKUPS_DIR", "")
    return _init_runtime_for_target(
        db_override,
        env_override,
        uploads_override,
        backups_override,
    )


@st.cache_data(ttl=300, show_spinner=False)
def load_active_dataset_cached(db_path_str: str) -> dict[str, Any] | None:
    """Return cached metadata for the currently active taxonomy dataset."""
    return get_active_dataset_metadata(Path(db_path_str))


@st.cache_data(ttl=300, show_spinner=False)
def load_taxonomy_counts_cached(db_path_str: str) -> dict[str, int]:
    """Return cached counts for IT categories, active occupations, and skills."""
    return get_active_taxonomy_counts(Path(db_path_str))


@st.cache_data(ttl=300, show_spinner=False)
def load_it_categories_cached(db_path_str: str) -> list[dict[str, Any]]:
    """Return cached list of the 18 strict India IT categories."""
    return list_it_categories(Path(db_path_str))


@st.cache_data(ttl=300, show_spinner=False)
def load_occupations_by_category_cached(
    db_path_str: str,
    category_name: str | None = None,
) -> list[dict[str, Any]]:
    """Return cached active IT occupations filtered by category name."""
    return list_active_occupations(Path(db_path_str), category_name=category_name)


@st.cache_resource(show_spinner=False)
def get_career_matcher_cached(db_path_str: str, dataset_version_tag: str) -> CareerMatcher:
    """Return cached TF-IDF + skill matcher invalidated cleanly on active dataset changes."""
    del dataset_version_tag
    return CareerMatcher.from_database(Path(db_path_str))


@st.cache_resource(show_spinner=False)
def get_skill_vocabulary_cached(
    db_path_str: str,
    dataset_version_tag: str,
) -> tuple[SkillMatchRule, ...]:
    """Return compiled active ESCO skill rules cached per active taxonomy version."""
    del dataset_version_tag
    return load_active_skill_vocabulary(Path(db_path_str))


@st.cache_data(ttl=300, show_spinner=False)
def load_skill_metadata_cached(
    db_path_str: str,
    dataset_version_tag: str,
) -> dict[str, dict[str, Any]]:
    """Return cached active ESCO skill descriptions and types for roadmap generation."""
    del dataset_version_tag
    return load_skill_metadata_map(Path(db_path_str))


def _get_session_timeout_minutes(db_path: Path) -> int:
    if not db_path.is_file():
        return DEFAULT_SESSION_TIMEOUT_MINUTES
    conn = get_connection(db_path, read_only=True)
    try:
        row = conn.execute(
            "SELECT setting_value FROM system_settings WHERE setting_key = ?;",
            ("session_timeout_minutes",),
        ).fetchone()
        if row and str(row["setting_value"]).isdigit():
            return max(5, min(1440, int(row["setting_value"])))
    except (sqlite3.Error, ValueError):
        return DEFAULT_SESSION_TIMEOUT_MINUTES
    finally:
        conn.close()
    return DEFAULT_SESSION_TIMEOUT_MINUTES


def sign_in_session(user: AuthenticatedUser, *, portal: str | None = None) -> None:
    """Persist only the authenticated user ID, active portal, and fresh activity timestamp."""
    st.session_state[SESSION_USER_ID_KEY] = int(user.id)
    st.session_state[SESSION_PORTAL_KEY] = portal or ("admin" if user.role == "admin" else "user")
    st.session_state[SESSION_LAST_ACTIVITY_KEY] = datetime.now(UTC).isoformat(timespec="seconds")
    st.session_state.pop("cl_auth_view_mode", None)
    st.session_state.pop("cl_mfa_challenge_id", None)


def sign_out_session(
    db_path: Path | None = None,
    user: AuthenticatedUser | None = None,
) -> None:
    """Clear current authenticated session state safely and optionally audit logout."""
    if db_path is not None and user is not None and db_path.is_file():
        portal_val = str(st.session_state.get(SESSION_PORTAL_KEY) or user.role)
        safe_portal = "admin" if portal_val == "admin" else "user"
        record_auth_event(
            db_path,
            user_id=user.id,
            identifier=user.username,
            portal=safe_portal,
            event_type="logout",
            status="success",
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
    ):
        st.session_state.pop(key, None)


def set_flash_message(message: str) -> None:
    """Queue a one-time notice shown on the next page render."""
    st.session_state[SESSION_FLASH_KEY] = message


def consume_flash_message() -> str | None:
    """Pop and return queued flash notice if present."""
    msg = st.session_state.pop(SESSION_FLASH_KEY, None)
    return str(msg) if msg else None


def get_current_user(db_path: Path) -> AuthenticatedUser | None:
    """Resolve active authenticated user from SQLite, checking timeout & approval status."""
    raw_id = st.session_state.get(SESSION_USER_ID_KEY)
    if not isinstance(raw_id, int) or raw_id <= 0:
        return None

    last_ts = st.session_state.get(SESSION_LAST_ACTIVITY_KEY)
    if isinstance(last_ts, str) and last_ts:
        try:
            timeout_mins = _get_session_timeout_minutes(db_path)
            if datetime.now(UTC) > datetime.fromisoformat(last_ts) + timedelta(
                minutes=timeout_mins
            ):
                user_tmp = get_user_by_id(db_path, raw_id)
                if user_tmp is not None and db_path.is_file():
                    record_auth_event(
                        db_path,
                        user_id=user_tmp.id,
                        identifier=user_tmp.username,
                        portal="admin" if user_tmp.role == "admin" else "user",
                        event_type="session_expired",
                        status="denied",
                        reason="inactivity_timeout",
                    )
                sign_out_session()
                set_flash_message("Your session expired due to inactivity. Please sign in again.")
                return None
        except ValueError:
            pass

    user = get_user_by_id(db_path, raw_id)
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
    return user


def require_page_access(
    db_path: Path,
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


def render_sidebar_footer(
    settings: AppSettings,
    user: AuthenticatedUser | None,
    dataset: dict[str, Any] | None,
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

        if user.role == "admin" and settings.db_path.is_file():
            conn = get_connection(settings.db_path, read_only=True)
            try:
                p_cnt = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE approval_status = 'pending';"
                ).fetchone()[0]
            finally:
                conn.close()
            if p_cnt > 0:
                st.warning(f"{int(p_cnt)} pending user approval(s) in queue.")

        if st.button("Sign Out", key="cl_sidebar_sign_out", use_container_width=True):
            sign_out_session(settings.db_path, user)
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


def render_workspace_topbar(settings: AppSettings, user: AuthenticatedUser | None) -> None:
    """Render functional top search, notifications bell, and user initials menu cleanly."""
    if user is None:
        return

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
        if user.role == "admin":
            p_cnt = 0
            if settings.db_path.is_file():
                conn = get_connection(settings.db_path, read_only=True)
                try:
                    p_cnt = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM users WHERE approval_status = 'pending';"
                        ).fetchone()[0]
                    )
                finally:
                    conn.close()
            with st.popover(f"🔔 {p_cnt}" if p_cnt > 0 else "🔔", use_container_width=True):
                if p_cnt > 0:
                    st.warning(f"{p_cnt} pending registration(s) awaiting review.")
                else:
                    st.caption("No pending approval alerts.")
        else:
            from careerlens.db.repositories import list_user_notifications

            notifs = list_user_notifications(settings.db_path, actor=user, target_user_id=user.id)
            unread = [n for n in notifs if not n["is_read"]]
            with st.popover(f"🔔 {len(unread)}" if unread else "🔔", use_container_width=True):
                if not notifs:
                    st.caption("All workspace notifications are clear.")
                for n in notifs[:4]:
                    st.markdown(f"**{n['title']}** — {n['message']}")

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
