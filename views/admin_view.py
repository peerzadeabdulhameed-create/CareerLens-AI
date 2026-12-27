"""Modules 5, 8, 9, 10 & Data Ops: Admin Dashboard, Jobs, AI Monitor & Analytics."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from careerlens.analytics.charts import build_admin_bar_figure, build_admin_donut_figure
from careerlens.constants import INDIAN_IT_HUBS
from careerlens.data_pipeline.ingestor import (
    DatasetIngestionError,
    activate_dataset_version,
    list_dataset_versions,
)
from careerlens.db.admin_ops import (
    get_admin_analytics_payload,
    get_ai_and_system_monitoring,
    get_extended_admin_dashboard,
    get_job_feed_admin_details,
    list_companies_directory_admin,
    list_user_approval_history,
    list_vacancies_admin,
    moderate_vacancy_admin,
)
from careerlens.nlp.ai_coach import verify_gemini_connection
from careerlens.providers.base import JobSearchQuery
from careerlens.providers.manager import (
    JobSearchManager,
    clear_vacancy_cache,
    get_api_usage_summary,
    get_vacancy_analytics_summary,
    list_flagged_internships_for_admin,
)
from careerlens.security.audit import list_audit_events, record_audit_event
from careerlens.security.backup import (
    BackupVerificationError,
    create_verified_backup,
    list_backup_history,
    restore_database_from_backup,
    verify_backup_file,
)
from careerlens.ui.components import (
    KpiCardSpec,
    build_skeleton_cards_html,
    esc,
    render_hero,
    render_kpi_grid,
    render_lazy_tabs,
    wifi_loading_overlay,
)
from careerlens.ui.runtime import (
    clear_taxonomy_caches,
    consume_flash_message,
    get_db_target,
    get_runtime_settings,
    require_page_access,
    set_flash_message,
)


def _clear_taxonomy_caches() -> None:
    clear_taxonomy_caches()


def render_admin_dashboard_page() -> None:
    """Render Module 5 Administrator Dashboard (strictly admin-only, real DB metrics)."""
    settings = get_runtime_settings()
    admin = require_page_access(
        get_db_target(settings),
        allowed_roles=("admin",),
        resource="ui:admin_dashboard",
    )
    if admin is None:
        return

    flash = consume_flash_message()
    if flash:
        st.success(flash)

    render_hero(
        title="Administrator Dashboard & Audit Telemetry",
        subtitle=(
            "Monitor real registered user metrics, pending approvals & vacancy moderation, "
            "verified companies, live jobs/internships, AI status, DB health, and audit activity."
        ),
        badge_text="Module 5 · Restricted Admin Control Center",
    )

    skel = st.empty()
    skel.markdown(build_skeleton_cards_html(4), unsafe_allow_html=True)
    stats = get_extended_admin_dashboard(get_db_target(settings), settings, actor=admin)
    analytics = get_admin_analytics_payload(get_db_target(settings), actor=admin)
    skel.empty()

    latest_bk = stats.get("latest_backup")
    bk_label = str(latest_bk["backup_filename"]) if latest_bk else "No snapshot yet"
    db_ok = (
        bool(stats.get("is_postgres")) or stats["sqlite_integrity"] == "ok"
    ) and stats["fk_violations"] == 0
    total_pending = int(stats["pending_users"]) + int(stats.get("pending_vacancy_reviews", 0))

    render_kpi_grid(
        [
            KpiCardSpec(
                label="Total Users",
                value=f"{stats['total_users']} ({stats['approved_users']} approved)",
                note=(
                    f"Active ({stats['active_window_days']}d): {stats['active_users']} · "
                    f"Admins: {stats['admin_users']} · Resumes: {stats['resumes_count']}"
                ),
                tone="cyan",
                icon="users",
            ),
            KpiCardSpec(
                label="Pending Reviews",
                value=str(total_pending),
                note=(
                    f"Accounts: {stats['pending_users']} · "
                    f"Listings: {stats.get('pending_vacancy_reviews', 0)} "
                    f"(Fee-blocked: {stats.get('blocked_fee_count', 0)})"
                ),
                tone="amber" if total_pending > 0 else "emerald",
                icon="clock",
            ),
            KpiCardSpec(
                label="Companies & Listings",
                value=f"{stats.get('distinct_companies_count', 0)} live",
                note=(
                    f"Verified dir: {stats.get('verified_employers_count', 0)} · "
                    f"Jobs: {stats.get('active_jobs_count', 0)} · "
                    f"Internships: {stats.get('active_internships_count', 0)}"
                ),
                tone="emerald",
                icon="briefcase",
            ),
            KpiCardSpec(
                label="System Health",
                value="ONLINE" if db_ok else "CHECK",
                note=(
                    f"{stats.get('db_backend_label', 'SQLite WAL')} · "
                    f"Roles: {stats['active_occupations_count']} · Backup: {bk_label}"
                ),
                tone="emerald" if db_ok else "amber",
                icon="shield",
            ),
        ]
    )

    c_reg, c_dist = st.columns([1.45, 1.0], gap="medium")
    with c_reg:
        st.markdown(
            '<div class="cl-card" style="padding-bottom:0.35rem;">'
            '<div class="cl-card-header"><h3 class="cl-card-title">User Registrations</h3>'
            f'<span class="cl-badge cl-badge-cyan">'
            f"Last {stats['active_window_days']} Days</span></div></div>",
            unsafe_allow_html=True,
        )
        reg_rows = analytics.get("registrations_by_date") or []
        if reg_rows:
            fig_reg = go.Figure(
                data=[
                    go.Scatter(
                        x=[r["date"] for r in reg_rows],
                        y=[r["count"] for r in reg_rows],
                        mode="lines+markers",
                        line=dict(color="#7C3AED", width=3, shape="spline"),
                        marker=dict(
                            size=7, color="#FFFFFF", line=dict(color="#7C3AED", width=2)
                        ),
                        fill="tozeroy",
                        fillcolor="rgba(124, 58, 237, 0.14)",
                    )
                ]
            )
            fig_reg.update_layout(
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="#FAF8FF",
                font=dict(color="#17143D", size=11),
                margin=dict(l=34, r=14, t=16, b=28),
                height=225,
                xaxis=dict(type="category", showgrid=False),
                yaxis=dict(gridcolor="#E5E0F3", title="Accounts"),
            )
            st.plotly_chart(fig_reg, use_container_width=True)
        else:
            st.info("Insufficient registration records to plot daily signup trends.")

    with c_dist:
        st.markdown(
            '<div class="cl-card" style="padding-bottom:0.35rem;">'
            '<div class="cl-card-header"><h3 class="cl-card-title">User Distribution</h3>'
            f'<span class="cl-badge cl-badge-ref">'
            f"{stats['total_users']} accounts</span></div></div>",
            unsafe_allow_html=True,
        )
        fig_dist = build_admin_donut_figure(
            analytics.get("approval_status_counts") or [],
            label_key="status",
            value_key="count",
            title="",
        )
        if fig_dist is not None:
            fig_dist.update_layout(height=225, margin=dict(l=10, r=10, t=10, b=10))
            st.plotly_chart(fig_dist, use_container_width=True)
        else:
            st.info("No user distribution records present yet.")

    c_app, c_sys = st.columns([1.45, 1.0], gap="medium")
    with c_app:
        st.markdown("**Recent Approvals**")
        app_hist = stats.get("recent_approval_history")
        if app_hist is None:
            app_hist = list_user_approval_history(get_db_target(settings), actor=admin, limit=5)
        if not app_hist:
            st.info("No approval decisions logged yet.")
        else:
            st.dataframe(pd.DataFrame(app_hist), use_container_width=True, hide_index=True)

    with c_sys:
        db_ok = (
            bool(stats.get("is_postgres")) or stats["sqlite_integrity"] == "ok"
        ) and stats["fk_violations"] == 0
        db_label = str(stats.get("db_backend_label") or "SQLite WAL")
        ai_lbl = "Configured" if stats["ai_configured"] else "Unconfigured"
        ai_cls = "cl-badge-emerald" if stats["ai_configured"] else "cl-badge-amber"
        db_cls = "cl-badge-emerald" if db_ok else "cl-badge-red"
        last_sync = str(stats.get("last_job_sync") or "Never synced")
        feed_lbl = f"{stats['active_vacancies_count']} cached ({stats['api_errors_total']} errs)"
        st.markdown(
            '<div class="cl-card">'
            '<div class="cl-card-header"><h3 class="cl-card-title">System Status</h3></div>'
            f'<div class="cl-match-row"><span>Database ({esc(db_label)})</span>'
            f'<span class="cl-badge {db_cls}">{"Online" if db_ok else "Check"}</span></div>'
            '<div class="cl-match-row"><span>AI Service</span>'
            f'<span class="cl-badge {ai_cls}">{esc(ai_lbl)}</span></div>'
            '<div class="cl-match-row"><span>Job Feed Cache</span>'
            f'<span class="cl-badge cl-badge-cyan">{esc(feed_lbl)}</span></div>'
            '<div class="cl-match-row"><span>Last Feed Sync</span>'
            f'<span class="cl-badge cl-badge-ref">{esc(last_sync[:19])}</span></div>'
            '<div class="cl-match-row"><span>File Storage</span>'
            '<span class="cl-badge cl-badge-emerald">Online</span></div>'
            "</div>",
            unsafe_allow_html=True,
        )

    active_tab = render_lazy_tabs(
        ["Recent Admin Activities", "Provider API Telemetry", "Security Audit Log"],
        key="cl_admin_dash_active_tab",
        label="Dashboard Telemetry Section",
    )

    if active_tab == "Recent Admin Activities":
        recent = stats.get("recent_admin_actions") or []
        if not recent:
            st.info("No recent administrative events recorded yet.")
        else:
            st.dataframe(pd.DataFrame(recent), use_container_width=True, hide_index=True)

    elif active_tab == "Provider API Telemetry":
        usage = get_api_usage_summary(get_db_target(settings))
        if not usage:
            st.info("No external provider calls have been recorded yet.")
        else:
            st.dataframe(pd.DataFrame(usage), use_container_width=True, hide_index=True)

    elif active_tab == "Security Audit Log":
        c1, c2 = st.columns([2, 1])
        with c1:
            status_opt = st.selectbox(
                "Filter Audit Status",
                options=["All", "success", "failure", "denied"],
                key="cl_admin_audit_status",
            )
        with c2:
            limit_opt = int(
                st.selectbox("Max Rows", options=[50, 100, 250], index=0, key="cl_admin_audit_lim")
            )
        events = list_audit_events(
            get_db_target(settings),
            actor=admin,
            limit=limit_opt,
            status_filter=None if status_opt == "All" else status_opt,  # type: ignore[arg-type]
        )
        if not events:
            st.info("No audit records match the selected filter.")
        else:
            st.dataframe(pd.DataFrame(events), use_container_width=True, hide_index=True)


def _render_admin_vacancy_moderation_panel(
    db_target: object,
    *,
    admin: object,
    employment_type: str,
    key_prefix: str,
    heading: str,
) -> None:
    """Shared search, filter, pagination & audited moderation table for Jobs/Internships."""
    st.subheader(heading)
    c1, c2, c3, c4 = st.columns([2.0, 1.1, 1.0, 0.8])
    with c1:
        v_q = st.text_input(
            "Search Title, Company, or City",
            key=f"{key_prefix}_q",
            placeholder="e.g. Python, Amazon, Bengaluru",
        )
    with c2:
        v_safety = st.selectbox(
            "Safety Status",
            options=[
                "All",
                "needs_review",
                "verified_official",
                "no_fee_unverified_portal",
                "pending_admin_review",
                "blocked_fee_required",
            ],
            key=f"{key_prefix}_safety",
        )
    with c3:
        v_prov = st.selectbox(
            "Provider",
            options=[
                "All",
                "company_feeds",
                "greenhouse",
                "lever",
                "ashby",
                "unstop",
                "jobsforce",
                "remotive",
                "adzuna",
                "jooble",
            ],
            key=f"{key_prefix}_prov",
        )
    with c4:
        v_active = st.checkbox("Active Only", value=False, key=f"{key_prefix}_act")

    pc1, pc2 = st.columns([1, 2])
    with pc1:
        page_size = int(
            st.selectbox("Rows per Page", options=[10, 25, 50], index=1, key=f"{key_prefix}_ps")
        )
    page_num_key = f"{key_prefix}_page"
    cur_page = max(1, int(st.session_state.get(page_num_key, 1) or 1))
    res = list_vacancies_admin(
        db_target,  # type: ignore[arg-type]
        actor=admin,  # type: ignore[arg-type]
        search_query=v_q,
        employment_type=employment_type,
        safety_status=v_safety,
        provider_filter=v_prov,
        active_only=v_active,
        limit=page_size,
        offset=(cur_page - 1) * page_size,
    )
    total = int(res["total"])
    total_pages = max(1, (total + page_size - 1) // page_size)
    if cur_page > total_pages:
        cur_page = total_pages
        st.session_state[page_num_key] = cur_page
        res = list_vacancies_admin(
            db_target,  # type: ignore[arg-type]
            actor=admin,  # type: ignore[arg-type]
            search_query=v_q,
            employment_type=employment_type,
            safety_status=v_safety,
            provider_filter=v_prov,
            active_only=v_active,
            limit=page_size,
            offset=(cur_page - 1) * page_size,
        )

    with pc2:
        st.caption(f"Showing page {cur_page} of {total_pages} ({total} total record(s))")
        pb1, pb2 = st.columns(2)
        with pb1:
            if st.button(
                "Previous",
                disabled=cur_page <= 1,
                key=f"{key_prefix}_prev",
                use_container_width=True,
            ):
                st.session_state[page_num_key] = cur_page - 1
                st.rerun()
        with pb2:
            if st.button(
                "Next",
                disabled=cur_page >= total_pages,
                key=f"{key_prefix}_next",
                use_container_width=True,
            ):
                st.session_state[page_num_key] = cur_page + 1
                st.rerun()

    rows = res["rows"]
    if not rows:
        st.info("No listings match your active filters.")
        return

    df_rows = [
        {
            "ID": r["id"],
            "Title": r["title"],
            "Company": r["company_name"],
            "Location": r["city"] or r["location_raw"],
            "Provider": r["provider_name"],
            "Safety": r["safety_status"],
            "Fee": r["fee_status"],
            "Active": bool(r["is_active"]),
            "Availability": r["availability_status"],
            "Fetched": str(r.get("fetched_at") or "")[:19],
        }
        for r in rows
    ]
    st.dataframe(pd.DataFrame(df_rows), use_container_width=True, hide_index=True)

    st.markdown("**Moderate Selected Listing (Audited)**")
    row_map = {int(r["id"]): r for r in rows}
    sel_vid = st.selectbox(
        "Target Listing",
        options=list(row_map.keys()),
        format_func=lambda vid: (
            f"#{vid} · {row_map[vid]['title'][:52]} — {row_map[vid]['company_name']} "
            f"[{row_map[vid]['safety_status']}]"
        ),
        key=f"{key_prefix}_mod_sel",
    )
    m1, m2, m3 = st.columns([1.2, 2.0, 1.0], vertical_alignment="bottom")
    with m1:
        mod_action = st.selectbox(
            "Action",
            options=["verify", "flag", "block_fee", "archive", "restore"],
            format_func=lambda a: {
                "verify": "Verify Official (No Fee)",
                "flag": "Flag for Admin Review",
                "block_fee": "Block (Fee Required)",
                "archive": "Archive / Withdraw",
                "restore": "Restore Active",
            }[a],
            key=f"{key_prefix}_mod_act",
        )
    with m2:
        mod_reason = st.text_input(
            "Audit Reason",
            placeholder="Reason recorded in security audit log",
            key=f"{key_prefix}_mod_reason",
        )
    with m3:
        mod_confirm = st.checkbox("Confirm action", value=False, key=f"{key_prefix}_mod_confirm")

    if st.button(
        "Apply Listing Moderation",
        type="primary",
        disabled=not mod_confirm,
        key=f"{key_prefix}_mod_apply",
    ):
        try:
            moderate_vacancy_admin(
                db_target,  # type: ignore[arg-type]
                actor=admin,  # type: ignore[arg-type]
                vacancy_id=sel_vid,
                action=mod_action,  # type: ignore[arg-type]
                reason=mod_reason,
            )
        except (ValueError, KeyError) as exc:
            st.error(str(exc))
        else:
            set_flash_message(f"Updated listing #{sel_vid} with action '{mod_action}'.")
            st.rerun()


def render_admin_jobs_page() -> None:
    """Render Module 8 IT Sector Data Hub: Feeds, Verified Companies, Jobs & Internships."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    admin = require_page_access(
        db_target,
        allowed_roles=("admin",),
        resource="ui:admin_jobs",
    )
    if admin is None:
        return

    flash = consume_flash_message()
    if flash:
        st.success(flash)

    render_hero(
        title="IT Sector Data Hub · Feeds, Companies, Jobs & Internships",
        subtitle=(
            "Inspect configured Indian IT providers without exposing secrets, browse verified "
            "employers with live DB counts, moderate jobs & internships, and manage cache."
        ),
        badge_text="Module 8 · Genuine Feed & Moderation Operations",
    )

    hub_tab = render_lazy_tabs(
        ["Providers & Feed Sync", "Companies Directory", "Jobs", "Internships"],
        key="cl_admin_jobs_hub_tab",
        label="IT Sector Data Hub Section",
    )

    if hub_tab == "Providers & Feed Sync":
        skel = st.empty()
        skel.markdown(build_skeleton_cards_html(3), unsafe_allow_html=True)
        rep = get_job_feed_admin_details(db_target, settings, actor=admin)
        skel.empty()

        c1, c2 = st.columns([1.2, 1], gap="large")
        with c1:
            st.subheader("Provider Configuration Status (Secrets Redacted)")
            st.dataframe(
                pd.DataFrame(rep["provider_status"]), use_container_width=True, hide_index=True
            )
        with c2:
            st.subheader("Per-Provider Sync & Cache Metrics")
            if rep["by_provider"]:
                st.dataframe(
                    pd.DataFrame(rep["by_provider"]), use_container_width=True, hide_index=True
                )
            else:
                st.info("No cached external vacancies stored yet.")
            st.caption(f"Duplicate dedup_hash clusters: {rep['duplicate_hash_clusters']}")

        st.subheader("Manual Job Feed Refresh (Genuine Providers Only)")
        with st.form("cl_adm_job_refresh_form"):
            jc1, jc2, jc3, jc4 = st.columns([1.2, 1.4, 1.2, 0.8], vertical_alignment="bottom")
            with jc1:
                p_mode = st.selectbox(
                    "Provider",
                    options=[
                        "auto",
                        "internships_india",
                        "all_public_india",
                        "company_feeds",
                        "unstop",
                        "ashby",
                        "jobsforce",
                        "greenhouse",
                        "lever",
                        "remotive",
                        "adzuna",
                        "jooble",
                    ],
                    key="cl_adm_jr_prov",
                )
            with jc2:
                kw = st.text_input("Keywords", value="python", key="cl_adm_jr_kw")
            with jc3:
                city = st.selectbox(
                    "Hub", options=["All India", *INDIAN_IT_HUBS], key="cl_adm_jr_city"
                )
            with jc4:
                adm_bypass = st.checkbox("Bypass Cache", value=True, key="cl_adm_jr_bypass")
            if st.form_submit_button("Refresh Job Feed Now", type="primary"):
                mgr = JobSearchManager(settings)
                outcome = mgr.search_jobs(
                    db_target,
                    JobSearchQuery(
                        keywords=kw.strip(),
                        location="" if city == "All India" else city,
                        results_per_page=15,
                    ),
                    provider_mode=p_mode,  # type: ignore[arg-type]
                    bypass_cache=adm_bypass,
                )
                st.info(f"Refresh status: {outcome.status} — {outcome.status_message}")

        c_ex1, c_ex2 = st.columns(2)
        with c_ex1:
            if st.button("Purge Expired Listings", use_container_width=True, key="cl_adm_jf_exp"):
                removed = clear_vacancy_cache(db_target, expired_only=True)
                st.success(f"Purged {removed} expired vacancy record(s).")
        with c_ex2:
            if st.button(
                "Clear All Cached Listings", use_container_width=True, key="cl_adm_jf_clr"
            ):
                removed = clear_vacancy_cache(db_target, expired_only=False)
                st.success(f"Cleared {removed} cached vacancy record(s).")

        if rep["failed_requests"]:
            st.subheader("Recent Failed Provider Requests")
            st.dataframe(
                pd.DataFrame(rep["failed_requests"]), use_container_width=True, hide_index=True
            )

        flagged = list_flagged_internships_for_admin(db_target)
        st.subheader("Held / Flagged Internships Pending Safety Review")
        if flagged:
            f_rows = [
                {
                    "Title": v.title,
                    "Company": v.company_name,
                    "Provider": v.provider_name,
                    "Safety Status": v.safety_status,
                    "Fee Status": v.fee_status,
                    "Flags": ", ".join(v.safety_flags),
                    "Source URL": v.apply_url or v.redirect_url,
                }
                for v in flagged
            ]
            st.dataframe(pd.DataFrame(f_rows), use_container_width=True, hide_index=True)
        else:
            st.caption("No internships are currently flagged for registration/training fee review.")

    elif hub_tab == "Companies Directory":
        st.subheader("Verified IT Employers & Live DB Coverage")
        c1, c2, c3, c4 = st.columns([2.0, 1.2, 1.1, 0.8])
        with c1:
            cq = st.text_input("Search Company or Hub", key="cl_adm_comp_q")
        with c2:
            ccat = st.selectbox(
                "Category",
                options=[
                    "All",
                    "Global Tech",
                    "Indian IT Services",
                    "Product & Fintech",
                    "Cloud & Security",
                    "External Feed (Unverified)",
                ],
                key="cl_adm_comp_cat",
            )
        with c3:
            cver = st.selectbox(
                "Verification",
                options=["All", "Verified", "Unverified (DB Only)"],
                key="cl_adm_comp_ver",
            )
        with c4:
            cps = int(
                st.selectbox("Page Size", options=[10, 25, 50], index=1, key="cl_adm_comp_ps")
            )
        cpage_key = "cl_adm_comp_page"
        cpage = max(1, int(st.session_state.get(cpage_key, 1) or 1))
        comp_res = list_companies_directory_admin(
            db_target,
            actor=admin,
            search_query=cq,
            category_filter=ccat,
            verified_filter=cver,
            limit=cps,
            offset=(cpage - 1) * cps,
        )
        ctotal = int(comp_res["total"])
        ctotal_pages = max(1, (ctotal + cps - 1) // cps)
        if cpage > ctotal_pages:
            cpage = ctotal_pages
            st.session_state[cpage_key] = cpage
            comp_res = list_companies_directory_admin(
                db_target,
                actor=admin,
                search_query=cq,
                category_filter=ccat,
                verified_filter=cver,
                limit=cps,
                offset=(cpage - 1) * cps,
            )
        st.caption(
            f"Verified directory: {comp_res['verified_total']} · "
            f"DB-only unverified: {comp_res['unverified_db_total']} · "
            f"Page {cpage} of {ctotal_pages} ({ctotal} matching)"
        )
        if comp_res["rows"]:
            st.dataframe(
                pd.DataFrame(comp_res["rows"]),
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.info("No companies match the current filter.")
        bp1, bp2 = st.columns(2)
        with bp1:
            if st.button("Previous", disabled=cpage <= 1, key="cl_adm_comp_prev"):
                st.session_state[cpage_key] = cpage - 1
                st.rerun()
        with bp2:
            if st.button("Next", disabled=cpage >= ctotal_pages, key="cl_adm_comp_next"):
                st.session_state[cpage_key] = cpage + 1
                st.rerun()

    elif hub_tab == "Jobs":
        _render_admin_vacancy_moderation_panel(
            db_target,
            admin=admin,
            employment_type="job",
            key_prefix="cl_adm_jobs_tbl",
            heading="IT Job Listings (Non-Internship)",
        )

    elif hub_tab == "Internships":
        _render_admin_vacancy_moderation_panel(
            db_target,
            admin=admin,
            employment_type="internship",
            key_prefix="cl_adm_intern_tbl",
            heading="IT Internship Listings & Fee-Safety Moderation",
        )


def render_admin_monitoring_page() -> None:
    """Render Module 9 AI & System Health Monitoring (privacy-safe sanitized logs)."""
    settings = get_runtime_settings()
    admin = require_page_access(
        get_db_target(settings),
        allowed_roles=("admin",),
        resource="ui:admin_monitoring",
    )
    if admin is None:
        return

    render_hero(
        title="AI Service & System Health Monitoring",
        subtitle=(
            "Monitor Gemini AI readiness, aggregate coach usage counts (never private messages), "
            "API latencies, SQLite integrity, storage footprint, and sanitized errors."
        ),
        badge_text="Module 9 · Privacy-Safe Telemetry",
    )

    mon = get_ai_and_system_monitoring(get_db_target(settings), settings, actor=admin)
    db_mb = mon["db_size_bytes"] / (1024 * 1024)
    up_mb = mon["uploads_size_bytes"] / (1024 * 1024)
    bk_mb = mon["backups_size_bytes"] / (1024 * 1024)

    ai_connected = bool(mon.get("ai_connected"))
    if ai_connected:
        conn_label = "Gemini Connected"
        conn_tone = "emerald"
    elif not mon["ai_configured"]:
        conn_label = "Unconfigured"
        conn_tone = "amber"
    else:
        conn_label = f"Not Verified ({mon.get('ai_status') or 'pending'})"
        conn_tone = "amber"

    last_lat = mon.get("ai_last_latency_ms")
    lat_display = f"{last_lat} ms" if last_lat is not None else f"{mon['ai_avg_latency_ms']} ms"

    render_kpi_grid(
        [
            KpiCardSpec(
                label="AI Provider & Status",
                value=conn_label,
                note=f"{mon['ai_provider']} · Model: {mon['ai_model']}",
                tone=conn_tone,
                icon="shield",
            ),
            KpiCardSpec(
                label="Gemini Usage & Quota",
                value=f"{mon['ai_total_requests']} calls",
                note=(
                    f"Coach Replies: {mon['coach_gemini_replies']}/{mon['coach_replies_total']} · "
                    f"Quota/Rate Errors: {mon['ai_quota_errors']}"
                ),
                tone="amber" if mon["ai_failed_requests"] > 0 else "cyan",
                icon="activity",
            ),
            KpiCardSpec(
                label="Gemini API Latency",
                value=lat_display,
                note=(
                    f"Last OK: {mon['ai_last_verified_at'] or 'Not verified yet'} · "
                    f"Failed: {mon['ai_failed_requests']}"
                ),
                tone="emerald" if ai_connected else "default",
                icon="clock",
            ),
            KpiCardSpec(
                label="SQLite & Storage",
                value=f"{db_mb:.2f} MB",
                note=(
                    f"Integrity: {mon['sqlite_integrity']} · Uploads: {up_mb:.2f} MB · "
                    f"Backups: {bk_mb:.2f} MB"
                ),
                tone="emerald"
                if mon["sqlite_integrity"] == "ok" and mon["fk_violations"] == 0
                else "amber",
                icon="layers",
            ),
        ]
    )

    st.subheader("Gemini AI Provider Controls (Admin Only)")
    c_cfg, c_btn = st.columns([2.2, 1.0], gap="medium", vertical_alignment="bottom")
    with c_cfg:
        key_state_html = (
            "Configured (Secret Redacted &mdash; Never Exposed)"
            if mon["ai_configured"]
            else "Missing (<code>GEMINI_API_KEY</code> not set)"
        )
        st.markdown(
            '<div class="cl-card" style="padding:0.9rem 1.05rem;">'
            '<div class="cl-card-header"><h3 class="cl-card-title">Active AI Configuration</h3>'
            f'<span class="cl-badge {"cl-badge-emerald" if ai_connected else "cl-badge-amber"}">'
            f"{esc(conn_label)}</span></div>"
            f'<div class="cl-kpi-note"><strong>Provider:</strong> {esc(mon["ai_provider"])}</div>'
            f'<div class="cl-kpi-note"><strong>Configured Model:</strong> '
            f"<code>{esc(mon['ai_model'])}</code></div>"
            f'<div class="cl-kpi-note"><strong>API Key:</strong> {key_state_html}</div>'
            f'<div class="cl-kpi-note"><strong>Last Successful Request:</strong> '
            f"{esc(mon['ai_last_verified_at'] or 'None recorded yet')}</div>"
            "</div>",
            unsafe_allow_html=True,
        )
    with c_btn:
        if st.button(
            "Test Gemini Connection",
            type="primary",
            use_container_width=True,
            key="cl_admin_test_gemini_btn",
        ):
            with wifi_loading_overlay():
                vres = verify_gemini_connection(settings, db_path=get_db_target(settings))
            record_audit_event(
                get_db_target(settings),
                user_id=admin.id,
                actor_username=admin.username,
                action="admin_test_gemini",
                resource_type="ai_provider",
                resource_id=vres.configured_model,
                status="success" if vres.connected else "failure",
                details={
                    "status": vres.status,
                    "http_status": vres.http_status,
                    "latency_ms": vres.latency_ms,
                },
            )
            st.session_state["cl_admin_gemini_test_result"] = vres.model_dump()
            st.rerun()

    if test_res := st.session_state.pop("cl_admin_gemini_test_result", None):
        if test_res.get("connected"):
            st.success(str(test_res["message"]))
            avail = test_res.get("available_models") or []
            if avail:
                st.caption(f"Verified account models: {', '.join(avail[:8])}")
        else:
            st.error(str(test_res["message"]))
            avail = test_res.get("available_models") or []
            if avail:
                st.info(f"Supported account models detected: {', '.join(avail[:8])}")

    with st.expander("Owner Setup Instructions (Secure Environment Configuration)"):
        st.markdown(
            "Configure `GEMINI_API_KEY` and `GEMINI_MODEL` only in your server environment, "
            "local `.env`, or `.streamlit/secrets.toml` (never ask end users for keys and "
            "never commit `.env` to Git):"
        )
        st.code(
            "GEMINI_API_KEY=YOUR_API_KEY\nGEMINI_MODEL=gemini-2.5-flash\n",
            language="dotenv",
        )

    if mon["gemini_error_logs"]:
        st.subheader("Recent Gemini Rate-Limit & Provider Errors (Sanitized)")
        st.dataframe(
            pd.DataFrame(mon["gemini_error_logs"]),
            use_container_width=True,
            hide_index=True,
        )

    st.subheader("Sanitized System Security & Failure Events")
    if not mon["sanitized_error_events"]:
        st.success("Zero system failure or denied security events logged.")
    else:
        st.dataframe(
            pd.DataFrame(mon["sanitized_error_events"]),
            use_container_width=True,
            hide_index=True,
        )


def render_admin_analytics_page() -> None:
    """Render Module 10 Admin Interactive Analytics across real aggregated database data."""
    settings = get_runtime_settings()
    admin = require_page_access(
        get_db_target(settings),
        allowed_roles=("admin",),
        resource="ui:admin_analytics",
    )
    if admin is None:
        return

    render_hero(
        title="Platform Administration Analytics",
        subtitle=(
            "Inspect real-time aggregated platform adoption trends across user approvals, "
            "jobs vs internships, provider reliability, career domains, and skill gaps."
        ),
        badge_text="Module 10 · Aggregate Platform Intelligence",
    )

    win_labels: dict[str, int | None] = {
        "All Time": None,
        "Last 7 Days": 7,
        "Last 30 Days": 30,
        "Last 90 Days": 90,
    }
    fc1, fc2 = st.columns([1.4, 1.0], vertical_alignment="bottom")
    with fc1:
        sel_win_lbl = st.selectbox(
            "Analytics Time Window",
            options=list(win_labels.keys()),
            index=0,
            key="cl_admin_analytics_window",
        )
    days_window = win_labels[sel_win_lbl]

    skel = st.empty()
    skel.markdown(build_skeleton_cards_html(4), unsafe_allow_html=True)
    data = get_admin_analytics_payload(
        get_db_target(settings), actor=admin, days_window=days_window
    )
    skel.empty()

    # Safe PII-free aggregate CSV export
    agg_rows: list[dict[str, object]] = []
    for key_name, lbl_field in (
        ("registrations_by_date", "date"),
        ("approval_status_counts", "status"),
        ("domain_preferences", "domain"),
        ("top_missing_skills", "skill"),
        ("resume_usage", "status"),
        ("roadmap_adoption", "status"),
        ("job_search_usage", "provider"),
        ("vacancy_split", "type"),
    ):
        for item in data.get(key_name) or []:
            agg_rows.append(
                {
                    "section": key_name,
                    "label": item.get(lbl_field, ""),
                    "metric": "count",
                    "value": item.get("count", 0),
                }
            )
    for item in data.get("provider_reliability") or []:
        agg_rows.append(
            {
                "section": "provider_reliability",
                "label": item["provider"],
                "metric": "failure_rate_pct",
                "value": item["failure_rate_pct"],
            }
        )
    for item in data.get("approval_trends") or []:
        agg_rows.append(
            {
                "section": "approval_trends",
                "label": f"{item['date']}:{item['status']}",
                "metric": "count",
                "value": item["count"],
            }
        )
    csv_buf = pd.DataFrame(
        agg_rows or [{"section": "empty", "label": "none", "metric": "count", "value": 0}]
    ).to_csv(index=False)
    with fc2:
        st.download_button(
            "Export Aggregate Report (CSV, No PII)",
            data=csv_buf.encode("utf-8"),
            file_name="careerlens_admin_aggregate_analytics.csv",
            mime="text/csv",
            use_container_width=True,
            key="cl_admin_analytics_csv_dl",
        )

    c1, c2 = st.columns(2, gap="large")
    with c1:
        fig_reg = build_admin_bar_figure(
            data["registrations_by_date"],
            label_key="date",
            value_key="count",
            title="User Registrations by Date",
            xaxis_title="Registration Date (UTC)",
            yaxis_title="Accounts",
        )
        if fig_reg is not None:
            st.plotly_chart(fig_reg, use_container_width=True)
        else:
            st.info("Insufficient user registration data to chart daily trends.")
    with c2:
        fig_app = build_admin_donut_figure(
            data["approval_status_counts"],
            label_key="status",
            value_key="count",
            title="Account Approval Status Distribution",
        )
        if fig_app is not None:
            st.plotly_chart(fig_app, use_container_width=True)
        else:
            st.info("No user accounts present yet.")

    c3, c4 = st.columns(2, gap="large")
    with c3:
        fig_dom = build_admin_bar_figure(
            data["domain_preferences"],
            label_key="domain",
            value_key="count",
            title="Candidate Preferred IT Domains",
            xaxis_title="India IT Category",
            yaxis_title="Users",
            color="#2563EB",
        )
        if fig_dom is not None:
            st.plotly_chart(fig_dom, use_container_width=True)
        else:
            st.info("No career profile domain preferences saved by candidates yet.")
    with c4:
        fig_gap = build_admin_bar_figure(
            data["top_missing_skills"],
            label_key="skill",
            value_key="count",
            title="Top Aggregate Missing Essential Skills",
            xaxis_title="ESCO Skill",
            yaxis_title="Gap Occurrences",
            color="#D97706",
        )
        if fig_gap is not None:
            st.plotly_chart(fig_gap, use_container_width=True)
        else:
            st.info("Insufficient career recommendation data for skill-gap aggregation yet.")

    c5, c6, c7 = st.columns(3, gap="large")
    with c5:
        fig_res = build_admin_donut_figure(
            data["resume_usage"],
            label_key="status",
            value_key="count",
            title="Resume Extraction Outcomes",
        )
        if fig_res is not None:
            st.plotly_chart(fig_res, use_container_width=True)
        else:
            st.info("No resumes uploaded yet.")
    with c6:
        fig_rm = build_admin_donut_figure(
            data["roadmap_adoption"],
            label_key="status",
            value_key="count",
            title="Learning Roadmap Progress States",
        )
        if fig_rm is not None:
            st.plotly_chart(fig_rm, use_container_width=True)
        else:
            st.info("No learning roadmap milestones saved yet.")
    with c7:
        fig_job = build_admin_bar_figure(
            data["job_search_usage"],
            label_key="provider",
            value_key="count",
            title="External Job Search Calls by Provider",
            xaxis_title="Provider",
            yaxis_title="Requests",
            color="#14B8A6",
        )
        if fig_job is not None:
            st.plotly_chart(fig_job, use_container_width=True)
        else:
            st.info("No external job API searches logged yet.")

    c8, c9, c10 = st.columns(3, gap="large")
    with c8:
        fig_split = build_admin_donut_figure(
            data.get("vacancy_split") or [],
            label_key="type",
            value_key="count",
            title="Active Jobs vs Internships Split",
        )
        if fig_split is not None:
            st.plotly_chart(fig_split, use_container_width=True)
        else:
            st.info("No active cached vacancies yet.")
    with c9:
        rel_rows = data.get("provider_reliability") or []
        fig_rel = build_admin_bar_figure(
            rel_rows,
            label_key="provider",
            value_key="failure_rate_pct",
            title="Provider Failure Rate (%)",
            xaxis_title="Provider",
            yaxis_title="Failure %",
            color="#DC2626",
        )
        if fig_rel is not None:
            st.plotly_chart(fig_rel, use_container_width=True)
        else:
            st.info("No provider reliability telemetry recorded yet.")
    with c10:
        app_trends = data.get("approval_trends") or []
        if app_trends:
            app_trend_chart = [
                {"period": f"{r['date']} ({r['status']})", "count": r["count"]}
                for r in app_trends
            ]
            fig_at = build_admin_bar_figure(
                app_trend_chart,
                label_key="period",
                value_key="count",
                title="Approval Decision Trends",
                xaxis_title="Date & Decision",
                yaxis_title="Decisions",
                color="#7C3AED",
            )
            if fig_at is not None:
                st.plotly_chart(fig_at, use_container_width=True)
        else:
            st.info("No approval decisions recorded in this time window.")

    rel_rows = data.get("provider_reliability") or []
    if rel_rows:
        st.subheader("Provider Reliability Summary")
        st.dataframe(pd.DataFrame(rel_rows), use_container_width=True, hide_index=True)


def render_admin_data_management_page() -> None:
    """Render Dataset Versioning, Vacancy Cache & SQLite Backup/Restore."""
    settings = get_runtime_settings()
    admin = require_page_access(
        get_db_target(settings),
        allowed_roles=("admin",),
        resource="ui:admin_data",
    )
    if admin is None:
        return

    flash = consume_flash_message()
    if flash:
        st.success(flash)

    render_hero(
        title="Data Management, Cache & Verified Backups",
        subtitle=(
            "Activate staged India IT taxonomy bundles, manage expired external vacancy cache "
            "records, and create or restore checksum-verified SQLite snapshots."
        ),
        badge_text="Module 11 · Restricted Admin Operations",
    )

    data_tab = render_lazy_tabs(
        ["Taxonomy Dataset Versions", "Vacancy Cache Controls", "SQLite Backup & Restore"],
        key="cl_admin_data_mgmt_tab",
        label="Data Management Section",
    )

    if data_tab == "Taxonomy Dataset Versions":
        versions = list_dataset_versions(get_db_target(settings))
        if not versions:
            st.warning("No taxonomy dataset versions ingested yet.")
        else:
            rows = [
                {
                    "ID": v["id"],
                    "Dataset": v["dataset_name"],
                    "Version": v["version_tag"],
                    "Status": v["validation_status"],
                    "Records": v["record_count"],
                    "SHA-256 Prefix": str(v["checksum_sha256"])[:12],
                    "Activated At": v.get("activated_at") or "—",
                }
                for v in versions
            ]
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

            non_rejected = [v for v in versions if v["validation_status"] != "rejected"]
            if non_rejected:
                v_ids = [int(v["id"]) for v in non_rejected]
                v_labels = {
                    int(v["id"]): f"#{v['id']} · {v['dataset_name']} {v['version_tag']} "
                    f"[{v['validation_status']}]"
                    for v in non_rejected
                }
                sel_vid = st.selectbox(
                    "Select Dataset Version to Activate / Re-activate",
                    options=v_ids,
                    format_func=lambda vid: v_labels[vid],
                    key="cl_admin_ds_select",
                )
                if st.button("Activate Selected Dataset", type="primary", key="cl_admin_ds_act"):
                    try:
                        activate_dataset_version(
                            get_db_target(settings),
                            sel_vid,
                            actor_user_id=admin.id,
                            actor_username=admin.username,
                        )
                    except DatasetIngestionError as exc:
                        st.error(str(exc))
                    else:
                        _clear_taxonomy_caches()
                        set_flash_message(f"Activated dataset version #{sel_vid} cleanly.")
                        st.rerun()

    elif data_tab == "Vacancy Cache Controls":
        vac_stats = get_vacancy_analytics_summary(get_db_target(settings))
        st.metric(
            "Currently Active Cached External Vacancies",
            int(vac_stats.get("total_active_vacancies") or 0),
        )
        c1, c2 = st.columns(2)
        with c1:
            if st.button(
                "Purge Expired Vacancy Cache",
                use_container_width=True,
                key="cl_admin_purge_expired",
            ):
                removed = clear_vacancy_cache(get_db_target(settings), expired_only=True)
                st.success(f"Removed {removed} expired vacancy record(s).")
        with c2:
            if st.button(
                "Clear All Cached Vacancies",
                use_container_width=True,
                key="cl_admin_clear_all_cache",
            ):
                removed = clear_vacancy_cache(get_db_target(settings), expired_only=False)
                st.success(f"Cleared {removed} cached vacancy record(s) from SQLite.")

    elif data_tab == "SQLite Backup & Restore":
        st.subheader("Create Online Verified SQLite Backup")
        if settings.has_postgres_config:
            st.info(
                "PostgreSQL (Supabase) automated backups are managed in your Supabase project "
                "dashboard. Local SQLite snapshot creation and restore are disabled in Postgres mode."
            )
            return
        if st.button(
            "Create Verified Backup Snapshot",
            type="primary",
            key="cl_admin_create_backup_btn",
        ):
            try:
                res = create_verified_backup(
                    settings.db_path,
                    settings.backups_dir,
                    created_by_user_id=admin.id,
                    actor_username=admin.username,
                )
            except (FileNotFoundError, BackupVerificationError) as exc:
                st.error(f"Backup failed: {exc}")
            else:
                set_flash_message(
                    f"Created & verified snapshot `{res.backup_filename}` "
                    f"({res.size_bytes:,} bytes, SHA-256 `{res.sha256_hash[:12]}...`)."
                )
                st.rerun()

        backups = list_backup_history(get_db_target(settings), limit=50)
        if not backups:
            st.info("No verified backups recorded yet.")
        else:
            st.dataframe(pd.DataFrame(backups), use_container_width=True, hide_index=True)
            b_indices = list(range(len(backups)))
            sel_idx = st.selectbox(
                "Select Backup Snapshot",
                options=b_indices,
                format_func=lambda idx: (
                    f"{backups[idx]['backup_filename']} ({backups[idx]['created_at']})"
                ),
                key="cl_admin_backup_select",
            )
            chosen = backups[sel_idx]
            chosen_path = Path(str(chosen["backup_path"]))

            c_ver, c_rest = st.columns(2)
            with c_ver:
                if st.button(
                    "Verify Selected Backup Integrity",
                    use_container_width=True,
                    key="cl_admin_verify_backup_btn",
                ):
                    try:
                        report = verify_backup_file(
                            chosen_path,
                            expected_sha256=str(chosen["sha256_hash"]),
                        )
                    except (FileNotFoundError, BackupVerificationError) as exc:
                        st.error(f"Verification failed: {exc}")
                    else:
                        st.success(
                            f"Verified OK: integrity={report.integrity_check}, "
                            f"FK violations={report.foreign_key_violations}, missing tables=0."
                        )
            with c_rest:
                confirm_restore = st.checkbox(
                    "Confirm restoring live SQLite DB from selected backup",
                    value=False,
                    key="cl_admin_confirm_restore",
                )
                if st.button(
                    "Restore Selected Backup",
                    disabled=not confirm_restore,
                    use_container_width=True,
                    key="cl_admin_restore_backup_btn",
                ):
                    try:
                        restore_database_from_backup(
                            chosen_path,
                            settings.db_path,
                            expected_sha256=str(chosen["sha256_hash"]),
                            actor_user_id=admin.id,
                            actor_username=admin.username,
                        )
                    except (FileNotFoundError, BackupVerificationError) as exc:
                        st.error(f"Restore failed: {exc}")
                    else:
                        _clear_taxonomy_caches()
                        set_flash_message("Database restored cleanly from verified backup.")
                        st.rerun()
