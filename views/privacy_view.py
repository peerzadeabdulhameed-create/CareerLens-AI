"""Module 12: User Privacy Controls, Consent, JSON Data Export & Account Deletion."""

from __future__ import annotations

import json

import streamlit as st

from careerlens.constants import EXPERIENCE_LEVELS, INDIAN_IT_HUBS, IT_CATEGORY_NAMES
from careerlens.db.repositories import (
    delete_user_account,
    export_user_data,
    get_privacy_preferences,
    load_user_workspace_bundle,
    mark_notification_read,
    update_privacy_preferences,
    upsert_user_career_profile,
)
from careerlens.ui.components import (
    build_skeleton_cards_html,
    esc,
    render_hero,
    render_lazy_tabs,
)
from careerlens.ui.runtime import (
    clear_request_scoped_notifications,
    get_db_target,
    get_runtime_settings,
    require_page_access,
    set_flash_message,
    set_request_scoped_notifications,
    sign_out_session,
)
from views.auth_view import render_account_page


def render_privacy_page(*, show_hero: bool = True) -> None:
    """Render Module 12 Privacy Center (consent settings, JSON export, account deletion)."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    user = require_page_access(
        db_target,
        allowed_roles=("user", "admin"),
        resource="ui:privacy",
    )
    if user is None:
        return

    if show_hero:
        render_hero(
            title="Security & Privacy Center",
            subtitle=(
                "Manage local data retention consent, download a complete JSON copy of your "
                "profile and resume analyses (never containing password hashes), or permanently "
                "delete your account and uploaded resume artifacts."
            ),
            badge_text="Module 12 · User-Scoped Privacy Controls",
        )

    st.info(
        "Transparency Pledge: Raw uploaded resumes (`.pdf`/`.txt`), extracted text, and personal "
        "account fields stay strictly in local SQLite storage and are NEVER transmitted to "
        "Adzuna, Jooble, Remotive, JobsForce India, or external AI APIs without your consent."
    )

    prefs = get_privacy_preferences(db_target, actor=user, target_user_id=user.id)

    with st.form("cl_privacy_prefs_form"):
        st.subheader("Consent & Data Retention Preferences")
        consent_resume = st.checkbox(
            "Allow storing original uploaded resume files under local UUID storage",
            value=bool(prefs["consent_resume_storage"]),
            key="cl_priv_resume_consent",
        )
        consent_agg = st.checkbox(
            "Allow anonymized skill-trend aggregation in platform statistics",
            value=bool(prefs["consent_analytics_aggregation"]),
            key="cl_priv_agg_consent",
        )
        consent_ext_ai = st.checkbox(
            "Include saved career goals, normalized skills & readiness context in AI Career Coach "
            "(general AI chat remains active even when unchecked)",
            value=bool(prefs.get("consent_external_ai", False)),
            key="cl_priv_ext_ai_consent",
        )
        retention_days = int(
            st.number_input(
                "Preferred Data Retention Window (days)",
                min_value=1,
                max_value=3650,
                value=int(prefs["retention_days"]),
                step=1,
                key="cl_priv_retention_days",
            )
        )
        saved = st.form_submit_button("Save Privacy Preferences", type="primary")

    if saved:
        updated = update_privacy_preferences(
            db_target,
            actor=user,
            target_user_id=user.id,
            consent_resume_storage=consent_resume,
            consent_analytics_aggregation=consent_agg,
            consent_external_ai=consent_ext_ai,
            retention_days=retention_days,
        )
        st.success(f"Privacy preferences saved cleanly (updated at {updated['updated_at']}).")

    st.divider()
    col_exp, col_del = st.columns(2, gap="large")

    with col_exp:
        st.subheader("Export Personal Data (JSON)")
        st.write(
            "Download a machine-readable JSON bundle containing your account metadata, "
            "privacy consent settings, uploaded resume records, extractions, and career matches."
        )
        export_key = "_cl_privacy_export_bundle"
        existing_bundle = st.session_state.get(export_key)
        if not (
            isinstance(existing_bundle, dict)
            and existing_bundle.get("user_id") == user.id
        ):
            existing_bundle = None

        if st.button(
            "Prepare JSON Export",
            use_container_width=True,
            key="cl_priv_prepare_export_btn",
        ):
            exported_payload = export_user_data(
                db_target,
                actor=user,
                target_user_id=user.id,
            )
            exported_json = json.dumps(
                exported_payload, indent=2, ensure_ascii=False, default=str
            )
            existing_bundle = {
                "user_id": user.id,
                "filename": f"careerlens_export_{user.username}.json",
                "data": exported_json.encode("utf-8"),
            }
            st.session_state[export_key] = existing_bundle
            st.success("Personal data export is ready to download.")

        if existing_bundle is not None:
            st.download_button(
                label="Download My Data (JSON)",
                data=existing_bundle["data"],
                file_name=existing_bundle["filename"],
                mime="application/json",
                use_container_width=True,
                key="cl_priv_download_json",
            )

    with col_del:
        st.subheader("Delete Account & All Personal Files")
        st.warning(
            "Permanent action: deletes your user record, privacy settings, resume history, "
            "extractions, recommendations, and uploaded files while preserving redacted security "
            "audit trail logs."
        )
        confirm_delete = st.checkbox(
            "I understand this permanently deletes my account and uploaded resumes.",
            value=False,
            key="cl_priv_confirm_del",
        )
        if st.button(
            "Permanently Delete My Account",
            type="secondary",
            disabled=not confirm_delete,
            use_container_width=True,
            key="cl_priv_delete_account_btn",
        ):
            removed = delete_user_account(
                db_target,
                actor=user,
                target_user_id=user.id,
                uploads_dir=settings.uploads_dir,
            )
            if removed:
                sign_out_session()
                set_flash_message(
                    "Your account and uploaded resume files have been permanently deleted."
                )
                st.rerun()


def render_settings_privacy_page() -> None:
    """Unified Settings & Privacy workspace combining Profile, Notifications, Password & Privacy."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    user = require_page_access(
        db_target,
        allowed_roles=("user", "admin"),
        resource="ui:settings",
    )
    if user is None:
        return

    render_hero(
        title="Settings & Privacy",
        subtitle=(
            "Manage your career preferences, notification status, Argon2id password security, "
            "and local-first data privacy controls."
        ),
        badge_text=f"Account · @{user.username}",
    )

    active_settings_tab = render_lazy_tabs(
        ["Profile & Notifications", "Password & Security", "Privacy & Data Export"],
        key="cl_settings_active_tab",
        label="Settings sections",
    )

    if active_settings_tab == "Profile & Notifications":
        if user.role == "admin":
            st.info(
                "Administrator profile settings are managed through your portal identity. "
                "Use Password & Security or Privacy tabs to update credentials or export data."
            )
        else:
            settings_slot = st.empty()
            settings_slot.markdown(build_skeleton_cards_html(2), unsafe_allow_html=True)
            workspace = load_user_workspace_bundle(
                db_target,
                actor=user,
                target_user_id=user.id,
                include_profile=True,
                include_notifications=True,
            )
            profile = workspace["profile"]
            set_request_scoped_notifications(db_target, user, workspace["notifications"])
            notifs = workspace["notifications"][:6]
            settings_slot.empty()
            cats = ["", *IT_CATEGORY_NAMES]
            cur_cat = str(profile.get("target_category_name") or "")
            cat_idx = cats.index(cur_cat) if cur_cat in cats else 0
            cur_city = str(profile.get("preferred_city") or INDIAN_IT_HUBS[0])
            city_idx = INDIAN_IT_HUBS.index(cur_city) if cur_city in INDIAN_IT_HUBS else 0
            cur_lvl = str(profile.get("experience_level") or "fresher")
            lvl_idx = EXPERIENCE_LEVELS.index(cur_lvl) if cur_lvl in EXPERIENCE_LEVELS else 0

            with st.form("cl_settings_profile_form"):
                c1, c2 = st.columns(2)
                with c1:
                    sel_cat = st.selectbox(
                        "Target Career Domain",
                        options=cats,
                        index=cat_idx,
                        key="cl_set_cat",
                    )
                    sel_city = st.selectbox(
                        "Preferred India IT Hub",
                        options=INDIAN_IT_HUBS,
                        index=city_idx,
                        key="cl_set_city",
                    )
                with c2:
                    sel_lvl = st.selectbox(
                        "Experience Level",
                        options=EXPERIENCE_LEVELS,
                        index=lvl_idx,
                        key="cl_set_lvl",
                    )
                    study_hrs = int(
                        st.number_input(
                            "Weekly Study Hours",
                            min_value=1,
                            max_value=60,
                            value=int(profile.get("weekly_study_hours") or 10),
                            key="cl_set_hrs",
                        )
                    )
                saved_prof = st.form_submit_button("Save Profile Preferences", type="primary")

            if saved_prof:
                upsert_user_career_profile(
                    db_target,
                    actor=user,
                    target_user_id=user.id,
                    target_category_name=sel_cat or None,
                    preferred_city=sel_city,
                    remote_preference=str(profile.get("remote_preference") or "hybrid"),
                    experience_level=sel_lvl,
                    weekly_study_hours=study_hrs,
                    self_assessed_skills=list(profile.get("self_assessed_skills") or []),
                    career_goal_note=str(profile.get("career_goal_note") or ""),
                )
                st.success("Profile preferences updated cleanly.")

            st.subheader("Workspace Notifications")
            if not notifs:
                st.caption("No workspace notifications right now.")
            for n in notifs:
                c_n, c_b = st.columns([5, 1], vertical_alignment="center")
                with c_n:
                    st.markdown(
                        f"**{esc(n['title'])}** — {esc(n['message'])} "
                        f"({'Read' if n['is_read'] else 'Unread'})"
                    )
                with c_b:
                    if not n["is_read"] and st.button(
                        "Mark Read", key=f"cl_set_notif_{n['id']}"
                    ):
                        mark_notification_read(
                            db_target, actor=user, notification_id=int(n["id"])
                        )
                        clear_request_scoped_notifications()
                        st.rerun()

    elif active_settings_tab == "Password & Security":
        render_account_page(show_hero=False)

    elif active_settings_tab == "Privacy & Data Export":
        render_privacy_page(show_hero=False)
