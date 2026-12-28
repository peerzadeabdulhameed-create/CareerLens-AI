"""Main Streamlit entrypoint and programmatic RBAC navigation router for CareerLens AI."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import streamlit as st

_SRC_DIR = str(Path(__file__).resolve().parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

_FAVICON_PATH = Path(__file__).resolve().parent / "assets" / "careerlens_favicon.png"
_PAGE_ICON: str = str(_FAVICON_PATH) if _FAVICON_PATH.exists() else ":compass:"

st.set_page_config(
    page_title="CareerLens AI — India IT Career Intelligence",
    page_icon=_PAGE_ICON,
    layout="wide",
    initial_sidebar_state="expanded",
)

from views.admin_data_view import (  # noqa: E402
    render_admin_security_page,
    render_admin_taxonomy_page,
)
from views.admin_users_view import (  # noqa: E402
    render_admin_approvals_page,
    render_admin_users_page,
)
from views.admin_view import (  # noqa: E402
    render_admin_analytics_page,
    render_admin_dashboard_page,
    render_admin_data_management_page,
    render_admin_jobs_page,
    render_admin_monitoring_page,
)
from views.analytics_view import render_analytics_page  # noqa: E402
from views.auth_view import render_auth_page  # noqa: E402
from views.coach_view import render_coach_page  # noqa: E402
from views.dashboard_view import render_dashboard_page  # noqa: E402
from views.docs_view import render_docs_page  # noqa: E402
from views.explorer_view import render_explorer_page  # noqa: E402
from views.internships_view import render_internships_page  # noqa: E402
from views.interview_view import render_interview_page  # noqa: E402
from views.jobs_view import render_jobs_page, render_saved_jobs_page  # noqa: E402
from views.onboarding_view import render_onboarding_page  # noqa: E402
from views.privacy_view import render_settings_privacy_page  # noqa: E402
from views.recommendations_view import render_recommendations_page  # noqa: E402
from views.resume_view import render_resume_page  # noqa: E402
from views.roadmap_view import render_roadmap_page  # noqa: E402

from careerlens.db.connection import is_db_unavailable_error  # noqa: E402
from careerlens.db.repositories import get_user_career_profile  # noqa: E402
from careerlens.telemetry import (  # noqa: E402
    begin_perf_request_scope,
    current_perf_trace,
    record_perf_ms,
    set_perf_page,
)
from careerlens.ui.components import (  # noqa: E402
    inject_global_styles,
    inject_unauthenticated_viewport_css,
    render_dashboard_boot_splash,
    render_post_login_brand_reveal,
)
from careerlens.ui.runtime import (  # noqa: E402
    DB_ERROR_SESSION_KEY,
    SESSION_ONBOARDING_DONE_USER_ID,
    begin_auth_request_scope,
    clear_authenticated_motion_chrome,
    db_target_cache_key,
    fetch_admin_pending_approval_count,
    format_db_unavailable_message,
    get_current_user,
    get_db_target,
    get_runtime_settings,
    load_active_dataset_cached,
    mount_authenticated_motion_and_fab,
    populate_topbar_notifications,
    render_sidebar_brand,
    render_sidebar_footer,
    render_workspace_topbar,
)


def _is_onboarding_completed_for_session(db_target: object, user: object) -> bool:
    """Check onboarding completion with a user-ID-scoped session flag (not an auth check)."""
    uid = int(user.id)  # type: ignore[attr-defined]
    cached_uid = st.session_state.get(SESSION_ONBOARDING_DONE_USER_ID)
    if not isinstance(cached_uid, bool) and isinstance(cached_uid, int) and cached_uid == uid:
        return True
    if cached_uid is not None:
        st.session_state.pop(SESSION_ONBOARDING_DONE_USER_ID, None)
    completed = bool(
        get_user_career_profile(
            db_target,  # type: ignore[arg-type]
            actor=user,  # type: ignore[arg-type]
            target_user_id=uid,
        ).get("onboarding_completed")
    )
    if completed:
        st.session_state[SESSION_ONBOARDING_DONE_USER_ID] = uid
    return completed


def main() -> None:
    """Initialize runtime environment, enforce navigation RBAC, and dispatch active page."""
    with begin_perf_request_scope(), begin_auth_request_scope():
        _run_app()


def _run_app() -> None:
    """Execute one Streamlit script run inside a fresh per-rerun auth scope."""
    perf_on = current_perf_trace() is not None
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    t_css = time.perf_counter() if perf_on else 0.0
    inject_global_styles(settings.project_root / "assets" / "styles.css")
    if perf_on:
        record_perf_ms("css_ms", (time.perf_counter() - t_css) * 1000.0)

    db_error = str(st.session_state.get(DB_ERROR_SESSION_KEY) or "").strip()
    if db_error:
        user = None
        dataset = None
    else:
        t_auth = time.perf_counter() if perf_on else 0.0
        user = get_current_user(db_target)
        if perf_on:
            record_perf_ms("auth_ms", (time.perf_counter() - t_auth) * 1000.0)
        try:
            dataset = load_active_dataset_cached(db_target_cache_key(settings))
        except Exception as exc:
            if not is_db_unavailable_error(exc):
                raise
            st.session_state[DB_ERROR_SESSION_KEY] = format_db_unavailable_message(settings, exc)
            user = None
            dataset = None

    showing_onboarding = False
    admin_pending_count: int | None = None
    if user is None:
        st.session_state.pop(SESSION_ONBOARDING_DONE_USER_ID, None)
        st.session_state["_cl_seen_auth_splash"] = True
        inject_unauthenticated_viewport_css()
        auth_page = st.Page(
            render_auth_page,
            title="CareerLens AI — Sign In",
            icon=":material/login:",
            url_path="auth",
            default=True,
        )
        nav = st.navigation([auth_page])
    elif user.role != "admin" and (
        (settings.env != "testing" or st.session_state.get("_cl_force_onboarding"))
        and not st.session_state.get("_cl_onboarding_skipped")
        and not _is_onboarding_completed_for_session(db_target, user)
    ):
        showing_onboarding = True
        st.session_state["_cl_seen_auth_splash"] = True
        inject_unauthenticated_viewport_css()
        onboarding_page = st.Page(
            render_onboarding_page,
            title="Welcome to CareerLens",
            icon=":material/auto_awesome:",
            url_path="welcome",
            default=True,
        )
        nav = st.navigation([onboarding_page])
    elif user.role == "admin":
        render_sidebar_brand(user, settings.project_root)
        admin_dash = st.Page(
            render_admin_dashboard_page,
            title="Admin Dashboard",
            icon=":material/admin_panel_settings:",
            url_path="admin-dashboard",
            default=True,
        )
        admin_approvals = st.Page(
            render_admin_approvals_page,
            title="Approval Queue",
            icon=":material/how_to_reg:",
            url_path="admin-approvals",
        )
        admin_users = st.Page(
            render_admin_users_page,
            title="User Management",
            icon=":material/group:",
            url_path="admin-users",
        )
        admin_taxonomy = st.Page(
            render_admin_taxonomy_page,
            title="Career & Skill Data",
            icon=":material/schema:",
            url_path="admin-taxonomy",
        )
        admin_jobs = st.Page(
            render_admin_jobs_page,
            title="Job Feeds & Cache",
            icon=":material/work_history:",
            url_path="admin-job-feeds",
        )
        admin_monitor = st.Page(
            render_admin_monitoring_page,
            title="AI & System Monitor",
            icon=":material/monitoring:",
            url_path="admin-monitoring",
        )
        admin_analytics = st.Page(
            render_admin_analytics_page,
            title="Admin Analytics",
            icon=":material/bar_chart:",
            url_path="admin-analytics",
        )
        admin_security = st.Page(
            render_admin_security_page,
            title="Audit & Security",
            icon=":material/verified_user:",
            url_path="admin-security",
        )
        admin_data = st.Page(
            render_admin_data_management_page,
            title="Data Management",
            icon=":material/backup:",
            url_path="admin-data",
        )
        settings_page = st.Page(
            render_settings_privacy_page,
            title="Settings & Privacy",
            icon=":material/manage_accounts:",
            url_path="settings",
        )
        explorer_page = st.Page(
            render_explorer_page,
            title="Data Explorer",
            icon=":material/database_search:",
            url_path="admin-explorer",
        )
        docs_page = st.Page(
            render_docs_page,
            title="Documentation",
            icon=":material/menu_book:",
            url_path="documentation",
        )
        admin_sections: dict[str, list[st.Page]] = {
            "Administration Overview": [admin_dash, admin_analytics, admin_monitor],
            "Accounts & Governance": [admin_approvals, admin_users, admin_security],
            "Data & Feeds": [admin_taxonomy, admin_jobs, admin_data, explorer_page],
            "Account & Docs": [settings_page, docs_page],
        }
        st.session_state["_cl_nav_pages"] = {"settings": settings_page}
        nav = st.navigation(admin_sections, expanded=True)
        admin_pending_count = fetch_admin_pending_approval_count(db_target, user)
        render_sidebar_footer(
            settings,
            user,
            dataset,
            pending_approval_count=admin_pending_count,
        )
    else:
        render_sidebar_brand(user, settings.project_root)
        dashboard_page = st.Page(
            render_dashboard_page,
            title="Dashboard",
            icon=":material/space_dashboard:",
            url_path="dashboard",
            default=True,
        )
        resume_page = st.Page(
            render_resume_page,
            title="Resume & Skills",
            icon=":material/upload_file:",
            url_path="resume-skills",
        )
        rec_page = st.Page(
            render_recommendations_page,
            title="Career & Skill Gap",
            icon=":material/psychology:",
            url_path="career-recommendations",
        )
        roadmap_page = st.Page(
            render_roadmap_page,
            title="Learning Roadmap",
            icon=":material/route:",
            url_path="learning-roadmap",
        )
        analytics_page = st.Page(
            render_analytics_page,
            title="Career Analytics",
            icon=":material/analytics:",
            url_path="analytics",
        )
        coach_page = st.Page(
            render_coach_page,
            title="AI Career Coach",
            icon=":material/smart_toy:",
            url_path="ai-coach",
        )
        interview_page = st.Page(
            render_interview_page,
            title="Interview Preparation",
            icon=":material/record_voice_over:",
            url_path="interview-prep",
        )
        jobs_page = st.Page(
            render_jobs_page,
            title="Jobs",
            icon=":material/work_outline:",
            url_path="job-search",
        )
        internships_page = st.Page(
            render_internships_page,
            title="Internships",
            icon=":material/school:",
            url_path="internship-finder",
        )
        saved_jobs_page = st.Page(
            render_saved_jobs_page,
            title="Saved Jobs & Applications",
            icon=":material/bookmark_added:",
            url_path="saved-jobs",
        )
        settings_page = st.Page(
            render_settings_privacy_page,
            title="Settings & Privacy",
            icon=":material/manage_accounts:",
            url_path="settings",
        )
        explorer_page = st.Page(
            render_explorer_page,
            title="Data Explorer",
            icon=":material/database_search:",
            url_path="data-explorer",
        )
        docs_page = st.Page(
            render_docs_page,
            title="Documentation",
            icon=":material/menu_book:",
            url_path="documentation",
        )

        sections: dict[str, list[st.Page]] = {
            "Career Workspace": [
                dashboard_page,
                resume_page,
                rec_page,
                roadmap_page,
                analytics_page,
                coach_page,
                interview_page,
            ],
            "Opportunities": [jobs_page, internships_page, saved_jobs_page],
            "Account": [settings_page],
            "Resources": [explorer_page, docs_page],
        }
        st.session_state["_cl_nav_pages"] = {
            "dashboard": dashboard_page,
            "resume": resume_page,
            "recommendations": rec_page,
            "roadmap": roadmap_page,
            "analytics": analytics_page,
            "coach": coach_page,
            "interview": interview_page,
            "jobs": jobs_page,
            "internships": internships_page,
            "saved_jobs": saved_jobs_page,
            "settings": settings_page,
            "explorer": explorer_page,
            "docs": docs_page,
        }
        nav = st.navigation(sections, expanded=True)
        render_sidebar_footer(settings, user, dataset)

    if user is not None and not showing_onboarding:
        if st.session_state.pop("_cl_post_login_reveal", False):
            st.session_state["_cl_dash_boot_done"] = True
            render_post_login_brand_reveal()
        elif not st.session_state.get("_cl_dash_boot_done"):
            st.session_state["_cl_dash_boot_done"] = True
            if not st.session_state.get("_cl_seen_auth_splash"):
                render_dashboard_boot_splash()
        bell_slot = render_workspace_topbar(
            settings,
            user,
            pending_approval_count=admin_pending_count,
            defer_user_notifications=True,
        )
        mount_authenticated_motion_and_fab(user)
        if perf_on:
            set_perf_page(getattr(nav, "url_path", None) or getattr(nav, "title", None))
            t_render = time.perf_counter()
            nav.run()
            record_perf_ms("render_ms", (time.perf_counter() - t_render) * 1000.0)
            t_notifs = time.perf_counter()
            populate_topbar_notifications(bell_slot, settings, user)
            record_perf_ms("notifs_ms", (time.perf_counter() - t_notifs) * 1000.0)
        else:
            nav.run()
            populate_topbar_notifications(bell_slot, settings, user)
    else:
        clear_authenticated_motion_chrome()
        if perf_on:
            set_perf_page(getattr(nav, "url_path", None) or getattr(nav, "title", None))
            t_render = time.perf_counter()
            nav.run()
            record_perf_ms("render_ms", (time.perf_counter() - t_render) * 1000.0)
        else:
            nav.run()


if __name__ == "__main__":
    main()
