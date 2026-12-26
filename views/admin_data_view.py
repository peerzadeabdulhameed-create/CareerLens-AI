"""Modules 7 & 11: Admin Career/Skill Reference Data CRUD, Resources & Security Config."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from careerlens.constants import IT_CATEGORIES, IT_CATEGORY_NAMES
from careerlens.db.admin_ops import (
    add_or_update_reference_skill,
    add_reference_occupation,
    delete_learning_resource_admin,
    detect_taxonomy_duplicates_admin,
    export_reference_taxonomy_csv,
    get_system_settings_map,
    import_reference_occupations_csv,
    list_auth_events_admin,
    list_learning_resources_admin,
    remove_occupation_skill_link,
    update_reference_occupation,
    update_system_setting,
    upsert_learning_resource_admin,
    upsert_occupation_skill_link,
)
from careerlens.security.audit import list_audit_events
from careerlens.security.auth import (
    AuthenticationError,
    InvalidMfaCodeError,
    build_totp_provisioning_uri,
    disable_admin_mfa,
    enable_admin_mfa,
    generate_totp_secret,
)
from careerlens.ui.components import (
    KpiCardSpec,
    build_skeleton_cards_html,
    render_hero,
    render_kpi_grid,
    render_lazy_tabs,
)
from careerlens.ui.runtime import (
    active_dataset_version_tag,
    clear_taxonomy_caches,
    consume_flash_message,
    db_target_cache_key,
    get_db_target,
    get_runtime_settings,
    load_active_dataset_cached,
    load_active_skills_cached,
    load_occupation_detail_cached,
    load_occupations_by_category_cached,
    load_taxonomy_counts_cached,
    require_page_access,
    set_flash_message,
)


def _invalidate_taxonomy_caches() -> None:
    clear_taxonomy_caches()


def render_admin_taxonomy_page() -> None:
    """Render Module 7 Career & Skill Reference Dataset CRUD, CSV Import/Export & Audit."""
    settings = get_runtime_settings()
    admin = require_page_access(
        get_db_target(settings),
        allowed_roles=("admin",),
        resource="ui:admin_taxonomy",
    )
    if admin is None:
        return

    flash = consume_flash_message()
    if flash:
        st.success(flash)

    render_hero(
        title="Career & Skill Reference Data Management",
        subtitle=(
            "Curate IT occupations, standardized essential/optional skills, the 18 India IT "
            "domains, verified learning URLs, CSV imports, and recommendation engine cache sync."
        ),
        badge_text="Module 7 · Taxonomy Governance",
    )

    skel = st.empty()
    skel.markdown(build_skeleton_cards_html(4), unsafe_allow_html=True)
    db_str = db_target_cache_key(settings)
    version_key = active_dataset_version_tag(load_active_dataset_cached(db_str))
    counts = load_taxonomy_counts_cached(db_str, version_key)
    resources_count = len(list_learning_resources_admin(get_db_target(settings), actor=admin))
    skel.empty()

    render_kpi_grid(
        [
            KpiCardSpec(
                label="Active Reference Roles",
                value=str(counts.get("occupations", 0)),
                note="Live in recommendation engine",
                tone="cyan",
            ),
            KpiCardSpec(
                label="Standardized Skills",
                value=str(counts.get("skills", 0)),
                note="Extracted & gap-matched vocabulary",
                tone="emerald",
            ),
            KpiCardSpec(
                label="IT Career Domains",
                value=str(counts.get("categories", 18)),
                note="Strict India IT domain allowlist",
                tone="default",
            ),
            KpiCardSpec(
                label="Verified Resources",
                value=str(resources_count),
                note="Linked into User Roadmaps",
                tone="cyan",
            ),
        ]
    )

    tax_tab = render_lazy_tabs(
        [
            "Roles & Descriptions",
            "Skills & Mappings",
            "IT Domains",
            "Learning Resources",
            "CSV Import/Export & Audit",
        ],
        key="cl_adm_taxonomy_tab",
        label="Taxonomy Management Section",
    )

    if tax_tab == "Roles & Descriptions":
        all_occs = load_occupations_by_category_cached(db_str, None, version_key)
        if all_occs:
            occ_df = pd.DataFrame(
                [
                    {
                        "ID": o["id"],
                        "Code": o["occupation_code"],
                        "Title": o["title"],
                        "Domain": o["category_name"],
                        "ISCO": o["isco_group"],
                        "NCO-2015": o.get("nco_2015_code") or "—",
                        "Essential": o["essential_skill_count"],
                        "Optional": o["optional_skill_count"],
                    }
                    for o in all_occs
                ]
            )
            st.dataframe(occ_df, use_container_width=True, hide_index=True)

        c_add, c_edit = st.columns(2, gap="large")
        with c_add:
            with st.form("cl_adm_add_role_form", clear_on_submit=True):
                st.subheader("Add Career Role")
                n_title = st.text_input("Role Title", key="cl_adm_new_role_title")
                n_cat = st.selectbox("IT Domain", options=IT_CATEGORY_NAMES, key="cl_adm_new_cat")
                n_isco = st.text_input("ISCO-08 Code", value="2512", key="cl_adm_new_isco")
                n_nco = st.text_input("NCO-2015 Code (optional)", key="cl_adm_new_nco")
                n_desc = st.text_area("Role Description", key="cl_adm_new_desc", height=100)
                add_sub = st.form_submit_button("Add Reference Role", type="primary")
            if add_sub:
                try:
                    add_reference_occupation(
                        get_db_target(settings),
                        actor=admin,
                        title=n_title,
                        category_name=n_cat,
                        isco_group=n_isco,
                        description=n_desc,
                        nco_2015_code=n_nco,
                    )
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    _invalidate_taxonomy_caches()
                    set_flash_message(f"Added role '{n_title}' and refreshed recommender cache.")
                    st.rerun()

        with c_edit:
            st.subheader("Edit Existing Role")
            if not all_occs:
                st.info("No active roles to edit.")
            else:
                oid_map = {int(o["id"]): o for o in all_occs}
                sel_oid = st.selectbox(
                    "Select Role",
                    options=list(oid_map.keys()),
                    format_func=lambda oid: (
                        f"{oid_map[oid]['title']} [{oid_map[oid]['category_name']}]"
                    ),
                    key="cl_adm_edit_occ_sel",
                )
                cur = oid_map[sel_oid]
                with st.form("cl_adm_edit_role_form"):
                    e_title = st.text_input("Title", value=str(cur["title"]))
                    e_cat = st.selectbox(
                        "IT Domain",
                        options=IT_CATEGORY_NAMES,
                        index=list(IT_CATEGORY_NAMES).index(str(cur["category_name"])),
                    )
                    e_desc = st.text_area("Description", value=str(cur["description"]), height=100)
                    e_sub = st.form_submit_button("Save Role Changes", type="primary")
                if e_sub:
                    try:
                        update_reference_occupation(
                            get_db_target(settings),
                            actor=admin,
                            occupation_id=sel_oid,
                            title=e_title,
                            category_name=e_cat,
                            description=e_desc,
                        )
                    except (ValueError, KeyError) as exc:
                        st.error(str(exc))
                    else:
                        _invalidate_taxonomy_caches()
                        set_flash_message(f"Updated '{e_title}' and refreshed matcher index.")
                        st.rerun()

    elif tax_tab == "Skills & Mappings":
        all_occs = load_occupations_by_category_cached(db_str, None, version_key)
        all_skills = load_active_skills_cached(db_str, version_key, limit=1500)
        c_sk1, c_sk2 = st.columns(2, gap="large")
        with c_sk1:
            with st.form("cl_adm_add_skill_form", clear_on_submit=True):
                st.subheader("Add / Update Standardized Skill")
                s_lbl = st.text_input("Skill Name", key="cl_adm_sk_lbl")
                s_type = st.selectbox(
                    "Skill Category",
                    options=["tool_tech", "knowledge", "skill/competence"],
                    key="cl_adm_sk_type",
                )
                s_desc = st.text_area("Skill Description", key="cl_adm_sk_desc", height=80)
                sk_sub = st.form_submit_button("Save Skill", type="primary")
            if sk_sub:
                try:
                    add_or_update_reference_skill(
                        get_db_target(settings),
                        actor=admin,
                        preferred_label=s_lbl,
                        skill_type=s_type,  # type: ignore[arg-type]
                        description=s_desc,
                    )
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    _invalidate_taxonomy_caches()
                    set_flash_message(f"Saved skill '{s_lbl}' to active vocabulary.")
                    st.rerun()

        with c_sk2:
            st.subheader("Map Required & Optional Skills to Role")
            if all_occs and all_skills:
                occ_map = {int(o["id"]): o["title"] for o in all_occs}
                sk_map = {
                    int(s["id"]): f"{s['preferred_label']} ({s['skill_type']})"
                    for s in all_skills
                }
                m_oid = st.selectbox(
                    "Target Occupation",
                    options=list(occ_map.keys()),
                    format_func=lambda x: occ_map[x],
                    key="cl_adm_map_occ",
                )
                m_sid = st.selectbox(
                    "Skill to Map",
                    options=list(sk_map.keys()),
                    format_func=lambda x: sk_map[x],
                    key="cl_adm_map_sk",
                )
                m_rel = st.radio(
                    "Relation Tier",
                    options=["essential", "optional"],
                    horizontal=True,
                    key="cl_adm_map_rel",
                )
                cb1, cb2 = st.columns(2)
                with cb1:
                    if st.button("Link / Update Skill", type="primary", use_container_width=True):
                        upsert_occupation_skill_link(
                            get_db_target(settings),
                            actor=admin,
                            occupation_id=m_oid,
                            skill_id=m_sid,
                            relation_type=m_rel,  # type: ignore[arg-type]
                        )
                        _invalidate_taxonomy_caches()
                        set_flash_message("Updated occupation-skill mapping.")
                        st.rerun()
                with cb2:
                    if st.button("Remove Skill Mapping", use_container_width=True):
                        remove_occupation_skill_link(
                            get_db_target(settings),
                            actor=admin,
                            occupation_id=m_oid,
                            skill_id=m_sid,
                        )
                        _invalidate_taxonomy_caches()
                        set_flash_message("Removed skill link from role.")
                        st.rerun()
                det = load_occupation_detail_cached(db_str, m_oid, version_key)
                if det:
                    st.caption(
                        f"Current mappings for {det['title']}: "
                        f"{len(det['essential_skills'])} essential · "
                        f"{len(det['optional_skills'])} optional."
                    )

    elif tax_tab == "IT Domains":
        st.subheader("18 Strict India IT Career Domains")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Order": c.display_order,
                        "Domain Name": c.name,
                        "Slug": c.slug,
                        "Scope": c.description,
                    }
                    for c in IT_CATEGORIES
                ]
            ),
            use_container_width=True,
            hide_index=True,
        )

    elif tax_tab == "Learning Resources":
        resources = list_learning_resources_admin(get_db_target(settings), actor=admin)
        if resources:
            st.dataframe(pd.DataFrame(resources), use_container_width=True, hide_index=True)
        with st.form("cl_adm_res_form", clear_on_submit=True):
            st.subheader("Add / Update Verified Learning Resource")
            rk = st.text_input("Skill Keyword (lowercase match)", placeholder="e.g. fastapi")
            rl = st.text_input("Resource Title", placeholder="FastAPI Official Tutorial")
            ru = st.text_input("HTTPS Documentation URL", placeholder="https://fastapi.tiangolo.com/")
            if st.form_submit_button("Save Verified Resource", type="primary"):
                try:
                    upsert_learning_resource_admin(
                        get_db_target(settings),
                        actor=admin,
                        skill_keyword=rk,
                        resource_label=rl,
                        resource_url=ru,
                    )
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    set_flash_message(f"Saved official learning resource for '{rk}'.")
                    st.rerun()
        if resources:
            del_r = st.selectbox(
                "Remove Resource Entry",
                options=[int(r["id"]) for r in resources],
                format_func=lambda rid: next(
                    f"{r['skill_keyword']} -> {r['resource_label']}"
                    for r in resources
                    if int(r["id"]) == rid
                ),
                key="cl_adm_del_res_sel",
            )
            if st.button("Delete Selected Resource", key="cl_adm_del_res_btn"):
                delete_learning_resource_admin(get_db_target(settings), actor=admin, resource_id=del_r)
                set_flash_message("Removed learning resource entry.")
                st.rerun()

    elif tax_tab == "CSV Import/Export & Audit":
        c_exp, c_dup = st.columns(2, gap="large")
        with c_exp:
            st.subheader("Export Reference CSV")
            csv_data = export_reference_taxonomy_csv(get_db_target(settings), actor=admin)
            st.download_button(
                "Download Reference Roles CSV",
                data=csv_data.encode("utf-8"),
                file_name="careerlens_reference_occupations.csv",
                mime="text/csv",
                use_container_width=True,
            )
            up_csv = st.file_uploader(
                "Import Validated IT Occupations CSV",
                type=["csv"],
                key="cl_adm_csv_import",
            )
            if up_csv is not None and st.button("Validate & Import CSV", type="primary"):
                try:
                    rep = import_reference_occupations_csv(
                        get_db_target(settings), actor=admin, csv_bytes=up_csv.getvalue()
                    )
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    _invalidate_taxonomy_caches()
                    st.success(
                        f"Imported {rep['inserted']} new IT role(s), skipped "
                        f"{rep['skipped_duplicates']} duplicate(s)."
                    )
                    for rj in rep["rejected_rows"][:10]:
                        st.warning(rj)
        with c_dup:
            st.subheader("Duplicate & Quality Check")
            q_rep = detect_taxonomy_duplicates_admin(get_db_target(settings), actor=admin)
            st.json(q_rep)
            st.subheader("Recent Dataset Change Log")
            ds_events = [
                e
                for e in list_audit_events(get_db_target(settings), actor=admin, limit=40)
                if str(e["action"]).startswith("dataset")
            ]
            if ds_events:
                st.dataframe(pd.DataFrame(ds_events), use_container_width=True, hide_index=True)
            else:
                st.caption("No dataset modification events recorded yet.")


def render_admin_security_page() -> None:
    """Render Module 11 Security Configuration, Admin 2FA, Audit Logs & Auth Events."""
    settings = get_runtime_settings()
    admin = require_page_access(
        get_db_target(settings),
        allowed_roles=("admin",),
        resource="ui:admin_security",
    )
    if admin is None:
        return

    flash = consume_flash_message()
    if flash:
        st.success(flash)

    render_hero(
        title="Security Settings, MFA & Audit Trails",
        subtitle=(
            "Configure registration approval gates, session timeout policy, optional Admin TOTP "
            "multi-factor authentication, and inspect redacted security & authentication logs."
        ),
        badge_text="Module 11 · Access Governance & Logs",
    )

    sec_tab = render_lazy_tabs(
        ["Security Policies", "Admin MFA (2FA)", "Security Audit Log", "Authentication Events"],
        key="cl_adm_security_tab",
        label="Security Governance Section",
    )

    if sec_tab == "Security Policies":
        cfg = get_system_settings_map(get_db_target(settings))
        with st.form("cl_adm_sys_cfg_form"):
            st.subheader("Portal & Registration Policies")
            man_app = st.checkbox(
                "Require manual administrator approval for all new user registrations",
                value=cfg.get("require_manual_user_approval") == "1",
            )
            sess_mins = st.number_input(
                "Session Inactivity Expiration (minutes)",
                min_value=5,
                max_value=1440,
                value=int(cfg.get("session_timeout_minutes") or 60),
            )
            win_days = st.number_input(
                "Active User Activity Window (days)",
                min_value=1,
                max_value=365,
                value=int(cfg.get("active_user_window_days") or 30),
            )
            if st.form_submit_button("Save Security Policies", type="primary"):
                update_system_setting(
                    get_db_target(settings),
                    actor=admin,
                    setting_key="require_manual_user_approval",
                    setting_value="1" if man_app else "0",
                )
                update_system_setting(
                    get_db_target(settings),
                    actor=admin,
                    setting_key="session_timeout_minutes",
                    setting_value=str(int(sess_mins)),
                )
                update_system_setting(
                    get_db_target(settings),
                    actor=admin,
                    setting_key="active_user_window_days",
                    setting_value=str(int(win_days)),
                )
                set_flash_message("Updated portal security policies cleanly.")
                st.rerun()

    elif sec_tab == "Admin MFA (2FA)":
        st.subheader("Optional Administrator TOTP 2FA")
        if admin.mfa_enabled:
            st.success("Multi-Factor Authentication (TOTP) is currently ENABLED on your account.")
            with st.form("cl_adm_mfa_disable_form", clear_on_submit=True):
                cur_pw = st.text_input("Current Admin Password", type="password")
                if st.form_submit_button("Disable MFA"):
                    try:
                        disable_admin_mfa(
                            get_db_target(settings), actor=admin, current_password=cur_pw
                        )
                    except AuthenticationError as exc:
                        st.error(str(exc))
                    else:
                        set_flash_message("Disabled Admin TOTP MFA cleanly.")
                        st.rerun()
        else:
            st.info("Configure an RFC 6238 authenticator app to require a 6-digit code at login.")
            if st.button("Generate New MFA Secret", key="cl_adm_gen_mfa"):
                st.session_state["cl_pending_mfa_secret"] = generate_totp_secret()
            pending_sec = st.session_state.get("cl_pending_mfa_secret")
            if isinstance(pending_sec, str) and pending_sec:
                uri = build_totp_provisioning_uri(pending_sec, admin.username)
                st.code(f"Secret: {pending_sec}\nURI: {uri}", language="text")
                with st.form("cl_adm_mfa_enable_form", clear_on_submit=True):
                    code_in = st.text_input("Enter 6-digit code from authenticator", max_chars=8)
                    if st.form_submit_button("Verify & Enable MFA", type="primary"):
                        try:
                            enable_admin_mfa(
                                get_db_target(settings),
                                actor=admin,
                                secret=pending_sec,
                                verification_code=code_in,
                            )
                        except InvalidMfaCodeError as exc:
                            st.error(str(exc))
                        else:
                            st.session_state.pop("cl_pending_mfa_secret", None)
                            set_flash_message("Admin TOTP MFA is now ENABLED.")
                            st.rerun()

    elif sec_tab == "Security Audit Log":
        st.info(
            "Read-only evidence integrity: security audit logs cannot be edited or deleted "
            "through the Admin UI."
        )
        c1, c2 = st.columns([2, 1])
        with c1:
            st_opt = st.selectbox(
                "Status",
                options=["All", "success", "failure", "denied"],
                key="cl_sec_aud_st",
            )
        with c2:
            lim = int(st.selectbox("Limit", options=[50, 100, 250], index=0, key="cl_sec_aud_lim"))
        events = list_audit_events(
            get_db_target(settings),
            actor=admin,
            limit=lim,
            status_filter=None if st_opt == "All" else st_opt,  # type: ignore[arg-type]
        )
        if not events:
            st.info("No audit log records match your filter.")
        else:
            st.dataframe(pd.DataFrame(events), use_container_width=True, hide_index=True)

    elif sec_tab == "Authentication Events":
        st.info(
            "Read-only evidence integrity: authentication telemetry is redacted and cannot be "
            "edited or deleted through the Admin UI."
        )
        c3, c4 = st.columns(2)
        with c3:
            p_opt = st.selectbox(
                "Portal",
                options=["All", "user", "admin", "any"],
                key="cl_sec_auth_portal",
            )
        with c4:
            a_st = st.selectbox(
                "Outcome",
                options=["All", "success", "failure", "denied"],
                key="cl_sec_auth_st",
            )
        auth_rows = list_auth_events_admin(
            get_db_target(settings),
            actor=admin,
            status_filter=a_st,
            portal_filter=p_opt,
            limit=120,
        )
        if not auth_rows:
            st.info("No authentication telemetry records match the filter.")
        else:
            st.dataframe(pd.DataFrame(auth_rows), use_container_width=True, hide_index=True)
