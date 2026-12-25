"""Module 9: Reference IT Taxonomy & Skills Data Explorer (Strictly Reference Only)."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from careerlens.analytics.charts import build_career_knowledge_graph_figure
from careerlens.db.repositories import (
    list_active_occupations,
    list_active_skills,
)
from careerlens.ui.components import (
    KpiCardSpec,
    build_reference_dataset_badge_html,
    esc,
    render_hero,
    render_kpi_grid,
    render_lazy_tabs,
)
from careerlens.ui.runtime import (
    active_dataset_version_tag,
    db_target_cache_key,
    get_db_target,
    get_runtime_settings,
    load_active_dataset_cached,
    load_active_skills_cached,
    load_it_categories_cached,
    load_occupation_detail_cached,
    load_occupations_by_category_cached,
    load_taxonomy_counts_cached,
    load_taxonomy_quality_cached,
    require_page_access,
    resolve_cached_db_target,
)


@st.fragment
def _render_occupation_explorer_fragment(db_path_str: str, version_key: str = "") -> None:
    db_path = resolve_cached_db_target(db_path_str)
    categories = load_it_categories_cached(db_path_str, version_key)
    col1, col2 = st.columns([2, 1])
    with col1:
        prefill = str(st.session_state.pop("cl_global_search_query", "") or "")
        if prefill and not st.session_state.get("cl_exp_occ_search"):
            st.session_state["cl_exp_occ_search"] = prefill
        search = st.text_input(
            "Search Occupation Title, Alternate Label, or Description",
            key="cl_exp_occ_search",
            placeholder="e.g. DevOps, Python, Security, NCO 2512",
        )
    with col2:
        cat_filter = st.selectbox(
            "IT Category Filter",
            options=["All", *(c["name"] for c in categories)],
            key="cl_exp_occ_cat",
        )

    if search:
        items = list_active_occupations(
            db_path,
            category_name=None if cat_filter == "All" else cat_filter,
            search_query=search,
        )
    else:
        items = load_occupations_by_category_cached(
            db_path_str,
            None if cat_filter == "All" else cat_filter,
            version_key,
        )
    if not items:
        st.info("No active reference occupations match your search filters.")
        return

    df_rows = [
        {
            "ID": o["id"],
            "Title": o["title"],
            "Category": o["category_name"],
            "Domain": o.get("career_domain") or o["category_name"],
            "Origin": (
                "CareerLens Specialization"
                if o.get("role_origin") == "careerlens_specialization"
                else "Official Occupation"
            ),
            "ISCO-08": o["isco_group"],
            "NCO-2015": o.get("nco_2015_code") or "N/A",
            "Essential Skills": o["essential_skill_count"],
            "Optional Skills": o["optional_skill_count"],
        }
        for o in items
    ]
    st.caption(f"Showing {len(items)} standardized IT reference occupation(s) & specializations.")
    st.dataframe(pd.DataFrame(df_rows), use_container_width=True, hide_index=True)

    occ_ids = [int(o["id"]) for o in items]
    occ_names = {
        int(o["id"]): f"{o['title']} [{o.get('career_domain') or o['category_name']}]"
        for o in items
    }
    selected_id = st.selectbox(
        "Inspect Detailed Career Profile & Skill Graph",
        options=occ_ids,
        format_func=lambda oid: occ_names[oid],
        key="cl_exp_occ_detail_sel",
    )
    detail = load_occupation_detail_cached(db_path_str, selected_id, version_key)
    if detail:
        alt_text = ", ".join(detail.get("alt_labels") or ()) or "None listed"
        role_origin = str(detail.get("role_origin") or "official_occupation")
        origin_badge = (
            "CareerLens Specialization"
            if role_origin == "careerlens_specialization"
            else "Official Occupation"
        )
        domain = str(detail.get("career_domain") or detail.get("category_name") or "")
        meta = detail.get("profile_metadata") or {}
        ver_date = str(meta.get("verification_date") or "")
        st.markdown(
            '<div class="cl-card">'
            '<div class="cl-card-header">'
            f'<h4 class="cl-card-title">{esc(detail["title"])}</h4>'
            f'<span class="cl-badge cl-badge-ref">{esc(origin_badge)}</span>'
            "</div>"
            f'<div style="margin-bottom:0.45rem;">'
            f'<span class="cl-badge cl-badge-cyan">{esc(detail["category_name"])}</span> '
            f'<span class="cl-badge cl-badge-ref">{esc(domain)}</span>'
            "</div>"
            f'<div class="cl-kpi-note">{esc(detail["description"])}</div>'
            f'<div class="cl-disclaimer">Alternate Labels: {esc(alt_text)} &middot; '
            f'Source: {esc(detail["source_attribution"])}'
            + (f" &middot; Verified: {esc(ver_date)}" if ver_date else "")
            + "</div>"
            "</div>",
            unsafe_allow_html=True,
        )

        # Structured Career Profile buckets (Languages, Frameworks, Tools, Competencies & Roadmap)
        langs = meta.get("programming_languages") or []
        fws = meta.get("frameworks_and_libraries") or []
        tools = meta.get("tools_and_platforms") or []
        if langs or fws or tools:
            b1, b2, b3 = st.columns(3, gap="medium")
            with b1:
                st.markdown("**Programming Languages**")
                st.write(", ".join(langs) if langs else "Role-agnostic / Conceptual")
            with b2:
                st.markdown("**Frameworks & Libraries**")
                st.write(", ".join(fws) if fws else "Core platform / tooling focused")
            with b3:
                st.markdown("**Tools & Platforms**")
                st.write(", ".join(tools) if tools else "Standard dev / ops suite")

        c_ess, c_opt = st.columns(2, gap="medium")
        with c_ess:
            ess = detail.get("essential_skills") or []
            st.markdown(f"**Essential Skills ({len(ess)})**")
            st.write(", ".join(s["preferred_label"] for s in ess) or "None")
        with c_opt:
            opt = detail.get("optional_skills") or []
            st.markdown(f"**Optional Skills ({len(opt)})**")
            st.write(", ".join(s["preferred_label"] for s in opt) or "None")

        entry_comp = meta.get("entry_level_competencies") or []
        adv_comp = meta.get("advanced_competencies") or []
        prereqs = meta.get("learning_prerequisites") or []
        roadmap_steps = meta.get("suggested_learning_roadmap") or []
        related_roles = meta.get("related_careers") or []
        src_refs = meta.get("source_references") or []

        if entry_comp or adv_comp or prereqs or roadmap_steps or related_roles:
            with st.expander("Career Competencies, Prerequisites, Roadmap & Source Provenance"):
                if entry_comp or adv_comp:
                    ce, ca = st.columns(2, gap="medium")
                    with ce:
                        st.markdown("**Entry-Level Competencies**")
                        for item in entry_comp:
                            st.markdown(f"- {item}")
                    with ca:
                        st.markdown("**Advanced Competencies**")
                        for item in adv_comp:
                            st.markdown(f"- {item}")
                if prereqs:
                    st.markdown("**Learning Prerequisites**")
                    st.write(" · ".join(prereqs))
                if roadmap_steps:
                    st.markdown("**Suggested Learning Roadmap**")
                    for idx_step, step in enumerate(roadmap_steps, start=1):
                        st.markdown(f"{idx_step}. {step}")
                if related_roles:
                    st.markdown(f"**Related Careers:** {', '.join(related_roles)}")
                if src_refs:
                    st.markdown("**Verified Source References**")
                    for ref in src_refs:
                        sname = ref.get("source_name", "Source")
                        slic = ref.get("license", "")
                        sprov = ref.get("provenance", "")
                        sdate = ref.get("verification_date", "")
                        st.caption(f"• {sname} | License: {slic} | {sprov} | Verified: {sdate}")

        fig_kg = build_career_knowledge_graph_figure(detail)
        if fig_kg is not None:
            st.plotly_chart(fig_kg, use_container_width=True)
            st.caption(
                "Interactive Career Knowledge Graph for this IT occupation / specialization profile."
            )


@st.fragment
def _render_skill_explorer_fragment(db_path_str: str, version_key: str = "") -> None:
    db_path = resolve_cached_db_target(db_path_str)
    col1, col2 = st.columns([2, 1])
    with col1:
        search = st.text_input(
            "Search Skill Preferred Label or Alternate Alias",
            key="cl_exp_skill_search",
            placeholder="e.g. Kubernetes, SQL, TensorFlow",
        )
    with col2:
        stype = st.selectbox(
            "Skill Type",
            options=["All", "knowledge", "skill/competence", "tool_tech"],
            key="cl_exp_skill_type",
        )

    if search:
        skills = list_active_skills(
            db_path,
            search_query=search,
            skill_type=None if stype == "All" else stype,
            limit=300,
        )
    else:
        skills = load_active_skills_cached(
            db_path_str,
            version_key,
            skill_type=None if stype == "All" else stype,
            limit=300,
        )
    if not skills:
        st.info("No standardized IT skills match your filter.")
        return

    df_rows = [
        {
            "Preferred Label": s["preferred_label"],
            "Skill Type": s["skill_type"],
            "Reuse Level": s.get("reuse_level") or "N/A",
            "Alternate Labels": ", ".join((s.get("alt_labels") or [])[:4]),
            "Source": s["source_attribution"],
        }
        for s in skills
    ]
    st.caption(f"Showing {len(skills)} standardized IT skill(s) (limit 300).")
    st.dataframe(pd.DataFrame(df_rows), use_container_width=True, hide_index=True)


@st.fragment
def _render_quality_validation_fragment(db_path_str: str, version_key: str = "") -> None:
    """Display active taxonomy missing-value, duplicate, and optional read-only CSV inspection."""
    q = load_taxonomy_quality_cached(db_path_str, version_key)
    dataset = load_active_dataset_cached(db_path_str)

    render_kpi_grid(
        [
            KpiCardSpec(
                label="IT Occupations",
                value=str(q["occupations_count"]),
                note=f"Duplicates: {q['duplicate_occupation_titles']}",
                tone="default",
            ),
            KpiCardSpec(
                label="Normalized Skills",
                value=str(q["skills_count"]),
                note=f"Duplicates: {q['duplicate_skill_labels']}",
                tone="cyan",
            ),
            KpiCardSpec(
                label="Skill Relations",
                value=str(q["total_relations"]),
                note=f"Essential: {q['essential_relations']} · Optional: {q['optional_relations']}",
                tone="emerald",
            ),
            KpiCardSpec(
                label="Missing-Field Audits",
                value=str(q["missing_nco_2015_code"] + q["missing_skill_description"]),
                note=(
                    f"NCO missing: {q['missing_nco_2015_code']} · "
                    f"Desc missing: {q['missing_skill_description']}"
                ),
                tone="amber",
            ),
        ]
    )

    if dataset:
        st.caption(
            f"Active Version: {dataset['dataset_name']} ({dataset['version_tag']}) · "
            f"Source: {dataset['source_name']} · License: {dataset['license_name']}"
        )

    st.markdown("#### Column Completeness & Validation Audit")
    audit_rows = [
        {"Check": "Active IT Occupations", "Count": q["occupations_count"], "Status": "Valid"},
        {
            "Check": "Duplicate Occupation Titles",
            "Count": q["duplicate_occupation_titles"],
            "Status": "Pass" if q["duplicate_occupation_titles"] == 0 else "Review",
        },
        {
            "Check": "Duplicate Preferred Skill Labels",
            "Count": q["duplicate_skill_labels"],
            "Status": "Pass" if q["duplicate_skill_labels"] == 0 else "Review",
        },
        {
            "Check": "Occupations Missing NCO-2015 Code",
            "Count": q["missing_nco_2015_code"],
            "Status": "Info",
        },
        {
            "Check": "Occupations Without Alternate Labels",
            "Count": q["missing_occ_alt_labels"],
            "Status": "Info",
        },
        {
            "Check": "Skills Missing Description",
            "Count": q["missing_skill_description"],
            "Status": "Info",
        },
    ]
    st.dataframe(pd.DataFrame(audit_rows), use_container_width=True, hide_index=True)

    st.markdown("#### Safe Read-Only CSV Inspector (Does Not Modify Database)")
    sample_csv = st.file_uploader(
        "Inspect any external ESCO or dataset CSV safely (preview & missing/duplicate check only)",
        type=["csv"],
        key="cl_exp_csv_inspector",
    )
    if sample_csv is not None:
        try:
            df_csv = pd.read_csv(sample_csv, nrows=5000)
            st.success(
                f"Inspected `{sample_csv.name}`: {len(df_csv)} row(s) sampled, "
                f"{len(df_csv.columns)} column(s), "
                f"{int(df_csv.duplicated().sum())} duplicate row(s)."
            )
            col_stats = [
                {
                    "Column": str(col),
                    "Dtype": str(df_csv[col].dtype),
                    "Missing": int(df_csv[col].isna().sum()),
                    "Unique": int(df_csv[col].nunique(dropna=True)),
                }
                for col in df_csv.columns
            ]
            st.dataframe(pd.DataFrame(col_stats), use_container_width=True, hide_index=True)
            st.dataframe(df_csv.head(20), use_container_width=True, hide_index=True)
        except Exception as exc:
            st.error(f"Could not parse CSV safely: {exc}")


def render_explorer_page() -> None:
    """Render Module 9 searchable Reference Taxonomy & Skills Explorer."""
    settings = get_runtime_settings()
    user = require_page_access(
        get_db_target(settings),
        allowed_roles=("user", "admin"),
        resource="ui:explorer",
    )
    if user is None:
        return

    render_hero(
        title="India IT Reference Data Explorer",
        subtitle=(
            "Browse the standardized ESCO ICT + NCO-2015 Indian IT occupation graph and "
            "verified skill dictionary. These profiles represent structured career reference "
            "standards — never external job advertisements."
        ),
        badge_text="Module 9 · Reference Taxonomy Only",
    )

    db_str = db_target_cache_key(settings)
    dataset = load_active_dataset_cached(db_str)
    version_key = active_dataset_version_tag(dataset)
    counts = load_taxonomy_counts_cached(db_str, version_key)
    st.markdown(build_reference_dataset_badge_html(dataset, counts), unsafe_allow_html=True)

    active_exp_tab = render_lazy_tabs(
        [
            "IT Occupations (ESCO + NCO-2015)",
            "Standardized IT Skills",
            "Dataset Quality & Validation",
        ],
        key="cl_explorer_active_tab",
        label="Explorer sections",
    )
    if active_exp_tab == "IT Occupations (ESCO + NCO-2015)":
        _render_occupation_explorer_fragment(db_str, version_key)
    elif active_exp_tab == "Standardized IT Skills":
        _render_skill_explorer_fragment(db_str, version_key)
    elif active_exp_tab == "Dataset Quality & Validation":
        _render_quality_validation_fragment(db_str, version_key)
