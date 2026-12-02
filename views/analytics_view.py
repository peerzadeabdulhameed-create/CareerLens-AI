"""Module 8: Interactive Advanced Career Intelligence Analytics Lab (5-Tab Workspace)."""

from __future__ import annotations

import importlib.util
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from careerlens.analytics.advanced_charts import (
    build_3d_career_comparison_figure,
    build_alignment_waterfall_figure,
    build_career_opportunity_matrix_figure,
    build_career_path_sankey_figure,
    build_career_skill_heatmap_figure,
    build_enhanced_knowledge_graph_figure,
    build_india_it_job_map_figure,
    build_learning_progress_sunburst_figure,
    build_readiness_timeline_figure,
    build_skill_coverage_radar_pct_figure,
    build_skill_demand_treemap_figure,
)
from careerlens.analytics.charts import (
    build_category_distribution_figure,
    build_experience_level_distribution_figure,
    build_market_demand_skills_figure,
    build_score_decomposition_figure,
    build_skill_gap_comparison_figure,
    build_vacancy_city_distribution_figure,
    build_verified_salary_range_figure,
    build_work_mode_pie_figure,
)
from careerlens.constants import INDIAN_IT_HUBS, IT_CATEGORY_NAMES
from careerlens.db.repositories import (
    get_occupation_detail,
    get_resume_extraction,
    get_user_career_profile,
    list_active_skills,
    list_learning_roadmap_items,
    list_readiness_history,
    list_skill_assessments,
    list_user_recommendations,
    list_user_resumes,
)
from careerlens.nlp.intelligence import summarize_market_skills
from careerlens.nlp.matcher import SCORE_DISCLAIMER
from careerlens.providers.base import NormalizedVacancy
from careerlens.providers.manager import (
    get_vacancy_analytics_summary,
    list_cached_vacancies,
)
from careerlens.security.audit import utc_now_iso
from careerlens.ui.components import KpiCardSpec, render_hero, render_kpi_grid
from careerlens.ui.runtime import (
    SESSION_SELECTED_RESUME_ID,
    get_runtime_settings,
    load_occupations_by_category_cached,
    require_page_access,
)

_HAS_KALEIDO = importlib.util.find_spec("kaleido") is not None


def _render_chart_card(
    fig: go.Figure | None,
    *,
    csv_df: pd.DataFrame | None = None,
    filename_prefix: str = "careerlens_chart",
    key_suffix: str = "chart",
    empty_message: str = "Insufficient verified data to render this chart.",
) -> None:
    """Render a responsive Plotly chart with PNG toolbar export and scoped CSV export."""
    if fig is None:
        st.info(empty_message)
        return

    config = {
        "displaylogo": False,
        "responsive": True,
        "toImageButtonOptions": {
            "format": "png",
            "filename": filename_prefix,
            "scale": 2,
        },
    }
    st.plotly_chart(fig, use_container_width=True, config=config)

    exp_cols = st.columns([2, 1.5] if _HAS_KALEIDO else [2, 2])
    if csv_df is not None and not csv_df.empty:
        with exp_cols[0]:
            st.download_button(
                "Export Chart CSV",
                data=csv_df.to_csv(index=False).encode("utf-8"),
                file_name=f"{filename_prefix}.csv",
                mime="text/csv",
                key=f"cl_dl_csv_{key_suffix}",
            )
    with exp_cols[1]:
        if _HAS_KALEIDO:
            png_bytes = fig.to_image(format="png", scale=2)
            st.download_button(
                "Download PNG",
                data=png_bytes,
                file_name=f"{filename_prefix}.png",
                mime="image/png",
                key=f"cl_dl_png_{key_suffix}",
            )
        else:
            st.caption("PNG export: use the Plotly camera icon above the chart.")


@st.fragment
def _render_overview_tab(
    recommendations: list[dict[str, Any]],
    selected_rec: dict[str, Any] | None,
    occupations: list[dict[str, Any]],
    top_k: int,
) -> None:
    """Tab 1: Career Overview (Waterfall + Matched vs Missing + Score Decomposition + Taxonomy)."""
    if recommendations:
        c1, c2 = st.columns(2, gap="large")
        with c1:
            wf = build_alignment_waterfall_figure(selected_rec)
            if wf is not None:
                _render_chart_card(
                    wf[0],
                    csv_df=wf[1],
                    filename_prefix="alignment_waterfall",
                    key_suffix="overview_wf",
                )
        with c2:
            fig_scores = build_score_decomposition_figure(recommendations, top_k=top_k)
            score_df = pd.DataFrame(
                [
                    {
                        "Role": r["occupation_title"],
                        "Domain": r["category_name"],
                        "Alignment": r["overall_match_score"],
                        "Essential (55%)": round(float(r["essential_coverage"]) * 55.0, 2),
                        "Optional (20%)": round(float(r["optional_coverage"]) * 20.0, 2),
                        "TF-IDF (25%)": round(float(r["tfidf_similarity"]) * 25.0, 2),
                    }
                    for r in recommendations[:top_k]
                ]
            )
            _render_chart_card(
                fig_scores,
                csv_df=score_df,
                filename_prefix="alignment_decomposition",
                key_suffix="overview_decomp",
            )

        fig_skills = build_skill_gap_comparison_figure(recommendations, top_k=top_k)
        gap_df = pd.DataFrame(
            [
                {
                    "Role": r["occupation_title"],
                    "Matched Skills": len(r.get("matched_skills") or []),
                    "Missing Essential": len(r.get("missing_essential_skills") or []),
                    "Missing Optional": len(r.get("missing_optional_skills") or []),
                }
                for r in recommendations[:top_k]
            ]
        )
        _render_chart_card(
            fig_skills,
            csv_df=gap_df,
            filename_prefix="matched_vs_missing_skills",
            key_suffix="overview_skills",
        )
        st.caption(SCORE_DISCLAIMER)
    else:
        st.info(
            "Upload and analyze a selectable-text resume in **Resume & Skills** to unlock "
            "personalized Career Alignment Waterfall and Skill Gap charts."
        )

    st.subheader("IT Reference Taxonomy Coverage (88 Roles · 18 India IT Domains)")
    fig_tax = build_category_distribution_figure(occupations)
    tax_df = pd.DataFrame([{"Domain": o["category_name"], "Role": o["title"]} for o in occupations])
    _render_chart_card(
        fig_tax,
        csv_df=tax_df,
        filename_prefix="india_it_taxonomy_distribution",
        key_suffix="overview_tax",
        empty_message="No active IT reference occupations loaded yet.",
    )


def render_analytics_page() -> None:
    """Render Module 8 Advanced Career Intelligence Analytics Lab across 5 interactive tabs."""
    settings = get_runtime_settings()
    user = require_page_access(
        settings.db_path,
        allowed_roles=("user", "admin"),
        resource="ui:analytics",
    )
    if user is None:
        return

    render_hero(
        title="Career Analytics & Interactive Graphs",
        subtitle=(
            "Analyze alignment factor contributions (55% essential · 20% optional · 25% TF-IDF), "
            "explore career-skill matrices, trace readiness progress over time, and inspect live "
            "Indian IT market demand cleanly."
        ),
        badge_text="Module 8 · Advanced Career Intelligence Analytics Lab",
    )

    resumes = [
        r
        for r in list_user_resumes(settings.db_path, actor=user, target_user_id=user.id)
        if r["extraction_status"] == "success"
    ]
    occupations = load_occupations_by_category_cached(str(settings.db_path), None)
    profile = get_user_career_profile(settings.db_path, actor=user, target_user_id=user.id)
    vacancy_summary = get_vacancy_analytics_summary(settings.db_path)
    sal_stats = vacancy_summary.get("verified_salary_stats")
    roadmap_items = list_learning_roadmap_items(
        settings.db_path, actor=user, target_user_id=user.id
    )
    readiness_hist = list_readiness_history(
        settings.db_path, actor=user, target_user_id=user.id, limit=30
    )
    assessments = list_skill_assessments(settings.db_path, actor=user, target_user_id=user.id)

    render_kpi_grid(
        [
            KpiCardSpec(
                label="Analyzed Resumes",
                value=str(len(resumes)),
                note="User-scoped records",
                tone="cyan",
            ),
            KpiCardSpec(
                label="Active IT Reference Roles",
                value=str(len(occupations)),
                note="Across 18 India IT categories",
                tone="emerald",
            ),
            KpiCardSpec(
                label="Cached Active Vacancies",
                value=str(int(vacancy_summary.get("total_active_vacancies") or 0)),
                note="Genuine provider cache only",
                tone="cyan",
            ),
            KpiCardSpec(
                label="Verified INR Salaries",
                value=str(int(sal_stats["verified_count"])) if sal_stats else "0",
                note="Predicted pay suppressed",
                tone="emerald" if sal_stats else "amber",
            ),
        ]
    )

    # Shared Workspace Controls
    selected_rid: int | None = None
    recommendations: list[dict[str, Any]] = []
    candidate_skills: list[str] = list(profile.get("self_assessed_skills") or [])
    analysis_ts = utc_now_iso()

    if resumes:
        ids = [int(r["id"]) for r in resumes]
        labels = {
            int(r["id"]): f"#{r['id']} · {r['original_filename']} ({r['uploaded_at']})"
            for r in resumes
        }
        pref = st.session_state.get(SESSION_SELECTED_RESUME_ID)
        default_idx = ids.index(pref) if pref in ids else 0
        c_s1, c_s2, c_s3 = st.columns([1.4, 1.4, 1.0])
        with c_s1:
            selected_rid = st.selectbox(
                "Analyzed Resume",
                options=ids,
                index=default_idx,
                format_func=lambda rid: labels[rid],
                key="cl_analytics_resume_sel",
            )
            st.session_state[SESSION_SELECTED_RESUME_ID] = selected_rid
        recommendations = list_user_recommendations(
            settings.db_path, actor=user, resume_id=selected_rid
        )
        ext = get_resume_extraction(settings.db_path, actor=user, resume_id=selected_rid)
        if ext:
            res_row = next((r for r in resumes if int(r["id"]) == selected_rid), None)
            if res_row:
                analysis_ts = str(res_row["uploaded_at"])
            det_names = [
                str(s.get("display_name") or s.get("canonical_label"))
                for s in (ext.get("extracted_skills") or [])
            ]
            candidate_skills = list(dict.fromkeys([*det_names, *candidate_skills]))
    else:
        c_s2, c_s3 = st.columns([1.8, 1.0])

    # Shared Target Career Selector (supports both recommendations & full taxonomy fallback)
    role_pool = (
        [{"id": int(r["occupation_id"]), "title": r["occupation_title"]} for r in recommendations]
        if recommendations
        else [{"id": int(o["id"]), "title": o["title"]} for o in occupations]
    )
    selected_occ_id: int | None = None
    selected_rec: dict[str, Any] | None = None
    top_k = 8

    if role_pool:
        role_ids = [r["id"] for r in role_pool]
        role_labels = {r["id"]: r["title"] for r in role_pool}
        with c_s2:
            selected_occ_id = st.selectbox(
                "Target IT Career Role",
                options=role_ids,
                format_func=lambda oid: role_labels[oid],
                key="cl_analytics_target_role",
            )
        selected_rec = next(
            (r for r in recommendations if int(r["occupation_id"]) == selected_occ_id),
            recommendations[0] if recommendations else None,
        )
    if len(recommendations) > 3:
        with c_s3:
            top_k = int(
                st.slider(
                    "Roles to Compare",
                    min_value=3,
                    max_value=min(15, len(recommendations)),
                    value=min(8, len(recommendations)),
                    key="cl_analytics_top_k",
                )
            )
    elif recommendations:
        top_k = len(recommendations)
    st.caption(
        f"Analytics timestamp: `{analysis_ts}` · Alignment reflects keyword/taxonomy overlap, "
        "not hiring guarantees or verified proficiency."
    )

    occ_detail = (
        get_occupation_detail(settings.db_path, selected_occ_id)
        if selected_occ_id is not None
        else None
    )

    tab_ov, tab_sk, tab_path, tab_prog, tab_mkt = st.tabs(
        [
            "Career Overview",
            "Skill Intelligence",
            "Career Path Explorer",
            "Learning Progress",
            "Market Intelligence",
        ]
    )

    with tab_ov:
        _render_overview_tab(recommendations, selected_rec, occupations, top_k)

    with tab_sk:
        radar_res = build_skill_coverage_radar_pct_figure(occ_detail, candidate_skills)
        if radar_res is not None:
            _render_chart_card(
                radar_res[0],
                csv_df=radar_res[1],
                filename_prefix="skill_coverage_radar",
                key_suffix="sk_radar",
            )
        else:
            st.info(
                "Select a target career with skill mappings to inspect category coverage radar."
            )

        st.subheader("Career × Skill Requirement & Gap Heatmap")
        hm_cat = st.selectbox(
            "Filter Heatmap Skill Category",
            options=[
                "All",
                "Programming Languages",
                "Databases & SQL",
                "Frameworks & APIs",
                "Cloud & Infrastructure",
                "DevOps & Containers",
                "Core IT & Domain Skills",
            ],
            key="cl_analytics_hm_cat",
        )
        target_ids = (
            [int(r["occupation_id"]) for r in recommendations[:top_k]]
            if recommendations
            else [int(o["id"]) for o in occupations[:8]]
        )
        hm_details = [
            det for oid in target_ids if (det := get_occupation_detail(settings.db_path, oid))
        ]
        hm_res = build_career_skill_heatmap_figure(
            hm_details,
            candidate_skills,
            category_filter=hm_cat,
        )
        if hm_res is not None:
            _render_chart_card(
                hm_res[0],
                csv_df=hm_res[1],
                filename_prefix="career_skill_heatmap",
                key_suffix="sk_heatmap",
            )
            with st.expander("Inspect Heatmap Evidence Table", expanded=False):
                st.dataframe(hm_res[1], use_container_width=True, hide_index=True)
        else:
            st.info("No matching skills found for this category filter across selected careers.")

    with tab_path:
        g_filter = st.selectbox(
            "Filter Network Nodes",
            options=["All", "Matched Only", "Missing Essential"],
            key="cl_analytics_kg_filter",
        )
        related_titles = [
            str(r["occupation_title"])
            for r in recommendations
            if selected_occ_id is not None and int(r["occupation_id"]) != selected_occ_id
        ][:4]
        in_prog = [
            str(it["skill_name"]) for it in roadmap_items if it.get("status") == "in_progress"
        ]
        comp_sk = [str(it["skill_name"]) for it in roadmap_items if it.get("status") == "completed"]

        kg_res = build_enhanced_knowledge_graph_figure(
            occ_detail,
            related_roles=related_titles,
            matched_skills=candidate_skills,
            in_progress_skills=in_prog,
            completed_skills=comp_sk,
            status_filter=g_filter,
            db_path=settings.db_path,
        )
        if kg_res is not None:
            _render_chart_card(
                kg_res[0],
                csv_df=kg_res[1],
                filename_prefix="career_knowledge_graph",
                key_suffix="path_kg",
            )
        else:
            st.info("Select an IT occupation to explore the Career Knowledge Network.")

        sankey_res = build_career_path_sankey_figure(
            recommendations, candidate_skills, top_k=min(6, top_k)
        )
        if sankey_res is not None:
            _render_chart_card(
                sankey_res[0],
                csv_df=sankey_res[1],
                filename_prefix="career_path_sankey",
                key_suffix="path_sankey",
            )
        else:
            st.info(
                "Upload a resume in **Resume & Skills** to trace how your detected skills branch "
                "across IT categories and matching career roles."
            )

        cached_vacs_for_3d = list_cached_vacancies(settings.db_path, limit=150)
        show_3d = st.checkbox(
            "Show Optional 3D Career Explorer (Plotly Interactive Scatter3D)",
            value=False,
            key="cl_analytics_show_3d",
        )
        if show_3d:
            fig3d = build_3d_career_comparison_figure(
                recommendations, cached_vacs_for_3d, top_k=top_k
            )
            if fig3d is not None:
                _render_chart_card(
                    fig3d[0],
                    csv_df=fig3d[1],
                    filename_prefix="career_3d_comparison",
                    key_suffix="path_3d",
                )
            else:
                st.info("At least 2 career recommendations are required for 3D comparison.")

    with tab_prog:
        tl_res = build_readiness_timeline_figure(
            readiness_hist, roadmap_items=roadmap_items, assessments=assessments
        )
        if tl_res is not None:
            _render_chart_card(
                tl_res[0],
                csv_df=tl_res[1],
                filename_prefix="readiness_progress_timeline",
                key_suffix="prog_tl",
            )
            if len(readiness_hist) < 2:
                st.caption(
                    "Showing your current saved baseline snapshot. Additional points appear as you "
                    "revisit your Dashboard, complete assessments, or update resumes."
                )
        else:
            st.info(
                "No readiness history snapshots stored yet. Visit **Dashboard** after uploading a "
                "resume or complete a Skill Assessment in **Profile & Roadmap** to record your "
                "baseline."
            )

        goal_title = (
            str(roadmap_items[0]["occupation_title"])
            if roadmap_items
            else str((occ_detail or {}).get("title") or profile.get("target_category_name") or "")
        )
        sb_res = build_learning_progress_sunburst_figure(goal_title, roadmap_items)
        if sb_res is not None:
            _render_chart_card(
                sb_res[0],
                csv_df=sb_res[1],
                filename_prefix="learning_progress_sunburst",
                key_suffix="prog_sb",
            )
        else:
            st.info(
                "No saved learning roadmap milestones yet. Generate your phased plan in **Profile "
                "& Roadmap** to visualize progress by skill category."
            )

    with tab_mkt:
        cached_all = list_cached_vacancies(settings.db_path, limit=250)
        mf1, mf2, mf3, mf4 = st.columns(4)
        with mf1:
            mkt_dom = st.selectbox(
                "Domain / Keyword Filter",
                options=["All", *IT_CATEGORY_NAMES],
                key="cl_mkt_dom_filter",
            )
        with mf2:
            mkt_city = st.selectbox(
                "City Filter",
                options=["All", *INDIAN_IT_HUBS],
                key="cl_mkt_city_filter",
            )
        with mf3:
            mkt_exp = st.selectbox(
                "Experience Tier",
                options=["All", "Internship / Fresher", "Experienced"],
                key="cl_mkt_exp_filter",
            )
        with mf4:
            mkt_type = st.selectbox(
                "Work Type",
                options=["All", "Remote", "Onsite / Hybrid"],
                key="cl_mkt_type_filter",
            )

        filtered_vacs: list[NormalizedVacancy] = []
        for vac in cached_all:
            hay = f"{vac.title} {vac.description_snippet} {vac.category_tag or ''}".lower()
            if mkt_dom != "All":
                dom_kw = mkt_dom.lower().replace(" development", "").replace(" and qa", "")
                if dom_kw not in hay:
                    continue
            if (
                mkt_city != "All"
                and mkt_city.lower() not in (vac.city or vac.location_raw or "").lower()
            ):
                continue
            is_fresher_hit = any(
                t in hay for t in ("intern", "fresher", "trainee", "graduate", "junior", "0-2")
            )
            if mkt_exp == "Internship / Fresher" and not is_fresher_hit:
                continue
            if mkt_exp == "Experienced" and is_fresher_hit:
                continue
            if mkt_type == "Remote" and not vac.is_remote:
                continue
            if mkt_type == "Onsite / Hybrid" and vac.is_remote:
                continue
            filtered_vacs.append(vac)

        latest_fetch = max((v.fetched_at or "" for v in filtered_vacs), default="N/A")
        st.caption(
            f"External Market Cache (`job_vacancies`, separated strictly from ESCO taxonomy) · "
            f"Filtered Sample Size: {len(filtered_vacs)} of {len(cached_all)} · "
            f"Latest Sync: {latest_fetch or 'N/A'}"
        )

        vocab_labels = [
            str(s["preferred_label"]) for s in list_active_skills(settings.db_path, limit=350)
        ]

        c_m1, c_m2 = st.columns(2, gap="large")
        with c_m1:
            map_res = build_india_it_job_map_figure(filtered_vacs)
            _render_chart_card(
                map_res[0] if map_res else None,
                csv_df=map_res[1] if map_res else None,
                filename_prefix="india_it_job_map",
                key_suffix="mkt_map",
                empty_message=(
                    "No city-mapped Indian IT vacancies match the active filters. Run a live "
                    "search in **Indian IT Job Search** (`jobsforce`) to populate city markers."
                ),
            )
        with c_m2:
            tm_res = build_skill_demand_treemap_figure(filtered_vacs, vocab_labels)
            _render_chart_card(
                tm_res[0] if tm_res else None,
                csv_df=tm_res[1] if tm_res else None,
                filename_prefix="it_skill_demand_treemap",
                key_suffix="mkt_tm",
                empty_message="Fetch live vacancies to render IT Skill Demand Treemap.",
            )

        opp_res = build_career_opportunity_matrix_figure(
            recommendations, filtered_vacs, top_k=top_k
        )
        if opp_res is not None:
            _render_chart_card(
                opp_res[0],
                csv_df=opp_res[1],
                filename_prefix="career_opportunity_matrix",
                key_suffix="mkt_opp",
            )
            st.caption(
                "Opportunity Matrix: X = TF-IDF+ESCO alignment (0–100); Y = % of filtered "
                "genuine vacancies matching role title/skills; bubble size = listing count."
            )
        else:
            st.info(
                "Career Opportunity Matrix requires both an analyzed resume and cached external "
                "vacancies."
            )

        c_m3, c_m4 = st.columns(2, gap="large")
        with c_m3:
            by_city_filtered = [
                {"city": str(v.city or v.location_raw or "India"), "vacancy_count": 1}
                for v in filtered_vacs
            ]
            city_agg: dict[str, int] = {}
            for item in by_city_filtered:
                c_name = item["city"]
                city_agg[c_name] = city_agg.get(c_name, 0) + 1
            fig_city = build_vacancy_city_distribution_figure(
                [{"city": k, "vacancy_count": cnt} for k, cnt in city_agg.items()]
            )
            _render_chart_card(
                fig_city,
                csv_df=pd.DataFrame([{"City": k, "Listings": cnt} for k, cnt in city_agg.items()]),
                filename_prefix="city_vacancy_counts",
                key_suffix="mkt_city",
                empty_message="No cached city records match the active filter.",
            )
        with c_m4:
            fig_mode = build_work_mode_pie_figure(filtered_vacs)
            _render_chart_card(
                fig_mode,
                filename_prefix="work_mode_split",
                key_suffix="mkt_mode",
                empty_message="Remote vs. onsite split requires active vacancy listings.",
            )

        c_m5, c_m6 = st.columns(2, gap="large")
        with c_m5:
            top_mkt_skills = summarize_market_skills(filtered_vacs, vocab_labels, top_n=12)
            fig_mkt_sk = build_market_demand_skills_figure(top_mkt_skills)
            _render_chart_card(
                fig_mkt_sk,
                csv_df=pd.DataFrame(top_mkt_skills, columns=["Skill", "Mentions"])
                if top_mkt_skills
                else None,
                filename_prefix="top_market_skills",
                key_suffix="mkt_sk",
                empty_message="No skill demand mentions detected for active filters.",
            )
        with c_m6:
            fig_exp = build_experience_level_distribution_figure(filtered_vacs)
            _render_chart_card(
                fig_exp,
                filename_prefix="experience_tier_signals",
                key_suffix="mkt_exp",
                empty_message="Experience distribution requires active vacancy records.",
            )

        verified_vacs = [
            v
            for v in filtered_vacs
            if v.salary_verified and v.salary_currency == "INR" and v.salary_period == "annual"
        ]
        fig_sal = build_verified_salary_range_figure(verified_vacs)
        if fig_sal is not None:
            _render_chart_card(
                fig_sal,
                csv_df=pd.DataFrame(
                    [
                        {
                            "Title": v.title,
                            "City": v.city or v.location_raw,
                            "Min INR": v.salary_min,
                            "Max INR": v.salary_max,
                        }
                        for v in verified_vacs
                    ]
                ),
                filename_prefix="verified_inr_salaries",
                key_suffix="mkt_sal",
            )
            if sal_stats:
                st.caption(
                    f"Verified Annual INR Average Range ({sal_stats['verified_count']} listings): "
                    f"INR {sal_stats['avg_min_inr']:,.0f} - {sal_stats['avg_max_inr']:,.0f}"
                )
        else:
            st.info(
                "Salary distribution chart suppressed: zero active vacancies contain "
                "non-predicted, verified annual INR compensation bounds."
            )
