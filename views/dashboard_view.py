"""Module 1, 2 & 9: Reference-Aligned Animated SaaS Dashboard Backed by Real SQLite Data."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components

from careerlens.db.repositories import (
    get_occupation_detail,
    load_user_workspace_bundle,
    save_readiness_snapshot,
)
from careerlens.nlp.intelligence import compute_career_readiness
from careerlens.nlp.skill_extractor import classify_skill_category
from careerlens.providers.manager import (
    list_cached_vacancies,
    score_vacancy_skill_overlap,
)
from careerlens.ui.components import (
    KpiCardSpec,
    build_circular_progress_svg,
    build_kpi_grid_html,
    build_skeleton_cards_html,
    build_skill_bar_list_html,
    build_top_matches_list_html,
    build_vacancy_card_html,
    esc,
    load_asset_data_uri,
)
from careerlens.ui.runtime import (
    active_dataset_version_tag,
    consume_flash_message,
    db_target_cache_key,
    get_db_target,
    get_runtime_settings,
    load_active_dataset_cached,
    load_occupation_detail_cached,
    load_taxonomy_counts_cached,
    require_page_access,
    set_request_scoped_notifications,
)
from views.recommendations_view import _rebuild_extraction_model

_WELCOME_STAGE_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "careerlens" / "ui" / "welcome_stage"
)
_careerlens_welcome_stage = components.declare_component(
    "careerlens_welcome_stage",
    path=str(_WELCOME_STAGE_DIR),
)


def _navigate_to(route_key: str) -> None:
    """Safely switch Streamlit multipage route when registered in app.py."""
    pages = st.session_state.get("_cl_nav_pages")
    if isinstance(pages, dict) and route_key in pages:
        st.switch_page(pages[route_key])
    else:
        st.info("Use the left navigation sidebar to open this workspace section.")


def _compute_skill_coverage_bars(
    db_path: Path,
    top_rec: dict[str, Any] | None,
    extracted_skills: list[dict[str, Any]],
    *,
    db_cache_key: str = "",
    version_tag: str = "",
) -> list[tuple[str, float]]:
    """Compute real IT skill-category coverage ratios against target role or taxonomy baseline."""
    if top_rec is None and not extracted_skills:
        return []

    det_cats: dict[str, int] = {}
    if top_rec is not None:
        for s in top_rec.get("matched_skills") or []:
            c_n = classify_skill_category(str(s), str(s), "")
            det_cats[c_n] = det_cats.get(c_n, 0) + 1
    else:
        for s in extracted_skills:
            lbl = str(s.get("display_name") or s.get("canonical_label") or "")
            c_n = classify_skill_category(lbl, lbl, str(s.get("skill_type") or ""))
            det_cats[c_n] = det_cats.get(c_n, 0) + 1

    req_cats: dict[str, int] = {}
    if top_rec is not None:
        occ_detail = (
            load_occupation_detail_cached(db_cache_key, int(top_rec["occupation_id"]), version_tag)
            if db_cache_key
            else get_occupation_detail(db_path, int(top_rec["occupation_id"]))
        )
        if occ_detail:
            for s_item in (occ_detail.get("essential_skills") or []) + (
                occ_detail.get("optional_skills") or []
            ):
                c_n = classify_skill_category(
                    str(s_item.get("preferred_label") or ""),
                    str(s_item.get("preferred_label") or ""),
                    str(s_item.get("skill_type") or ""),
                )
                req_cats[c_n] = req_cats.get(c_n, 0) + 1

    if not req_cats:
        total = max(1, sum(det_cats.values()))
        return [
            (cat, min(100.0, (cnt / total) * 100.0))
            for cat, cnt in sorted(det_cats.items(), key=lambda kv: -kv[1])[:4]
        ]

    bars: list[tuple[str, float]] = []
    for cat, req_cnt in sorted(req_cats.items(), key=lambda kv: -kv[1])[:4]:
        pct = min(100.0, (det_cats.get(cat, 0) / max(1, req_cnt)) * 100.0)
        bars.append((cat, pct))
    return bars


def _build_learning_progress_area_figure(
    readiness_history: list[dict[str, Any]],
    roadmap_items: list[dict[str, Any]],
) -> go.Figure:
    """Render smooth lavender-purple area line chart of real readiness or milestone progress."""
    if readiness_history:
        ordered = list(reversed(readiness_history[-6:]))
        x_vals = [f"Snap {idx + 1}" for idx in range(len(ordered))]
        y_vals = [round(float(row["readiness_score"]), 1) for row in ordered]
        y_title = "Readiness (%)"
    elif roadmap_items:
        p1 = [r for r in roadmap_items if int(r["phase_order"]) == 1]
        p2 = [r for r in roadmap_items if int(r["phase_order"]) != 1]
        done_p1 = sum(1 for r in p1 if r["status"] == "completed")
        done_p2 = sum(1 for r in p2 if r["status"] == "completed")
        x_vals = ["Start", "Phase 1", "Phase 2"]
        y_vals = [
            0.0,
            round((done_p1 / max(1, len(p1))) * 100.0, 1),
            round(((done_p1 + done_p2) / max(1, len(roadmap_items))) * 100.0, 1),
        ]
        y_title = "Completion (%)"
    else:
        x_vals = ["Start", "Resume", "Roadmap"]
        y_vals = [0.0, 0.0, 0.0]
        y_title = "Progress (%)"

    fig = go.Figure(
        data=[
            go.Scatter(
                x=x_vals,
                y=y_vals,
                mode="lines+markers",
                line=dict(color="#7C3AED", width=3, shape="spline"),
                marker=dict(size=8, color="#FFFFFF", line=dict(color="#7C3AED", width=2.5)),
                fill="tozeroy",
                fillcolor="rgba(124, 58, 237, 0.14)",
                hovertemplate="%{x}: %{y:.1f}%<extra></extra>",
            )
        ]
    )
    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#FAF8FF",
        font=dict(color="#17143D", size=11),
        margin=dict(l=38, r=14, t=18, b=30),
        height=205,
        xaxis=dict(showgrid=False, zeroline=False),
        yaxis=dict(
            title=y_title,
            range=[0, 105],
            gridcolor="#E5E0F3",
            zeroline=False,
        ),
    )
    return fig


def render_dashboard_page() -> None:
    """Render reference-matched Phase 8 Career Intelligence Dashboard."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    user = require_page_access(
        db_target,
        allowed_roles=("user", "admin"),
        resource="ui:dashboard",
    )
    if user is None:
        return

    flash = consume_flash_message()
    if flash:
        st.success(flash)

    # Render static welcome shell & skeleton immediately before DB reads (no private user data).
    with st.container(key="cl_welcome_card"):
        col_w_left, col_w_right = st.columns([1.22, 0.98], vertical_alignment="center")
        with col_w_left:
            st.markdown(
                '<h1 class="cl-welcome-title">Welcome back</h1>'
                '<p class="cl-welcome-sub">'
                "Discover. Plan. Grow. — Your AI-powered career companion."
                "</p>",
                unsafe_allow_html=True,
            )
            b_res, b_exp = st.columns(2)
            with b_res:
                if st.button(
                    "Analyze Resume",
                    type="primary",
                    use_container_width=True,
                    key="cl_qa_resume",
                ):
                    _navigate_to("resume")
            with b_exp:
                if st.button(
                    "Explore Careers →",
                    use_container_width=True,
                    key="cl_qa_careers",
                ):
                    _navigate_to("recommendations")
        with col_w_right:
            _careerlens_welcome_stage(key="cl_welcome_3d_stage", default=None)

    loading_slot = st.empty()
    loading_slot.markdown(build_skeleton_cards_html(4), unsafe_allow_html=True)

    db_str = db_target_cache_key(settings)
    dataset = load_active_dataset_cached(db_str)
    version_key = active_dataset_version_tag(dataset)
    counts = load_taxonomy_counts_cached(db_str, version_key)
    workspace = load_user_workspace_bundle(
        db_target,
        actor=user,
        target_user_id=user.id,
        include_profile=True,
        include_resumes=True,
        include_resume_bundle=True,
        include_resume_text=True,
        include_resume_extraction=True,
        include_resume_recommendations=True,
        include_roadmap_items=True,
        include_assessments=True,
        assessments_limit=25,
        include_applications=True,
        include_readiness_history=True,
        readiness_history_limit=6,
        include_notifications=(user.role != "admin"),
    )
    if user.role != "admin":
        set_request_scoped_notifications(db_target, user, workspace["notifications"])
    resumes = workspace["resumes"]
    career_profile = workspace["profile"]
    roadmap_items = workspace["roadmap_items"]
    assessments = workspace["assessments"]
    applications = workspace["applications"]
    readiness_history = workspace["readiness_history"]

    latest_resume = resumes[0] if resumes else None
    resume_bundle = workspace["resume_bundle"]
    extraction = resume_bundle["extraction"] if latest_resume else None
    resume_text = (resume_bundle["resume_text"] or "") if latest_resume else ""
    recommendations = resume_bundle["recommendations"] if latest_resume else []
    cached_vacancies = list_cached_vacancies(db_target, limit=25)
    top_rec = recommendations[0] if recommendations else None
    loading_slot.empty()

    # Compute real readiness, matches & progress
    ext_model = (
        _rebuild_extraction_model(extraction, resume_text=resume_text)
        if extraction
        else None
    )
    readiness = compute_career_readiness(
        extraction=ext_model,
        resume_text=resume_text,
        target_rec=top_rec,
        experience_level=str(career_profile.get("experience_level") or "fresher"),
        self_assessed_skills=career_profile.get("self_assessed_skills") or (),
        assessments=assessments,
        roadmap_items=roadmap_items,
    )
    if top_rec is not None:
        cur_resume_id = int(latest_resume["id"]) if latest_resume else None
        cur_occ_id = (
            int(readiness.target_occupation_id)
            if readiness.target_occupation_id is not None
            else None
        )
        cur_score_rounded = round(float(readiness.score), 2)
        latest_snap = readiness_history[0] if readiness_history else None
        is_duplicate = (
            latest_snap is not None
            and int(latest_snap["user_id"]) == int(user.id)
            and (
                (int(latest_snap["resume_id"]) if latest_snap["resume_id"] is not None else None)
                == cur_resume_id
            )
            and (
                (
                    int(latest_snap["occupation_id"])
                    if latest_snap["occupation_id"] is not None
                    else None
                )
                == cur_occ_id
            )
            and round(float(latest_snap["readiness_score"]), 2) == cur_score_rounded
        )
        if not is_duplicate:
            new_snap = save_readiness_snapshot(
                db_target,
                actor=user,
                target_user_id=user.id,
                resume_id=cur_resume_id,
                occupation_id=readiness.target_occupation_id,
                readiness_score=readiness.score,
                required_cov=readiness.factors[0].raw_score_pct / 100.0,
                optional_cov=readiness.factors[1].raw_score_pct / 100.0,
                project_score=readiness.factors[2].raw_score_pct / 100.0,
                experience_score=readiness.factors[3].raw_score_pct / 100.0,
                completeness_score=readiness.factors[4].raw_score_pct / 100.0,
                explanation={"text": readiness.explanation_text},
            )
            readiness_history = [new_snap, *readiness_history][:6]

    extracted_skills = (extraction.get("extracted_skills") or []) if extraction else []
    missing_ess_n = len(top_rec.get("missing_essential_skills") or []) if top_rec else 0
    done_rm = sum(1 for item in roadmap_items if item["status"] == "completed")
    rm_pct = round((done_rm / len(roadmap_items)) * 100.0) if roadmap_items else 0

    candidate_names = [
        str(s.get("display_name") or s.get("canonical_label")) for s in extracted_skills
    ]
    matching_jobs = [(v, score_vacancy_skill_overlap(v, candidate_names)) for v in cached_vacancies]
    matched_job_count = (
        sum(1 for _, m in matching_jobs if len(m) > 0) if candidate_names else len(cached_vacancies)
    )

    # 2. Four Icon Metric Cards Matching Reference
    st.markdown(
        build_kpi_grid_html(
            [
                KpiCardSpec(
                    label="Career Readiness",
                    value=f"{readiness.score:.0f}%",
                    note=f"Target: {readiness.target_role_title[:26]}",
                    tone="emerald" if readiness.score >= 60 else "cyan",
                    icon="target",
                ),
                KpiCardSpec(
                    label="Detected Skills",
                    value=str(len(extracted_skills)),
                    note=(
                        f"{missing_ess_n} essential gap(s)"
                        if top_rec
                        else "Upload resume to scan"
                    ),
                    tone="cyan",
                    icon="layers",
                ),
                KpiCardSpec(
                    label="Career Matches",
                    value=str(len(recommendations)),
                    note=(
                        f"{top_rec['occupation_title'][:26]}"
                        if top_rec
                        else f"{counts.get('occupations', 0)} active IT roles"
                    ),
                    tone="cyan",
                    icon="briefcase",
                ),
                KpiCardSpec(
                    label="Learning Progress",
                    value=f"{rm_pct}%",
                    note=f"{done_rm} / {len(roadmap_items)} milestones",
                    tone="emerald" if done_rm > 0 else "cyan",
                    icon="grad",
                ),
            ]
        ),
        unsafe_allow_html=True,
    )

    # 3. 3-Column Bento Grid: Readiness Ring | Skill Coverage Bars | Matches + Next Step + Robot
    c_ring, c_bars, c_side = st.columns([0.92, 1.04, 1.06], gap="medium")

    with c_ring:
        readiness_status = (
            "Strong Readiness"
            if readiness.score >= 75
            else ("Good Progress" if readiness.score >= 45 else "Early Stage")
        )
        ring_svg = build_circular_progress_svg(
            readiness.score, readiness_status, readiness.target_role_title
        )
        st.markdown(
            '<div class="cl-card">'
            '<div class="cl-card-header"><h3 class="cl-card-title">Career Readiness</h3></div>'
            f"{ring_svg}"
            f'<div class="cl-disclaimer">{esc(readiness.disclaimer)}</div>'
            "</div>",
            unsafe_allow_html=True,
        )
        with st.expander("Score Breakdown", expanded=False):
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Factor": f.name,
                            "Weight (%)": f.weight_pct,
                            "Score (%)": f.raw_score_pct,
                            "Points": f.weighted_points,
                        }
                        for f in readiness.factors
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )

    with c_bars:
        coverage_items = _compute_skill_coverage_bars(
            db_target,
            top_rec,
            extracted_skills,
            db_cache_key=db_str,
            version_tag=version_key,
        )
        st.markdown(
            '<div class="cl-card">'
            '<div class="cl-card-header"><h3 class="cl-card-title">Skill Coverage</h3>'
            '<span class="cl-badge cl-badge-cyan">Taxonomy Fit</span></div>'
            f"{build_skill_bar_list_html(coverage_items)}"
            '<div class="cl-disclaimer">Coverage shows domain overlap, not proficiency.</div>'
            "</div>",
            unsafe_allow_html=True,
        )

    with c_side:
        st.markdown(
            '<div class="cl-card">'
            '<div class="cl-card-header"><h3 class="cl-card-title">Top Career Matches</h3></div>'
            f"{build_top_matches_list_html(recommendations)}"
            '<div class="cl-disclaimer">'
            "Taxonomy skill &amp; text alignment only — not a hiring probability."
            "</div>"
            "</div>",
            unsafe_allow_html=True,
        )

        upcoming = [r for r in roadmap_items if r["status"] != "completed"]
        next_step_txt = (
            f"Next milestone: {upcoming[0]['skill_name']} (~{upcoming[0]['estimated_hours']} hrs)."
            if upcoming
            else (
                readiness.improvement_opportunities[0]
                if readiness.improvement_opportunities
                else "Generate your Learning Roadmap milestones for priority gaps."
            )
        )
        st.markdown(
            '<div class="cl-card" style="padding:0.9rem 1.05rem;">'
            '<div class="cl-card-header" style="margin-bottom:0.25rem;">'
            '<h3 class="cl-card-title" style="font-size:0.95rem;">Your Next Step</h3>'
            '<span class="cl-badge cl-badge-cyan">Roadmap</span></div>'
            f'<div class="cl-kpi-note">{esc(next_step_txt)}</div>'
            "</div>",
            unsafe_allow_html=True,
        )
        if st.button(
            "View Roadmap →", type="primary", use_container_width=True, key="cl_qa_roadmap"
        ):
            _navigate_to("roadmap")

        robot_uri = load_asset_data_uri(
            str(settings.project_root / "assets" / "coach_robot_mascot.webp")
        )
        robot_img = (
            f'<img class="cl-robot-img" src="{robot_uri}" alt="CareerLens AI assistant mascot" />'
            if robot_uri
            else ""
        )
        st.markdown(
            '<div class="cl-robot-card">'
            f"{robot_img}"
            "<div>"
            '<div class="cl-card-title" style="font-size:0.96rem;">AI Career Coach</div>'
            '<div class="cl-kpi-note">'
            "Get personalized career, project, and learning advice grounded in your workspace."
            "</div></div></div>",
            unsafe_allow_html=True,
        )
        if st.button("Chat Now →", type="primary", use_container_width=True, key="cl_qa_coach"):
            _navigate_to("coach")

    # 4. Bottom Row: Your Learning Progress Chart + Quick Actions
    c_prog, c_quick = st.columns([1.8, 1.0], gap="medium")
    with c_prog:
        st.markdown(
            '<div class="cl-card" style="padding-bottom:0.35rem;">'
            '<div class="cl-card-header"><h3 class="cl-card-title">Your Learning Progress</h3>'
            f'<span class="cl-badge cl-badge-cyan">{rm_pct}% Complete</span></div>'
            "</div>",
            unsafe_allow_html=True,
        )
        st.plotly_chart(
            _build_learning_progress_area_figure(readiness_history, roadmap_items),
            use_container_width=True,
        )

    with c_quick:
        st.markdown(
            '<div class="cl-card">'
            '<div class="cl-card-header"><h3 class="cl-card-title">Quick Actions</h3></div>'
            "</div>",
            unsafe_allow_html=True,
        )
        q1, q2 = st.columns(2)
        with q1:
            if st.button("Analyze Resume", key="cl_quick_res", use_container_width=True):
                _navigate_to("resume")
            if st.button("Practice Interview", key="cl_quick_int", use_container_width=True):
                _navigate_to("interview")
        with q2:
            if st.button("Find Career Path", key="cl_quick_path", use_container_width=True):
                _navigate_to("recommendations")
            if st.button("Search Jobs", key="cl_quick_jobs", use_container_width=True):
                _navigate_to("jobs")

    # Verified Market Snapshot (strict real cached listings only — zero invented jobs)
    if cached_vacancies:
        st.markdown(
            f"**Opportunities Snapshot** · {matched_job_count} active matched listing(s) · "
            f"{len(applications)} tracked"
        )
        top_vacs = sorted(
            matching_jobs,
            key=lambda pair: (-len(pair[1]), pair[0].title.lower()),
        )[:2]
        vc1, vc2 = st.columns(2, gap="medium")
        for idx, (vac, matched) in enumerate(top_vacs):
            with vc1 if idx == 0 else vc2:
                st.markdown(
                    build_vacancy_card_html(
                        vac,
                        matched_skills=matched,
                        freshness_label="CACHED REAL SNAPSHOT",
                    ),
                    unsafe_allow_html=True,
                )
    else:
        st.info(
            "No cached external job listings stored yet. Open **Jobs** to search "
            "live Indian IT openings."
        )


if __name__ == "__main__":
    render_dashboard_page()
