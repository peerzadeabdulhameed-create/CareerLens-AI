"""Modules 3 & 6: Admin User Management, Registration Review & Approval Queue."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from careerlens.db.admin_ops import (
    admin_delete_user_account,
    get_user_governance_detail_admin,
    list_admin_notifications,
    list_user_approval_history,
    list_vacancies_admin,
    mark_admin_notification_read,
    moderate_vacancy_admin,
    review_user_account,
    search_users_admin,
)
from careerlens.security.auth import issue_password_reset_token
from careerlens.ui.components import (
    KpiCardSpec,
    build_skeleton_cards_html,
    esc,
    render_hero,
    render_kpi_grid,
    render_lazy_tabs,
)
from careerlens.ui.runtime import (
    consume_flash_message,
    get_db_target,
    get_runtime_settings,
    require_page_access,
    set_flash_message,
)


def render_admin_approvals_page() -> None:
    """Render Module 3 Admin Account Approval Queue, Notifications & Review History."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    admin = require_page_access(
        db_target,
        allowed_roles=("admin",),
        resource="ui:admin_approvals",
    )
    if admin is None:
        return

    flash = consume_flash_message()
    if flash:
        st.success(flash)

    render_hero(
        title="Central Approval & Moderation Queue",
        subtitle=(
            "Review new candidate registrations and held/fee-flagged job or internship listings "
            "with confirmation checks, mandatory audit reasons, and complete decision history."
        ),
        badge_text="Module 3 · Account & Listing Governance",
    )

    skel = st.empty()
    skel.markdown(build_skeleton_cards_html(4), unsafe_allow_html=True)
    all_users_queue = search_users_admin(db_target, actor=admin)
    pending = [u for u in all_users_queue if u["approval_status"] == "pending"]
    rejected = [u for u in all_users_queue if u["approval_status"] == "rejected"]
    suspended = [u for u in all_users_queue if u["approval_status"] == "suspended"]
    notifs = list_admin_notifications(db_target, actor=admin, unread_only=False, limit=25)
    unread_notifs = [n for n in notifs if not n["is_read"]]
    vac_review_res = list_vacancies_admin(
        db_target, actor=admin, safety_status="needs_review", limit=1, offset=0
    )
    vac_review_total = int(vac_review_res["total"])
    skel.empty()

    render_kpi_grid(
        [
            KpiCardSpec(
                label="Pending Accounts",
                value=str(len(pending)),
                note="Awaiting administrator decision",
                tone="amber" if pending else "emerald",
            ),
            KpiCardSpec(
                label="Listings Needing Review",
                value=str(vac_review_total),
                note="Pending safety or fee-blocked",
                tone="amber" if vac_review_total else "emerald",
            ),
            KpiCardSpec(
                label="Unread Admin Alerts",
                value=str(len(unread_notifs)),
                note="Registration & security alerts",
                tone="cyan" if unread_notifs else "default",
            ),
            KpiCardSpec(
                label="Rejected / Suspended",
                value=f"{len(rejected)} / {len(suspended)}",
                note="Blocked or paused accounts",
                tone="amber" if suspended else "default",
            ),
        ]
    )

    app_tab = render_lazy_tabs(
        [
            "Account Approvals",
            "Job & Internship Moderation",
            "Admin Alerts",
            "Decision History",
        ],
        key="cl_adm_approvals_tab",
        label="Approval Center Section",
    )

    if app_tab == "Account Approvals":
        q_pend = st.text_input(
            "Filter Pending Registrations",
            placeholder="Search name, username, or email",
            key="cl_app_pending_search",
        ).strip().lower()
        filtered_pending = [
            u
            for u in pending
            if not q_pend
            or q_pend in str(u["full_name"]).lower()
            or q_pend in str(u["username"]).lower()
            or q_pend in str(u["email"]).lower()
        ]
        st.subheader(f"Pending Registration Queue ({len(filtered_pending)})")
        if not filtered_pending:
            st.info("No candidate registrations are currently awaiting administrator approval.")
        else:
            for req_user in filtered_pending:
                uid = int(req_user["id"])
                st.markdown(
                    '<div class="cl-card">'
                    '<div class="cl-card-header">'
                    f"<strong>{esc(req_user['full_name'])} (@{esc(req_user['username'])})</strong>"
                    '<span class="cl-badge cl-badge-amber">PENDING REVIEW</span>'
                    "</div>"
                    f'<div class="cl-kpi-note">Email: {esc(req_user["email"])} &middot; '
                    f"Registered: {esc(req_user['created_at'])}</div>"
                    "</div>",
                    unsafe_allow_html=True,
                )
                reason = st.text_input(
                    "Review Note / Decision Reason",
                    placeholder="Optional note recorded in audit & approval history",
                    key=f"cl_app_reason_{uid}",
                )
                confirm_dec = st.checkbox(
                    f"Confirm decision for @{req_user['username']}",
                    value=False,
                    key=f"cl_app_confirm_{uid}",
                )
                b1, b2 = st.columns(2)
                with b1:
                    if st.button(
                        f"Approve @{req_user['username']}",
                        type="primary",
                        disabled=not confirm_dec,
                        key=f"cl_approve_btn_{uid}",
                        use_container_width=True,
                    ):
                        review_user_account(
                            db_target,
                            actor=admin,
                            target_user_id=uid,
                            new_status="approved",
                            reason=reason or "Approved from admin review queue",
                        )
                        set_flash_message(f"Approved @{req_user['username']} cleanly.")
                        st.rerun()
                with b2:
                    if st.button(
                        f"Reject @{req_user['username']}",
                        disabled=not confirm_dec,
                        key=f"cl_reject_btn_{uid}",
                        use_container_width=True,
                    ):
                        review_user_account(
                            db_target,
                            actor=admin,
                            target_user_id=uid,
                            new_status="rejected",
                            reason=reason or "Rejected by administrator review",
                        )
                        set_flash_message(f"Rejected @{req_user['username']} cleanly.")
                        st.rerun()

    elif app_tab == "Job & Internship Moderation":
        st.subheader("Moderation Queue (Safety & Fee-Flagged Listings)")
        mc1, mc2, mc3 = st.columns([2.0, 1.1, 1.0])
        with mc1:
            mq = st.text_input("Search Listing or Company", key="cl_mod_q")
        with mc2:
            m_type = st.selectbox(
                "Type", options=["All", "job", "internship"], key="cl_mod_type"
            )
        with mc3:
            m_status = st.selectbox(
                "Status Scope",
                options=["needs_review", "All", "pending_admin_review", "blocked_fee_required"],
                key="cl_mod_status",
            )
        mod_res = list_vacancies_admin(
            db_target,
            actor=admin,
            search_query=mq,
            employment_type=m_type,
            safety_status=m_status,
            limit=25,
            offset=0,
        )
        m_rows = mod_res["rows"]
        if not m_rows:
            st.success("No listings currently match this moderation queue filter.")
        else:
            st.caption(f"Showing {len(m_rows)} of {mod_res['total']} listing(s).")
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "ID": r["id"],
                            "Title": r["title"],
                            "Company": r["company_name"],
                            "Type": r["employment_type"],
                            "Provider": r["provider_name"],
                            "Safety": r["safety_status"],
                            "Fee": r["fee_status"],
                            "Active": bool(r["is_active"]),
                            "Flags": ", ".join(r.get("safety_flags") or []),
                        }
                        for r in m_rows
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )
            rmap = {int(r["id"]): r for r in m_rows}
            sel_mid = st.selectbox(
                "Select Listing to Moderate",
                options=list(rmap.keys()),
                format_func=lambda vid: (
                    f"#{vid} · {rmap[vid]['title'][:50]} ({rmap[vid]['company_name']}) "
                    f"[{rmap[vid]['safety_status']}]"
                ),
                key="cl_mod_queue_sel",
            )
            ma1, ma2, ma3 = st.columns([1.2, 2.0, 1.0], vertical_alignment="bottom")
            with ma1:
                m_act = st.selectbox(
                    "Decision",
                    options=["verify", "flag", "block_fee", "archive", "restore"],
                    key="cl_mod_queue_act",
                )
            with ma2:
                m_reason = st.text_input(
                    "Audit Reason",
                    placeholder="Evidence/note stored in audit_logs",
                    key="cl_mod_queue_reason",
                )
            with ma3:
                m_chk = st.checkbox("Confirm", value=False, key="cl_mod_queue_chk")
            if st.button(
                "Submit Moderation Decision",
                type="primary",
                disabled=not m_chk,
                key="cl_mod_queue_submit",
            ):
                moderate_vacancy_admin(
                    db_target,
                    actor=admin,
                    vacancy_id=sel_mid,
                    action=m_act,  # type: ignore[arg-type]
                    reason=m_reason,
                )
                set_flash_message(f"Applied '{m_act}' to listing #{sel_mid} and logged audit.")
                st.rerun()

    elif app_tab == "Admin Alerts":
        st.subheader("Administrator Notifications")
        if not notifs:
            st.info("No administrator notifications recorded yet.")
        else:
            for notif in notifs:
                is_read = bool(notif["is_read"])
                c_m, c_b = st.columns([4, 1], vertical_alignment="center")
                with c_m:
                    tag = "[READ]" if is_read else "[UNREAD]"
                    st.markdown(
                        f"- {tag} **{notif['title']}:** {notif['message']} "
                        f"(`{notif['created_at']}`)"
                    )
                with c_b:
                    if not is_read and st.button("Mark Read", key=f"cl_adm_notif_{notif['id']}"):
                        mark_admin_notification_read(
                            db_target, actor=admin, notification_id=int(notif["id"])
                        )
                        st.rerun()

    elif app_tab == "Decision History":
        st.subheader("Approval, Rejection & Suspension Audit History")
        hist = list_user_approval_history(db_target, actor=admin, limit=250)
        hq = st.text_input(
            "Filter History (Username, Actor, Status, or Reason)",
            key="cl_app_hist_search",
        ).strip().lower()
        filtered_hist = [
            h
            for h in hist
            if not hq
            or hq in str(h.get("target_username") or "").lower()
            or hq in str(h.get("actor_username") or "").lower()
            or hq in str(h.get("new_status") or "").lower()
            or hq in str(h.get("reason") or "").lower()
        ]
        if not filtered_hist:
            st.info("No approval history records match your filter.")
        else:
            hp_size = int(
                st.selectbox("Rows per Page", options=[10, 25, 50], index=1, key="cl_hist_ps")
            )
            hp_key = "cl_hist_page"
            hp = max(1, int(st.session_state.get(hp_key, 1) or 1))
            htotal = len(filtered_hist)
            hpages = max(1, (htotal + hp_size - 1) // hp_size)
            hp = min(hp, hpages)
            start = (hp - 1) * hp_size
            st.caption(f"Page {hp} of {hpages} ({htotal} decision(s))")
            st.dataframe(
                pd.DataFrame(filtered_hist[start : start + hp_size]),
                use_container_width=True,
                hide_index=True,
            )
            hb1, hb2 = st.columns(2)
            with hb1:
                if st.button("Previous", disabled=hp <= 1, key="cl_hist_prev"):
                    st.session_state[hp_key] = hp - 1
                    st.rerun()
            with hb2:
                if st.button("Next", disabled=hp >= hpages, key="cl_hist_next"):
                    st.session_state[hp_key] = hp + 1
                    st.rerun()


def render_admin_users_page() -> None:
    """Render Module 6 searchable/filterable Admin User Management & Safe Actions."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    admin = require_page_access(
        db_target,
        allowed_roles=("admin",),
        resource="ui:admin_users",
    )
    if admin is None:
        return

    flash = consume_flash_message()
    if flash:
        st.success(flash)

    render_hero(
        title="User Management & Account Actions",
        subtitle=(
            "Search and filter registered accounts, review approval states, suspend or reactivate "
            "users, issue single-use recovery tokens, and enforce last-administrator safeguards."
        ),
        badge_text="Module 6 · Privacy-Safe Governance",
    )

    c1, c2, c3 = st.columns([2.2, 1, 1])
    with c1:
        q = st.text_input(
            "Search by ID, Name, Username, or Email",
            key="cl_adm_user_search",
            placeholder="e.g. aarav or @example.in",
        )
    with c2:
        st_f = st.selectbox(
            "Account Status",
            options=["All", "pending", "approved", "rejected", "suspended"],
            key="cl_adm_user_st_filter",
        )
    with c3:
        role_f = st.selectbox(
            "Role",
            options=["All", "user", "admin"],
            key="cl_adm_user_role_filter",
        )

    skel = st.empty()
    skel.markdown(build_skeleton_cards_html(3), unsafe_allow_html=True)
    users = search_users_admin(
        db_target,
        actor=admin,
        search_query=q,
        status_filter=st_f,
        role_filter=role_f,
    )
    skel.empty()

    if not users:
        st.info("No accounts match your active search/filter criteria.")
        return

    up1, up2 = st.columns([1, 2], vertical_alignment="bottom")
    with up1:
        u_page_size = int(
            st.selectbox("Rows per Page", options=[10, 25, 50], index=1, key="cl_adm_user_ps")
        )
    u_page_key = "cl_adm_user_page"
    u_page = max(1, int(st.session_state.get(u_page_key, 1) or 1))
    u_total = len(users)
    u_pages = max(1, (u_total + u_page_size - 1) // u_page_size)
    if u_page > u_pages:
        u_page = u_pages
        st.session_state[u_page_key] = u_page
    u_start = (u_page - 1) * u_page_size
    page_users = users[u_start : u_start + u_page_size]
    with up2:
        st.caption(f"Showing page {u_page} of {u_pages} ({u_total} matching account(s))")
        ub1, ub2 = st.columns(2)
        with ub1:
            if st.button("Previous", disabled=u_page <= 1, key="cl_adm_user_prev"):
                st.session_state[u_page_key] = u_page - 1
                st.rerun()
        with ub2:
            if st.button("Next", disabled=u_page >= u_pages, key="cl_adm_user_next"):
                st.session_state[u_page_key] = u_page + 1
                st.rerun()

    display_rows = [
        {
            "ID": u["id"],
            "Name": u["full_name"],
            "Username": f"@{u['username']}",
            "Email": u["email"],
            "Role": str(u["role"]).upper(),
            "Status": str(u["approval_status"]).title(),
            "Registered": u["created_at"],
            "Last Login": u.get("last_login_at") or "Never",
            "Resumes": u["resume_count"],
            "Roadmap Items": u["roadmap_count"],
        }
        for u in page_users
    ]
    st.dataframe(pd.DataFrame(display_rows), use_container_width=True, hide_index=True)

    st.divider()
    st.subheader("Administrative Account Actions")
    u_ids = [int(u["id"]) for u in users]
    u_map = {int(u["id"]): u for u in users}
    sel_uid = st.selectbox(
        "Select Target Account",
        options=u_ids,
        format_func=lambda uid: (
            f"#{uid} · {u_map[uid]['full_name']} (@{u_map[uid]['username']}) "
            f"[{str(u_map[uid]['role']).upper()} · {str(u_map[uid]['approval_status']).upper()}]"
        ),
        key="cl_adm_action_target_uid",
    )
    target = u_map[sel_uid]

    st.markdown(
        '<div class="cl-card">'
        f"<strong>{esc(target['full_name'])} (@{esc(target['username'])})</strong> "
        f"&middot; Email: {esc(target['email'])} &middot; Role: {esc(target['role'])} "
        f"&middot; Status: {esc(target['approval_status'])}<br>"
        f'<span class="cl-kpi-note">Last review note: '
        f"{esc(target.get('approval_note') or 'None')} · Password hashes & raw resumes are never "
        "exposed here.</span></div>",
        unsafe_allow_html=True,
    )

    col_status, col_sec = st.columns(2, gap="large")
    with col_status:
        st.markdown("**Change Approval / Account Status**")
        action_choice = st.selectbox(
            "Target Action",
            options=["approved", "suspended", "rejected"],
            format_func=lambda s: {
                "approved": "Approve / Reactivate Account",
                "suspended": "Suspend Account",
                "rejected": "Reject Registration",
            }[s],
            key="cl_adm_status_choice",
        )
        action_reason = st.text_input(
            "Audit Reason (recorded in approval history)",
            key="cl_adm_status_reason",
            placeholder="Reason for approval, suspension, or rejection",
        )
        confirm_status = st.checkbox(
            "I confirm updating this account's portal access state",
            value=False,
            key="cl_adm_confirm_status_chk",
        )
        if st.button(
            "Apply Account Status",
            type="primary",
            disabled=not confirm_status,
            key="cl_adm_apply_status_btn",
            use_container_width=True,
        ):
            try:
                review_user_account(
                    db_target,
                    actor=admin,
                    target_user_id=sel_uid,
                    new_status=action_choice,  # type: ignore[arg-type]
                    reason=action_reason,
                )
            except (ValueError, KeyError) as exc:
                st.error(str(exc))
            else:
                set_flash_message(f"Updated @{target['username']} status to '{action_choice}'.")
                st.rerun()

    with col_sec:
        st.markdown("**Password Recovery & Privacy Deletion**")
        if st.button(
            "Generate Single-Use Recovery Token",
            key="cl_adm_gen_reset_tok_btn",
            use_container_width=True,
        ):
            try:
                raw_tok, expires_iso = issue_password_reset_token(
                    db_target, actor=admin, target_user_id=sel_uid
                )
            except (ValueError, KeyError) as exc:
                st.error(str(exc))
            else:
                st.warning(
                    f"Single-use recovery token (expires `{expires_iso}`, shown ONCE — "
                    "stored hashed only):"
                )
                st.code(raw_tok, language="text")

        st.markdown("---")
        confirm_del = st.checkbox(
            f"Confirm permanent privacy deletion of @{target['username']}",
            value=False,
            key="cl_adm_confirm_del_chk",
        )
        if st.button(
            "Delete Account & User Files",
            disabled=not confirm_del,
            key="cl_adm_delete_user_btn",
            use_container_width=True,
        ):
            try:
                deleted = admin_delete_user_account(
                    db_target,
                    actor=admin,
                    target_user_id=sel_uid,
                    uploads_dir=settings.uploads_dir,
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                if deleted:
                    set_flash_message(f"Deleted user @{target['username']} per privacy policy.")
                    st.rerun()

    with st.expander(
        f"Selected User Activity & Approval History (@{target['username']})", expanded=False
    ):
        load_gov = st.checkbox(
            f"Load activity & approval history for @{target['username']}",
            value=False,
            key=f"cl_adm_load_gov_{sel_uid}",
        )
        if not load_gov:
            st.caption(
                "Deferred for faster page load — enable the checkbox above to query "
                "non-sensitive governance history and activity counts."
            )
        else:
            gov = get_user_governance_detail_admin(
                db_target, actor=admin, target_user_id=sel_uid, audit_limit=15
            )
            cnts = gov["counts"]
            st.caption(
                f"Resumes: {cnts['resumes']} · Recommendations: {cnts['recommendations']} · "
                f"Roadmap Items: {cnts['roadmap_items']} · Saved Jobs: {cnts['saved_jobs']} · "
                f"Applications: {cnts['applications']} · Practice Logs: {cnts['practice_logs']} · "
                f"Coach Threads: {cnts['coach_conversations']}"
            )
            st.caption(
                "Non-sensitive governance summary only — hashes, OTPs & private content omitted."
            )
            st.markdown("**Approval Decision History**")
            if gov["approval_history"]:
                st.dataframe(
                    pd.DataFrame(gov["approval_history"]), use_container_width=True, hide_index=True
                )
            else:
                st.info("No approval decisions logged for this user yet.")
            st.markdown("**Recent Non-Sensitive Audit Events**")
            if gov["recent_events"]:
                st.dataframe(
                    pd.DataFrame(gov["recent_events"]), use_container_width=True, hide_index=True
                )
            else:
                st.info("No recent audit events recorded for this user.")
