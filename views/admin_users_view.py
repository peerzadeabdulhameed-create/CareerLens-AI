"""Modules 3 & 6: Admin User Management, Registration Review & Approval Queue."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from careerlens.db.admin_ops import (
    admin_delete_user_account,
    list_admin_notifications,
    list_user_approval_history,
    mark_admin_notification_read,
    review_user_account,
    search_users_admin,
)
from careerlens.security.auth import issue_password_reset_token
from careerlens.ui.components import KpiCardSpec, esc, render_hero, render_kpi_grid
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
        title="Account Approval Queue & Registration Review",
        subtitle=(
            "Review new candidate registrations, verify details, approve or decline access with "
            "mandatory audit reasons, and inspect complete approval history."
        ),
        badge_text="Module 3 · Account Governance",
    )

    pending = search_users_admin(db_target, actor=admin, status_filter="pending")
    rejected = search_users_admin(db_target, actor=admin, status_filter="rejected")
    suspended = search_users_admin(db_target, actor=admin, status_filter="suspended")
    notifs = list_admin_notifications(db_target, actor=admin, unread_only=False, limit=25)
    unread_notifs = [n for n in notifs if not n["is_read"]]

    render_kpi_grid(
        [
            KpiCardSpec(
                label="Pending Review",
                value=str(len(pending)),
                note="Awaiting administrator decision",
                tone="amber" if pending else "emerald",
            ),
            KpiCardSpec(
                label="Unread Admin Alerts",
                value=str(len(unread_notifs)),
                note="Registration & security notifications",
                tone="cyan" if unread_notifs else "default",
            ),
            KpiCardSpec(
                label="Rejected Accounts",
                value=str(len(rejected)),
                note="Blocked from User Portal",
                tone="default",
            ),
            KpiCardSpec(
                label="Suspended Accounts",
                value=str(len(suspended)),
                note="Paused until reactivated",
                tone="amber" if suspended else "default",
            ),
        ]
    )

    if unread_notifs:
        st.subheader("Unread Administrator Notifications")
        for notif in unread_notifs[:6]:
            c_m, c_b = st.columns([4, 1], vertical_alignment="center")
            with c_m:
                st.markdown(f"- **{notif['title']}:** {notif['message']} (`{notif['created_at']}`)")
            with c_b:
                if st.button("Mark Read", key=f"cl_adm_notif_{notif['id']}"):
                    mark_admin_notification_read(
                        db_target, actor=admin, notification_id=int(notif["id"])
                    )
                    st.rerun()

    st.subheader(f"Pending Registration Queue ({len(pending)})")
    if not pending:
        st.info("No candidate registrations are currently awaiting administrator approval.")
    else:
        for req_user in pending:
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
            b1, b2 = st.columns(2)
            with b1:
                if st.button(
                    f"Approve @{req_user['username']}",
                    type="primary",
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

    st.subheader("Approval, Rejection & Suspension Audit History")
    hist = list_user_approval_history(db_target, actor=admin, limit=100)
    if not hist:
        st.info("No approval history records stored yet.")
    else:
        st.dataframe(pd.DataFrame(hist), use_container_width=True, hide_index=True)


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

    users = search_users_admin(
        db_target,
        actor=admin,
        search_query=q,
        status_filter=st_f,
        role_filter=role_f,
    )

    if not users:
        st.info("No accounts match your active search/filter criteria.")
        return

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
        for u in users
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
