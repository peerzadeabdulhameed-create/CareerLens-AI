"""Modules 5 & 6: Explainable IT Career Recommendations & Side-by-Side Skill Gap Analysis."""

from __future__ import annotations

from typing import Any

import streamlit as st

from careerlens.analytics.charts import (
    build_career_knowledge_graph_figure,
    build_skill_category_radar_figure,
)
from careerlens.db.repositories import (
    list_learning_roadmap_items,
    load_user_workspace_bundle,
    save_learning_roadmap_items,
    upsert_user_career_profile,
)
from careerlens.nlp.intelligence import (
    build_career_comparison_table,
    classify_missing_skill_priorities,
)
from careerlens.nlp.matcher import (
    SCORE_DISCLAIMER,
    WEIGHT_ESSENTIAL,
    WEIGHT_OPTIONAL,
    WEIGHT_TFIDF,
)
from careerlens.nlp.skill_extractor import (
    ExtractedEducation,
    ExtractedExperience,
    ExtractedSkill,
    ResumeExtractionResult,
    classify_skill_category,
    extract_certifications_and_projects,
    extract_contact_signals,
    extract_experience,
    extract_structured_projects,
    merge_self_assessed_skills,
    segment_resume_lines,
)
from careerlens.providers.manager import (
    get_vacancy_analytics_summary_cached,
    list_cached_vacancies,
)
from careerlens.ui.components import (
    KpiCardSpec,
    build_recommendation_card_html,
    build_skeleton_cards_html,
    esc,
    render_hero,
    render_kpi_grid,
    render_lazy_tabs,
    wifi_loading_overlay,
)
from careerlens.ui.runtime import (
    SESSION_SELECTED_RESUME_ID,
    active_dataset_version_tag,
    db_target_cache_key,
    get_career_matcher_cached,
    get_db_target,
    get_runtime_settings,
    get_skill_vocabulary_cached,
    load_active_dataset_cached,
    load_occupation_detail_cached,
    load_occupations_by_category_cached,
    require_page_access,
    resolve_cached_db_target,
    set_request_scoped_notifications,
)


def _rebuild_extraction_model(
    ext: dict[str, Any],
    *,
    resume_text: str = "",
) -> ResumeExtractionResult:
    """Reconstruct validated Pydantic ResumeExtractionResult from stored repository dict."""
    skills = tuple(ExtractedSkill.model_validate(item) for item in ext.get("extracted_skills", []))
    education = tuple(ExtractedEducation.model_validate(ed) for ed in ext.get("education", []))
    conf = str(ext.get("overall_confidence") or "none")
    exp_conf = conf if conf in {"high", "medium", "low", "none"} else "none"

    if resume_text.strip():
        tagged = segment_resume_lines(resume_text)
        sections_detected = tuple(dict.fromkeys(sec for sec, _ in tagged))
        experience = extract_experience(tagged)
        certifications, projects = extract_certifications_and_projects(tagged)
        structured_projects = extract_structured_projects(tagged)
        contact_signals = extract_contact_signals(resume_text)
    else:
        sections_detected = tuple(str(s) for s in ext.get("sections_detected", []))
        certifications = tuple(str(c) for c in ext.get("certifications", []))
        projects = tuple(str(p) for p in ext.get("projects", []))
        structured_projects = ()
        contact_signals = None
        experience = ExtractedExperience(
            years_min=ext.get("experience_years_min"),
            years_max=ext.get("experience_years_max"),
            snippets=tuple(str(s) for s in ext.get("experience_snippets", [])),
            confidence=exp_conf,  # type: ignore[arg-type]
        )

    return ResumeExtractionResult(
        skills=skills,
        experience=experience,
        education=education,
        overall_confidence=exp_conf,  # type: ignore[arg-type]
        sections_detected=sections_detected,
        certifications=certifications,
        projects=projects,
        structured_projects=structured_projects,
        contact_signals=contact_signals,
        extractor_version=str(ext.get("extractor_version") or "careerlens-extractor-v1.0"),
    )


def _render_skill_pill_list(
    title: str,
    items: list[str] | tuple[str, ...],
    badge_cls: str,
) -> None:
    st.markdown(f"**{title} ({len(items)})**")
    if not items:
        st.caption("None in this category.")
        return
    pills = " ".join(
        f'<span class="cl-badge {badge_cls}" style="margin:2px;">{esc(x)}</span>' for x in items
    )
    st.markdown(
        f'<div class="cl-card" style="padding:0.75rem 0.9rem;">{pills}</div>',
        unsafe_allow_html=True,
    )


@st.fragment
def _render_ranked_matches_fragment(
    recommendations: list[dict[str, Any]],
    *,
    db_path_str: str = "",
    user: Any = None,
    profile: dict[str, Any] | None = None,
) -> None:
    """Interactive Module 5 ranked recommendation browser inside st.fragment."""
    categories = sorted({str(r["category_name"]) for r in recommendations})
    col_cat, col_k = st.columns([3, 1])
    with col_cat:
        cat_filter = st.selectbox(
            "Filter Matches by IT Category",
            options=["All", *categories],
            key="cl_rec_cat_filter",
        )
    with col_k:
        top_n = st.selectbox("Show Top", options=[5, 10, 15], index=1, key="cl_rec_top_n")

    filtered = [
        r for r in recommendations if cat_filter == "All" or str(r["category_name"]) == cat_filter
    ][:top_n]

    if not filtered:
        st.info("No scored matches belong to this category filter.")
        return

    for idx, rec in enumerate(filtered, start=1):
        st.markdown(build_recommendation_card_html(rec, rank=idx), unsafe_allow_html=True)
        if db_path_str and user is not None and profile is not None and idx <= 3:
            if st.button(
                f"Select Career Goal: {rec['category_name']}",
                key=f"cl_rec_goal_btn_{rec['occupation_id']}_{idx}",
            ):
                upsert_user_career_profile(
                    resolve_cached_db_target(db_path_str),
                    actor=user,
                    target_user_id=user.id,
                    target_category_name=str(rec["category_name"]),
                    preferred_city=str(profile.get("preferred_city") or "Bengaluru"),
                    remote_preference=str(profile.get("remote_preference") or "hybrid"),
                    experience_level=str(profile.get("experience_level") or "fresher"),
                    weekly_study_hours=int(profile.get("weekly_study_hours") or 10),
                    self_assessed_skills=list(profile.get("self_assessed_skills") or []),
                    career_goal_note=f"Target role: {rec['occupation_title']}",
                )
                st.success(
                    f"Saved career goal: {rec['category_name']} ({rec['occupation_title']})."
                )
        explanation = rec.get("explanation") or {}
        summary = explanation.get("summary_text")
        breakdown = explanation.get("score_breakdown") or {}
        exp_label = f"Inspect exact formula & skill lists for #{idx} {rec['occupation_title']}"
        with st.expander(exp_label):
            if summary:
                st.write(summary)
            if breakdown:
                st.caption(
                    f"Weighted contributions -> Essential: "
                    f"{breakdown.get('essential_component', 0)} pts | Optional: "
                    f"{breakdown.get('optional_component', 0)} pts | Text Similarity: "
                    f"{breakdown.get('tfidf_component', 0)} pts"
                )
            c1, c2, c3 = st.columns(3)
            with c1:
                _render_skill_pill_list(
                    "Matched Skills",
                    rec.get("matched_skills") or [],
                    "cl-badge-emerald",
                )
            with c2:
                _render_skill_pill_list(
                    "Missing Essential",
                    rec.get("missing_essential_skills") or [],
                    "cl-badge-amber",
                )
            with c3:
                _render_skill_pill_list(
                    "Missing Optional",
                    rec.get("missing_optional_skills") or [],
                    "cl-badge-cyan",
                )


@st.fragment
def _render_skill_gap_fragment(
    *,
    db_path_str: str,
    version_tag: str,
    resume_text: str,
    extraction_dict: dict[str, Any],
    recommendations: list[dict[str, Any]],
) -> None:
    """Module 6 side-by-side target occupation skill gap comparison."""
    all_occupations = load_occupations_by_category_cached(db_path_str, None, version_tag)
    if not all_occupations:
        st.info("No active IT occupations found in reference database.")
        return

    rec_score_by_id = {
        int(r["occupation_id"]): float(r["overall_match_score"]) for r in recommendations
    }
    ordered_occs = sorted(
        all_occupations,
        key=lambda o: (-rec_score_by_id.get(int(o["id"]), -1.0), str(o["title"]).lower()),
    )
    occ_ids = [int(o["id"]) for o in ordered_occs]
    label_map = {
        int(o["id"]): (
            f"{o['title']} [{o['category_name']}]"
            + (
                f" — {rec_score_by_id[int(o['id'])]:.1f}%"
                if int(o["id"]) in rec_score_by_id
                else ""
            )
        )
        for o in ordered_occs
    }

    target_occ_id = st.selectbox(
        "Choose Any Target India IT Occupation to Compare",
        options=occ_ids,
        index=0,
        format_func=lambda oid: label_map[oid],
        key="cl_gap_target_occ",
    )

    matcher = get_career_matcher_cached(db_path_str, version_tag)
    ext_model = _rebuild_extraction_model(extraction_dict, resume_text=resume_text)
    gap = matcher.analyze_skill_gap(
        occupation_id=target_occ_id,
        resume_text=resume_text,
        extraction=ext_model,
    )
    occ_detail = load_occupation_detail_cached(db_path_str, target_occ_id, version_tag)

    if gap is None:
        st.warning("Unable to compute skill gap for selected occupation.")
        return

    render_kpi_grid(
        [
            KpiCardSpec(
                label="Target Alignment Score",
                value=f"{gap.overall_match_score:.1f}%",
                note=gap.category_name,
                tone="cyan",
            ),
            KpiCardSpec(
                label="Essential Skills Matched",
                value=f"{gap.matched_essential_count} / {gap.total_essential_count}",
                note=f"{gap.essential_coverage * 100:.0f}% core coverage",
                tone="emerald" if gap.essential_coverage >= 0.5 else "amber",
            ),
            KpiCardSpec(
                label="Missing Essential Skills",
                value=str(len(gap.missing_essential_skills)),
                note="Highest learning priority",
                tone="amber" if gap.missing_essential_skills else "emerald",
            ),
            KpiCardSpec(
                label="Optional Skills Matched",
                value=f"{gap.matched_optional_count} / {gap.total_optional_count}",
                note=f"{gap.optional_coverage * 100:.0f}% supplementary coverage",
                tone="default",
            ),
        ]
    )

    st.info(gap.explanation.get("summary_text") or SCORE_DISCLAIMER)

    col_m, col_me, col_mo = st.columns(3, gap="medium")
    with col_m:
        _render_skill_pill_list("Already Matched Skills", gap.matched_skills, "cl-badge-emerald")
    with col_me:
        _render_skill_pill_list(
            "Priority Missing Essential",
            gap.missing_essential_skills,
            "cl-badge-amber",
        )
    with col_mo:
        _render_skill_pill_list(
            "Missing Optional (Growth)",
            gap.missing_optional_skills,
            "cl-badge-cyan",
        )

    if occ_detail:
        det_cat_counts: dict[str, int] = {}
        for sk_name in gap.matched_skills:
            c_name = classify_skill_category(sk_name, sk_name, "")
            det_cat_counts[c_name] = det_cat_counts.get(c_name, 0) + 1
        req_cat_counts: dict[str, int] = {}
        for s_item in (occ_detail.get("essential_skills") or []) + (
            occ_detail.get("optional_skills") or []
        ):
            c_name = classify_skill_category(
                str(s_item.get("preferred_label") or ""),
                str(s_item.get("preferred_label") or ""),
                str(s_item.get("skill_type") or ""),
            )
            req_cat_counts[c_name] = req_cat_counts.get(c_name, 0) + 1

        c_radar, c_kg = st.columns([1, 1.2], gap="large")
        with c_radar:
            fig_radar = build_skill_category_radar_figure(det_cat_counts, req_cat_counts)
            if fig_radar is not None:
                st.plotly_chart(fig_radar, use_container_width=True)
        with c_kg:
            fig_kg = build_career_knowledge_graph_figure(
                occ_detail,
                matched_skills=gap.matched_skills,
            )
            if fig_kg is not None:
                st.plotly_chart(fig_kg, use_container_width=True)
        with st.expander("Target Occupation Reference Profile (ESCO + NCO-2015)", expanded=False):
            nco = occ_detail.get("nco_2015_code") or "N/A"
            st.caption(
                f"Reference Taxonomy · ISCO-08: {occ_detail['isco_group']} · NCO-2015: {nco} · "
                f"Source: {occ_detail['source_attribution']}"
            )
            st.write(occ_detail["description"])


def render_recommendations_page() -> None:
    """Render Module 5 (Career Recommendations) and Module 6 (Skill Gap Analysis)."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    user = require_page_access(
        db_target,
        allowed_roles=("user", "admin"),
        resource="ui:recommendations",
    )
    if user is None:
        return

    render_hero(
        title="IT Career Recommendations & Skill Gap Analysis",
        subtitle=(
            "Inspect explainable occupation alignment across all 18 India IT categories and "
            "compare your extracted profile side-by-side against any target role's essential "
            "and optional skills."
        ),
        badge_text="Modules 5 & 6 · Transparent Hybrid Scoring",
    )

    rec_slot = st.empty()
    rec_slot.markdown(build_skeleton_cards_html(4), unsafe_allow_html=True)

    db_str = db_target_cache_key(settings)
    dataset = load_active_dataset_cached(db_str)
    version_key = active_dataset_version_tag(dataset)

    raw_widget_sel = st.session_state.get("cl_rec_resume_select")
    raw_sess_sel = st.session_state.get(SESSION_SELECTED_RESUME_ID)
    raw_pref = raw_widget_sel if raw_widget_sel is not None else raw_sess_sel
    preferred_rid = (
        raw_pref
        if (not isinstance(raw_pref, bool) and isinstance(raw_pref, int) and raw_pref > 0)
        else None
    )
    want_notifs = user.role != "admin"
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
        include_notifications=want_notifs,
    )
    if want_notifs:
        set_request_scoped_notifications(db_target, user, workspace["notifications"])
    profile = workspace["profile"]
    assessed_skills = list(profile.get("self_assessed_skills") or ())
    resumes = workspace["resumes"]
    roadmap_items = workspace["roadmap_items"]
    analyzed_resumes = [r for r in resumes if r["extraction_status"] == "success"]
    rec_slot.empty()

    if not analyzed_resumes and not assessed_skills:
        st.info(
            "No successfully parsed resumes or self-assessed skills are available yet. Open "
            "**Resume & Skills** or **Profile & Roadmap** first to evaluate your India IT "
            "alignment."
        )
        return

    selected_resume_id: int | None = None
    if analyzed_resumes:
        ids = [int(r["id"]) for r in analyzed_resumes]
        labels = {
            int(r["id"]): f"#{r['id']} · {r['original_filename']} ({str(r.get('uploaded_at') or '')[:10]})"
            for r in analyzed_resumes
        }
        pref_id = workspace["selected_resume_id"]
        default_idx = ids.index(pref_id) if pref_id in ids else 0
        if (
            "cl_rec_resume_select" in st.session_state
            and st.session_state["cl_rec_resume_select"] not in ids
        ):
            st.session_state.pop("cl_rec_resume_select", None)
        selected_resume_id = st.selectbox(
            "Active Analyzed Resume",
            options=ids,
            index=default_idx,
            format_func=lambda rid: labels[rid],
            key="cl_rec_resume_select",
        )
        st.session_state[SESSION_SELECTED_RESUME_ID] = selected_resume_id

    blend_profile = False
    if assessed_skills:
        blend_profile = st.checkbox(
            f"Include {len(assessed_skills)} self-assessed skill(s) from Career Profile",
            value=not analyzed_resumes,
            key="cl_rec_blend_profile",
        )

    need_stored_recs = not (blend_profile or selected_resume_id is None)
    if selected_resume_id is not None:
        if selected_resume_id == workspace["selected_resume_id"]:
            resume_bundle = workspace["resume_bundle"]
        else:
            resume_bundle = load_user_workspace_bundle(
                db_target,
                actor=user,
                target_user_id=user.id,
                include_resume_bundle=True,
                resume_id=int(selected_resume_id),
                include_resume_text=True,
                include_resume_extraction=True,
                include_resume_recommendations=need_stored_recs,
            )["resume_bundle"]
        extraction_dict = resume_bundle["extraction"]
        resume_text = resume_bundle["resume_text"] or ""
        stored_recommendations: list[dict[str, Any]] = (
            resume_bundle["recommendations"] if need_stored_recs else []
        )
    else:
        extraction_dict = None
        resume_text = ""
        stored_recommendations = []

    if blend_profile or selected_resume_id is None:
        with wifi_loading_overlay():
            vocab = get_skill_vocabulary_cached(db_str, version_key)
            matcher = get_career_matcher_cached(db_str, version_key)
            merged_ext = merge_self_assessed_skills(
                _rebuild_extraction_model(extraction_dict, resume_text=resume_text)
                if extraction_dict
                else None,
                assessed_skills,
                vocab,
            )
            effective_text = (
                resume_text
                if resume_text.strip()
                else f"Technical skills: {', '.join(assessed_skills)}"
            )
            dynamic_recs = matcher.recommend(
                resume_text=effective_text,
                extraction=merged_ext,
                top_k=15,
                preferred_category=profile.get("target_category_name"),
            )
            recommendations = [
                {
                    "occupation_id": rec.occupation_id,
                    "occupation_title": rec.title,
                    "category_name": rec.category_name,
                    "isco_group": rec.isco_group,
                    "nco_2015_code": rec.nco_2015_code,
                    "tfidf_similarity": rec.tfidf_similarity,
                    "essential_coverage": rec.essential_coverage,
                    "optional_coverage": rec.optional_coverage,
                    "overall_match_score": rec.overall_match_score,
                    "matched_skills": list(rec.matched_skills),
                    "missing_essential_skills": list(rec.missing_essential_skills),
                    "missing_optional_skills": list(rec.missing_optional_skills),
                    "explanation": rec.explanation,
                    "model_version": rec.model_version,
                }
                for rec in dynamic_recs
            ]
            effective_ext_dict: dict[str, Any] = {
                "extracted_skills": [s.model_dump() for s in merged_ext.skills],
                "education": [e.model_dump() for e in merged_ext.education],
                "experience_years_min": merged_ext.experience.years_min,
                "experience_years_max": merged_ext.experience.years_max,
                "experience_snippets": list(merged_ext.experience.snippets),
                "overall_confidence": merged_ext.overall_confidence,
                "extractor_version": merged_ext.extractor_version,
            }
            effective_resume_text = effective_text
    else:
        recommendations = stored_recommendations
        effective_ext_dict = extraction_dict or {}
        effective_resume_text = resume_text

    st.caption(
        f"Formula: 100 × ({WEIGHT_ESSENTIAL:.2f} × Essential Coverage + "
        f"{WEIGHT_OPTIONAL:.2f} × Optional Coverage + {WEIGHT_TFIDF:.2f} × TF-IDF Text Overlap). "
        f"{SCORE_DISCLAIMER}"
    )

    if roadmap_items:
        done_n = sum(1 for item in roadmap_items if item["status"] == "completed")
        st.caption(
            f"Active Learning Roadmap Progress: {done_n}/{len(roadmap_items)} milestone(s) "
            "completed — manage items inside **Profile & Roadmap**."
        )

    active_rec_tab = render_lazy_tabs(
        [
            "Ranked IT Recommendations",
            "Side-by-Side Skill Gap Analysis",
            "Missing Skill Priority Engine",
            "Side-by-Side Career Comparison",
        ],
        key="cl_recommendations_active_tab",
        label="Recommendation sections",
    )

    if active_rec_tab == "Ranked IT Recommendations":
        if not recommendations:
            st.warning("No recommendations were stored for this profile.")
        else:
            _render_ranked_matches_fragment(
                recommendations,
                db_path_str=db_str,
                user=user,
                profile=profile,
            )

    elif active_rec_tab == "Side-by-Side Skill Gap Analysis":
        if not effective_ext_dict or not effective_resume_text:
            st.warning("Extracted text and skills are unavailable for this resume.")
        else:
            _render_skill_gap_fragment(
                db_path_str=db_str,
                version_tag=version_key,
                resume_text=effective_resume_text,
                extraction_dict=effective_ext_dict,
                recommendations=recommendations,
            )

    elif active_rec_tab == "Missing Skill Priority Engine":
        if not recommendations:
            st.info("Generate recommendations first to inspect prioritized missing skills.")
        else:
            top_rec = recommendations[0]
            cached_vacs = list_cached_vacancies(db_target, limit=40)
            prio_items = classify_missing_skill_priorities(
                db_target,
                missing_essential=top_rec.get("missing_essential_skills") or [],
                missing_optional=top_rec.get("missing_optional_skills") or [],
                vacancies=cached_vacs,
                experience_level=str(profile.get("experience_level") or "fresher"),
            )
            st.caption(
                f"Prioritized missing skills for #{1}: **{top_rec['occupation_title']}** "
                f"combining ESCO importance, cross-role demand, and cached market mentions."
            )
            if not prio_items:
                st.success("Zero missing skills flagged for your top match!")
            for p_idx, item in enumerate(prio_items):
                p_cls = (
                    "cl-badge-red"
                    if item.priority == "High"
                    else ("cl-badge-amber" if item.priority == "Medium" else "cl-badge-cyan")
                )
                roles_str = ", ".join(item.relevant_roles[:3]) or str(top_rec["occupation_title"])
                st.markdown(
                    '<div class="cl-card" style="padding:0.85rem 1rem;">'
                    '<div class="cl-card-header">'
                    f"<strong>{esc(item.skill_name)}</strong>"
                    f'<div><span class="cl-badge {p_cls}">{esc(item.priority)} Priority</span> '
                    f'<span class="cl-badge cl-badge-ref">'
                    f"~{item.suggested_duration_hours} hrs</span></div>"
                    "</div>"
                    f'<div class="cl-kpi-note">{esc(item.why_it_matters)} '
                    f"Relevant roles: {esc(roles_str)}.</div>"
                    f'<div class="cl-disclaimer">'
                    f"Resource: {esc(item.recommended_resource_label)}</div>"
                    "</div>",
                    unsafe_allow_html=True,
                )
                if st.button(
                    f"Add to Roadmap: {item.skill_name}",
                    key=f"cl_prio_add_{p_idx}_{item.skill_name}",
                ):
                    occ_id = int(top_rec["occupation_id"])
                    existing = list_learning_roadmap_items(
                        db_target,
                        actor=user,
                        target_user_id=user.id,
                        occupation_id=occ_id,
                    )
                    payload = [
                        {
                            "skill_code": it.get("skill_code"),
                            "skill_name": it["skill_name"],
                            "skill_type": it.get("skill_type", "knowledge"),
                            "priority_tier": it["priority_tier"],
                            "phase_order": int(it["phase_order"]),
                            "estimated_hours": int(it["estimated_hours"]),
                            "guidance_text": it["guidance_text"],
                        }
                        for it in existing
                    ]
                    if all(
                        x["skill_name"].casefold() != item.skill_name.casefold() for x in payload
                    ):
                        payload.append(
                            {
                                "skill_code": None,
                                "skill_name": item.skill_name,
                                "skill_type": "knowledge",
                                "priority_tier": item.priority_tier,
                                "phase_order": 1 if item.priority_tier == "essential" else 2,
                                "estimated_hours": item.suggested_duration_hours,
                                "guidance_text": item.why_it_matters,
                            }
                        )
                    save_learning_roadmap_items(
                        db_target,
                        actor=user,
                        target_user_id=user.id,
                        occupation_id=occ_id,
                        resume_id=selected_resume_id,
                        items=payload,
                    )
                    st.success(f"Added '{item.skill_name}' to your Profile & Roadmap plan.")

    elif active_rec_tab == "Side-by-Side Career Comparison":
        import pandas as pd

        all_occs = load_occupations_by_category_cached(db_str, None, version_key)
        if len(all_occs) < 2:
            st.info("At least two active IT occupations are needed for comparison.")
        else:
            occ_map = {int(o["id"]): f"{o['title']} [{o['category_name']}]" for o in all_occs}
            default_ids = [int(r["occupation_id"]) for r in recommendations[:3]] or [
                int(o["id"]) for o in all_occs[:2]
            ]
            chosen_cmp = st.multiselect(
                "Select 2 or 3 IT Careers to Compare Side-by-Side",
                options=list(occ_map.keys()),
                default=[i for i in default_ids if i in occ_map][:3],
                max_selections=3,
                format_func=lambda oid: occ_map[oid],
                key="cl_rec_compare_multi",
            )
            if len(chosen_cmp) < 2:
                st.info("Pick at least 2 IT occupations above to generate the comparison table.")
            else:
                user_skills = [
                    str(s.get("canonical_label") or s.get("display_name"))
                    for s in (effective_ext_dict.get("extracted_skills") or [])
                ]
                sal_summary = get_vacancy_analytics_summary_cached(db_target).get(
                    "verified_salary_stats"
                )
                cmp_rows = build_career_comparison_table(
                    db_target,
                    occupation_ids=chosen_cmp,
                    user_skills=user_skills,
                    verified_salary_stats=sal_summary,
                )
                st.dataframe(pd.DataFrame(cmp_rows), use_container_width=True, hide_index=True)
