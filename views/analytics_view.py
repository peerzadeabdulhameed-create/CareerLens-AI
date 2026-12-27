"""CareerLens AI — Refined, Student-Friendly & Academically Explainable Career Analytics."""

from __future__ import annotations

from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from careerlens.analytics.career_analytics_charts import (
    build_algorithm_contribution_figure,
    build_career_potential_figure,
    build_learning_progress_figure,
    build_skill_coverage_donut_figure,
    build_technical_skill_radar_figure,
)
from careerlens.constants import IT_CATEGORY_NAMES
from careerlens.db.repositories import load_user_workspace_bundle
from careerlens.nlp.intelligence import compute_career_readiness
from careerlens.nlp.matcher import SCORE_DISCLAIMER
from careerlens.ui.components import build_skeleton_cards_html, esc
from careerlens.ui.runtime import (
    SESSION_SELECTED_RESUME_ID,
    active_dataset_version_tag,
    db_target_cache_key,
    get_db_target,
    get_runtime_settings,
    load_active_dataset_cached,
    load_occupation_detail_cached,
    load_occupations_by_category_cached,
    require_page_access,
    set_request_scoped_notifications,
)
from views.recommendations_view import _rebuild_extraction_model

_PLOTLY_CLEAN_CONFIG: dict[str, Any] = {
    "displayModeBar": False,
    "responsive": True,
}

_ICON_HEADER = (
    '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M3 3v18h18"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/></svg>'
)
_ICON_TARGET = (
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5"/></svg>'
)
_ICON_LAYERS = (
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="m12 2 9 4.5-9 4.5-9-4.5Z"/><path d="m3 12 9 4.5 9-4.5"/><path d="m3 17.5 9 4.5 9-4.5"/></svg>'
)
_ICON_BRIEFCASE = (
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>'
)
_ICON_BULB = (
    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M9 18h6"/><path d="M10 22h4"/><path d="M15.09 14c.18-.98.65-1.74 1.41-2.5A4.65 4.65 0 0 0 18 8 6 6 0 0 0 6 8c0 1 .23 2.23 1.5 3.5A4.61 4.61 0 0 1 8.91 14"/></svg>'
)


def _render_plotly_clean(fig: go.Figure, key: str) -> None:
    """Render a Plotly figure with toolbar disabled and hover preserved."""
    st.plotly_chart(fig, width="stretch", config=_PLOTLY_CLEAN_CONFIG, key=key)


def _render_card_header(title: str, subtitle: str, badge_text: str = "") -> None:
    """Render standardized clean white card header with optional right pill badge."""
    badge_html = f'<span class="cl-an-pill">{esc(badge_text)}</span>' if badge_text else ""
    st.markdown(
        '<div class="cl-an-card-head">'
        "<div>"
        f'<h3 class="cl-an-card-title">{esc(title)}</h3>'
        f'<p class="cl-an-card-sub">{esc(subtitle)}</p>'
        "</div>"
        f"{badge_html}"
        "</div>",
        unsafe_allow_html=True,
    )


def _render_empty_box(title: str, body: str) -> None:
    """Render calm lavender dashed empty state inside an analytics card."""
    st.markdown(
        f'<div class="cl-an-empty"><strong>{esc(title)}</strong>{esc(body)}</div>',
        unsafe_allow_html=True,
    )


def _render_summary_cards(
    *,
    readiness_score: float | None,
    identified_skills_count: int,
    best_match_title: str,
    best_match_score: float | None,
) -> None:
    """Render the 3 compact summary KPI cards matching real student progress."""
    readiness_val = f"{readiness_score:.0f}/100" if readiness_score is not None else "--"
    skills_val = str(int(identified_skills_count))
    match_val = best_match_title if best_match_title else "No resume analyzed"
    match_sub = (
        f'<div class="cl-an-kpi-sub">{best_match_score:.1f}% alignment</div>'
        if best_match_score is not None
        else '<div class="cl-an-kpi-sub">Upload resume to rank roles</div>'
    )

    st.markdown(
        '<div class="cl-an-kpi-grid">'
        '<div class="cl-an-kpi-card">'
        f'<span class="cl-an-kpi-icon" aria-hidden="true">{_ICON_TARGET}</span>'
        '<div class="cl-an-kpi-body">'
        f'<div class="cl-an-kpi-value">{esc(readiness_val)}</div>'
        '<div class="cl-an-kpi-label">Career Readiness</div>'
        "</div>"
        "</div>"
        '<div class="cl-an-kpi-card">'
        f'<span class="cl-an-kpi-icon" aria-hidden="true">{_ICON_LAYERS}</span>'
        '<div class="cl-an-kpi-body">'
        f'<div class="cl-an-kpi-value">{esc(skills_val)}</div>'
        '<div class="cl-an-kpi-label">Identified Skills</div>'
        "</div>"
        "</div>"
        '<div class="cl-an-kpi-card">'
        f'<span class="cl-an-kpi-icon" aria-hidden="true">{_ICON_BRIEFCASE}</span>'
        '<div class="cl-an-kpi-body">'
        f'<div class="cl-an-kpi-value cl-an-kpi-value--role">{esc(match_val)}</div>'
        '<div class="cl-an-kpi-label">Best Career Match</div>'
        f"{match_sub}"
        "</div>"
        "</div>"
        "</div>",
        unsafe_allow_html=True,
    )


def render_analytics_page() -> None:
    """Render refined 5-graph Career Analytics dashboard backed strictly by real database records."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    user = require_page_access(
        db_target,
        allowed_roles=("user", "admin"),
        resource="ui:analytics",
    )
    if user is None:
        return

    # 1. Clean Minimal Header
    st.markdown(
        '<header class="cl-an-header">'
        f'<span class="cl-an-header-icon" aria-hidden="true">{_ICON_HEADER}</span>'
        "<div>"
        '<h1 class="cl-an-title">Career Analytics</h1>'
        '<p class="cl-an-subtitle">Understand your skills. Shape your future.</p>'
        "</div>"
        "</header>",
        unsafe_allow_html=True,
    )
    loading_slot = st.empty()
    loading_slot.markdown(build_skeleton_cards_html(3), unsafe_allow_html=True)

    raw_widget_sel = st.session_state.get("cl_analytics_resume_sel")
    raw_sess_sel = st.session_state.get(SESSION_SELECTED_RESUME_ID)
    raw_pref = raw_widget_sel if raw_widget_sel is not None else raw_sess_sel
    preferred_rid = (
        raw_pref
        if (not isinstance(raw_pref, bool) and isinstance(raw_pref, int) and raw_pref > 0)
        else None
    )

    workspace = load_user_workspace_bundle(
        db_target,
        actor=user,
        target_user_id=user.id,
        include_profile=True,
        include_resumes=True,
        include_resume_bundle=True,
        preferred_resume_id=preferred_rid,
        only_successful_resume=True,
        include_resume_text=True,
        include_resume_extraction=True,
        include_resume_recommendations=True,
        include_roadmap_items=True,
        include_assessments=True,
        assessments_limit=25,
        include_notifications=(user.role != "admin"),
    )
    if user.role != "admin":
        set_request_scoped_notifications(db_target, user, workspace["notifications"])
    resumes = [
        r for r in workspace["resumes"] if r["extraction_status"] == "success"
    ]
    db_str = db_target_cache_key(settings)
    version_key = active_dataset_version_tag(load_active_dataset_cached(db_str))
    occupations = load_occupations_by_category_cached(db_str, None, version_key)
    profile = workspace["profile"]
    roadmap_items = workspace["roadmap_items"]
    assessments = workspace["assessments"]

    selected_rid: int | None = None
    recommendations: list[dict[str, Any]] = []
    candidate_skills: list[str] = [
        str(s).strip() for s in (profile.get("self_assessed_skills") or []) if str(s).strip()
    ]
    extraction_dict: dict[str, Any] | None = None
    resume_text = ""

    # Compact selector controls
    loading_slot.empty()
    if resumes:
        ids = [int(r["id"]) for r in resumes]
        labels = {
            int(r["id"]): f"{r['original_filename']} ({str(r['uploaded_at'])[:10]})"
            for r in resumes
        }
        pref = workspace["selected_resume_id"]
        default_idx = ids.index(pref) if pref in ids else 0
        if "cl_analytics_resume_sel" in st.session_state and st.session_state["cl_analytics_resume_sel"] not in ids:
            st.session_state.pop("cl_analytics_resume_sel", None)

        if len(resumes) > 1:
            sel_col1, sel_col2 = st.columns([1.15, 1.35], gap="medium")
            with sel_col1:
                selected_rid = st.selectbox(
                    "Analyzed Resume",
                    options=ids,
                    index=default_idx,
                    format_func=lambda rid: labels[rid],
                    key="cl_analytics_resume_sel",
                )
        else:
            selected_rid = ids[0]
            sel_col2 = st.container()

        st.session_state[SESSION_SELECTED_RESUME_ID] = selected_rid
        if selected_rid == workspace["selected_resume_id"]:
            resume_bundle = workspace["resume_bundle"]
        else:
            resume_bundle = load_user_workspace_bundle(
                db_target,
                actor=user,
                target_user_id=user.id,
                include_resume_bundle=True,
                resume_id=selected_rid,
                include_resume_text=True,
                include_resume_extraction=True,
                include_resume_recommendations=True,
            )["resume_bundle"]
        recommendations = resume_bundle["recommendations"]
        extraction_dict = resume_bundle["extraction"]
        resume_text = resume_bundle["resume_text"] or ""
        if extraction_dict:
            det_names = [
                str(s.get("display_name") or s.get("canonical_label") or "").strip()
                for s in (extraction_dict.get("extracted_skills") or [])
            ]
            # Deduplicate case-insensitively while preserving readable order
            dedup_map: dict[str, str] = {}
            for sk in [*det_names, *candidate_skills]:
                if sk and sk.casefold() not in dedup_map:
                    dedup_map[sk.casefold()] = sk
            candidate_skills = list(dedup_map.values())
    else:
        sel_col2 = st.container()

    role_pool = (
        [
            {"id": int(r["occupation_id"]), "title": str(r["occupation_title"])}
            for r in sorted(
                recommendations,
                key=lambda item: float(item.get("overall_match_score") or 0.0),
                reverse=True,
            )
        ]
        if recommendations
        else [{"id": int(o["id"]), "title": str(o["title"])} for o in occupations]
    )

    selected_occ_id: int | None = None
    selected_rec: dict[str, Any] | None = None
    if role_pool:
        role_ids = [r["id"] for r in role_pool]
        role_labels = {r["id"]: r["title"] for r in role_pool}
        with sel_col2:
            selected_occ_id = st.selectbox(
                "Target Career",
                options=role_ids,
                format_func=lambda oid: role_labels[oid],
                key="cl_analytics_target_role",
            )
        selected_rec = next(
            (r for r in recommendations if int(r["occupation_id"]) == selected_occ_id),
            recommendations[0] if recommendations else None,
        )

    occ_detail = (
        load_occupation_detail_cached(db_str, selected_occ_id, version_key)
        if selected_occ_id is not None
        else None
    )

    # Best Career Match & Real Career Readiness
    top_rec = (
        max(recommendations, key=lambda r: float(r.get("overall_match_score") or 0.0))
        if recommendations
        else None
    )
    ext_model = (
        _rebuild_extraction_model(extraction_dict, resume_text=resume_text)
        if extraction_dict and resume_text.strip()
        else None
    )
    readiness_report = compute_career_readiness(
        extraction=ext_model,
        resume_text=resume_text,
        target_rec=top_rec,
        experience_level=str(profile.get("experience_level") or "fresher"),
        self_assessed_skills=candidate_skills,
        assessments=assessments,
        roadmap_items=roadmap_items,
    )
    readiness_val = float(readiness_report.score) if (resumes or candidate_skills) else None

    # 2. Three Compact Summary Cards
    _render_summary_cards(
        readiness_score=readiness_val,
        identified_skills_count=len(candidate_skills),
        best_match_title=str(top_rec["occupation_title"]) if top_rec else "",
        best_match_score=float(top_rec["overall_match_score"]) if top_rec else None,
    )

    # 3. Graph 1 — Your Career Potential (Full Width)
    with st.container(key="cl_an_card_potential"):
        fig_pot, pot_meta = build_career_potential_figure(recommendations, max_roles=5)
        badge_txt = f"Top {pot_meta['count']} matches" if pot_meta["count"] else "No matches yet"
        _render_card_header(
            "Your Career Potential",
            "Top career alignment scores sorted highest to lowest (0–100 scale)",
            badge_text=badge_txt,
        )
        if fig_pot is not None:
            _render_plotly_clean(fig_pot, key="cl_an_fig_potential")
            st.markdown(
                '<div class="cl-an-insight">'
                f'<span class="cl-an-insight-dot" aria-hidden="true">{_ICON_BULB}</span>'
                f"<span>{esc(pot_meta['insight'])}</span>"
                "</div>",
                unsafe_allow_html=True,
            )
        else:
            _render_empty_box(
                "Upload your resume to unlock Top 5 career matches",
                "Analyze a PDF or TXT resume in Resume & Skills to calculate personalized role alignment scores.",
            )

    # 4. Graph 2 (Skill Coverage Donut) & Graph 3 (Technical Skill Strength Radar) Side by Side
    matched_override = tuple(str(s) for s in (selected_rec.get("matched_skills") or ())) if selected_rec else ()
    target_role_name = str(
        (occ_detail or {}).get("title")
        or (selected_rec or {}).get("occupation_title")
        or "Selected Career"
    )

    col_donut, col_radar = st.columns(2, gap="medium")
    with col_donut:
        with st.container(key="cl_an_card_donut"):
            fig_donut, donut_meta = build_skill_coverage_donut_figure(
                occ_detail,
                candidate_skills,
                matched_override=matched_override,
            )
            _render_card_header(
                "Skill Coverage",
                f"Requirements for {target_role_name}",
                badge_text=(
                    f"{donut_meta['total']} unique skills" if donut_meta["total"] else ""
                ),
            )
            if fig_donut is not None:
                _render_plotly_clean(fig_donut, key="cl_an_fig_donut")
            else:
                _render_empty_box(
                    "No skill requirements mapped",
                    "Select a target career with mapped technical skill requirements to inspect matched vs. missing skills.",
                )

    with col_radar:
        with st.container(key="cl_an_card_radar"):
            fig_radar, radar_df = build_technical_skill_radar_figure(
                occ_detail,
                candidate_skills,
                matched_override=matched_override,
            )
            _render_card_header(
                "Technical Skill Strength",
                "Required-skill coverage by category (hover for exact counts)",
                badge_text=f"{len(radar_df)} categories" if not radar_df.empty else "",
            )
            if fig_radar is not None:
                _render_plotly_clean(fig_radar, key="cl_an_fig_radar")
            else:
                _render_empty_box(
                    "No category breakdown available",
                    "Category coverage appears automatically once a career with skill requirements is selected.",
                )

    # 5. Graph 4 — How Your Career Match Works (Full Width Explainable AI)
    with st.container(key="cl_an_card_algo"):
        fig_algo, algo_stats = build_algorithm_contribution_figure(selected_rec)
        score_badge = (
            f"Final Alignment: {algo_stats['final_score']:.1f} / 100"
            if selected_rec
            else "Weights: 55% · 20% · 25%"
        )
        _render_card_header(
            "How Your Career Match Works",
            f"Transparent scoring formula — {target_role_name}" if selected_rec else "Explainable hybrid recommendation weights",
            badge_text=score_badge,
        )

        w_col, earn_col = st.columns([1.0, 1.15], gap="large")
        with w_col:
            st.markdown(
                """
                <div class="cl-weight-bar" aria-label="Algorithm maximum weights: 55% Essential Skills, 20% Optional Skills, 25% TF-IDF Similarity">
                  <div class="cl-weight-seg cl-weight-seg--ess">55%</div>
                  <div class="cl-weight-seg cl-weight-seg--opt">20%</div>
                  <div class="cl-weight-seg cl-weight-seg--tfidf">25%</div>
                </div>
                <div class="cl-weight-legend">
                  <div class="cl-weight-row">
                    <span class="cl-weight-name"><span class="cl-weight-swatch" style="background:#7C3AED;"></span>Essential Skills</span>
                    <strong>55% max</strong>
                  </div>
                  <div class="cl-weight-row">
                    <span class="cl-weight-name"><span class="cl-weight-swatch" style="background:#9D6FF2;"></span>Optional Skills</span>
                    <strong>20% max</strong>
                  </div>
                  <div class="cl-weight-row">
                    <span class="cl-weight-name"><span class="cl-weight-swatch" style="background:#AC8AEB;"></span>TF-IDF Text Similarity</span>
                    <strong>25% max</strong>
                  </div>
                </div>
                <div class="cl-weight-note">
                  Maximum algorithm weights (55% + 20% + 25% = 100%), not earned scores.
                </div>
                """,
                unsafe_allow_html=True,
            )

        with earn_col:
            if fig_algo is not None:
                _render_plotly_clean(fig_algo, key="cl_an_fig_algo")
            else:
                _render_empty_box(
                    "Earned point breakdown pending resume",
                    "Analyze a resume to see your exact earned points across Essential Skills (55), Optional Skills (20), and TF-IDF Similarity (25).",
                )

    # 6. Graph 5 — Your Learning Progress (Full Width, Real Milestones Only)
    with st.container(key="cl_an_card_progress"):
        fig_prog, prog_meta = build_learning_progress_figure(
            roadmap_items,
            target_occupation_id=selected_occ_id,
        )
        if prog_meta["state"] == "active":
            prog_badge = f"{prog_meta['completed_count']} of {prog_meta['total_items']} completed"
            prog_sub = f"Recorded completions for {prog_meta['scope_title']}"
        elif prog_meta["state"] == "no_completions":
            prog_badge = f"0 of {prog_meta['total_items']} completed"
            prog_sub = f"Roadmap active for {prog_meta['scope_title']}"
        else:
            prog_badge = "Not started"
            prog_sub = "Chronological milestone completions from your learning roadmap"

        _render_card_header("Your Learning Progress", prog_sub, badge_text=prog_badge)
        if fig_prog is not None:
            _render_plotly_clean(fig_prog, key="cl_an_fig_progress")
        elif prog_meta["state"] == "no_completions":
            _render_empty_box(
                f"{prog_meta['total_items']} milestones queued — 0 completed yet",
                f"You currently have {prog_meta['in_progress_count']} milestone(s) in progress. Mark a milestone as Completed in Learning Roadmap to record real progress over time.",
            )
        else:
            _render_empty_box(
                "No learning roadmap started yet",
                "Generate your phased roadmap in Learning Roadmap to track real milestone completions across dates.",
            )

    # 7. Optional Collapsed Academic Methodology Section (for instructors & evaluation)
    with st.expander("Academic AI/ML Methodology & Reference Taxonomy Details", expanded=False):
        st.markdown(
            f"""
**Hybrid Occupation Alignment Formula (`tfidf-skill-hybrid-v1.0`):**

`Alignment Score = 100 × (0.55 × Essential Skill Coverage + 0.20 × Optional Skill Coverage + 0.25 × TF-IDF Cosine Similarity)`

- **Essential & Optional Skill Coverage:** Deterministic normalized matching (`exact`, `ESCO alternative label`, and verified `IT alias`) against deduplicated ESCO v1.2.1 + India IT skills.
- **TF-IDF Text Similarity:** L2-normalized Scikit-learn TF-IDF vectorization over role descriptions and resume corpus, bounded strictly to `[0, 1]`.
- **Active Reference Dataset:** **{len(occupations)}** active IT roles across **{len(IT_CATEGORY_NAMES)}** India IT categories (separate from live job vacancies).
- **Important Interpretation Note:** {SCORE_DISCLAIMER}
            """
        )
        if selected_rec:
            audit_df = pd.DataFrame(
                [
                    {
                        "Component": "Essential Skills",
                        "Max Weight": "55%",
                        "Raw Ratio": f"{algo_stats['ess_pct']:.1f}%",
                        "Earned Points": f"{algo_stats['ess_earned']:.1f} / 55.0",
                    },
                    {
                        "Component": "Optional Skills",
                        "Max Weight": "20%",
                        "Raw Ratio": f"{algo_stats['opt_pct']:.1f}%",
                        "Earned Points": f"{algo_stats['opt_earned']:.1f} / 20.0",
                    },
                    {
                        "Component": "TF-IDF Similarity",
                        "Max Weight": "25%",
                        "Raw Ratio": f"{algo_stats['tfidf_pct']:.1f}%",
                        "Earned Points": f"{algo_stats['tfidf_earned']:.1f} / 25.0",
                    },
                    {
                        "Component": "Total Alignment Score",
                        "Max Weight": "100%",
                        "Raw Ratio": "Weighted Sum",
                        "Earned Points": f"{algo_stats['final_score']:.1f} / 100.0",
                    },
                ]
            )
            st.dataframe(audit_df, width="stretch", hide_index=True)
