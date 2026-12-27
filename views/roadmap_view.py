"""User Career Profile, Skill Assessment, Personalized Learning Roadmap & Knowledge Graph."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import streamlit as st

from careerlens.analytics.charts import build_career_knowledge_graph_figure
from careerlens.constants import INDIAN_IT_HUBS, IT_CATEGORY_NAMES
from careerlens.db.repositories import (
    delete_learning_roadmap,
    get_occupation_detail,
    list_learning_roadmap_items,
    list_skill_assessments,
    list_user_recommendations,
    load_user_workspace_bundle,
    save_learning_roadmap_items,
    save_skill_assessment,
    update_roadmap_item_progress,
    upsert_user_career_profile,
)
from careerlens.nlp.assessment import (
    ASSESSMENT_TRACKS,
    SELF_ASSESSMENT_DISCLAIMER,
    evaluate_skill_assessment,
)
from careerlens.nlp.roadmap import generate_roadmap_plan, lookup_official_learning_resource
from careerlens.nlp.skill_extractor import (
    ExtractedEducation,
    ExtractedExperience,
    ExtractedSkill,
    ResumeExtractionResult,
    merge_self_assessed_skills,
)
from careerlens.ui.components import (
    KpiCardSpec,
    build_illustrated_empty_state_html,
    build_skeleton_cards_html,
    esc,
    load_asset_data_uri,
    render_hero,
    render_kpi_grid,
    render_lazy_tabs,
    wifi_loading_overlay,
)
from careerlens.ui.runtime import (
    SESSION_SELECTED_RESUME_ID,
    active_dataset_version_tag,
    consume_flash_message,
    db_target_cache_key,
    get_career_matcher_cached,
    get_db_target,
    get_runtime_settings,
    get_skill_vocabulary_cached,
    load_active_dataset_cached,
    load_active_skills_cached,
    load_occupation_detail_cached,
    load_occupations_by_category_cached,
    load_skill_metadata_cached,
    require_page_access,
    set_flash_message,
    set_request_scoped_notifications,
)


def _rebuild_extraction(ext_dict: dict[str, Any] | None) -> ResumeExtractionResult | None:
    if ext_dict is None:
        return None
    skills = tuple(
        ExtractedSkill.model_validate(item) for item in ext_dict.get("extracted_skills", [])
    )
    education = tuple(ExtractedEducation.model_validate(ed) for ed in ext_dict.get("education", []))
    conf = str(ext_dict.get("overall_confidence") or "none")
    safe_conf = conf if conf in {"high", "medium", "low", "none"} else "none"
    experience = ExtractedExperience(
        years_min=ext_dict.get("experience_years_min"),
        years_max=ext_dict.get("experience_years_max"),
        snippets=tuple(str(s) for s in ext_dict.get("experience_snippets", [])),
        confidence=safe_conf,  # type: ignore[arg-type]
    )
    return ResumeExtractionResult(
        skills=skills,
        experience=experience,
        education=education,
        overall_confidence=safe_conf,  # type: ignore[arg-type]
        extractor_version=str(ext_dict.get("extractor_version") or "careerlens-extractor-v1.0"),
    )


@st.fragment
def _render_roadmap_progress_section(
    *,
    settings_db: Any,
    user: Any,
    all_occs: list[dict[str, Any]],
    profile: dict[str, Any],
    merged_ext: ResumeExtractionResult,
    resume_text: str,
    selected_resume_id: int | None,
    version_key: str,
    db_cache_key: str = "",
) -> list[dict[str, Any]]:
    """Generate and interactively update phased personalized learning roadmaps."""
    rm_flash = st.session_state.pop("careerlens_rm_flash", None)
    if rm_flash:
        st.success(str(rm_flash))

    occ_ids = [int(o["id"]) for o in all_occs]
    occ_labels = {int(o["id"]): f"{o['title']} [{o['category_name']}]" for o in all_occs}

    existing_all = list_learning_roadmap_items(settings_db, actor=user, target_user_id=user.id)
    existing_occ_ids = [int(item["occupation_id"]) for item in existing_all]
    default_idx = (
        occ_ids.index(existing_occ_ids[0])
        if existing_occ_ids and existing_occ_ids[0] in occ_ids
        else 0
    )

    col_sel, col_gen = st.columns([3, 1], vertical_alignment="bottom")
    with col_sel:
        target_occ_id = st.selectbox(
            "Target India IT Occupation for Learning Roadmap",
            options=occ_ids,
            index=default_idx,
            format_func=lambda oid: occ_labels[oid],
            key="cl_roadmap_target_occ",
        )
    with col_gen:
        gen_clicked = st.button(
            "Generate / Refresh Roadmap",
            type="primary",
            use_container_width=True,
            key="cl_roadmap_generate_btn",
        )

    if gen_clicked:
        with wifi_loading_overlay():
            cache_key = db_cache_key or str(settings_db)
            matcher = get_career_matcher_cached(cache_key, version_key)
            gap = matcher.analyze_skill_gap(
                occupation_id=target_occ_id,
                resume_text=resume_text or "IT candidate career roadmap evaluation",
                extraction=merged_ext,
            )
            if gap is None:
                st.error("Unable to locate selected IT occupation profile.")
            else:
                skill_meta = load_skill_metadata_cached(cache_key, version_key)
                known = [s.canonical_label for s in merged_ext.skills]
                plan = generate_roadmap_plan(
                    target_gap=gap,
                    skill_metadata=skill_meta,
                    experience_level=str(profile.get("experience_level") or "fresher"),
                    weekly_study_hours=int(profile.get("weekly_study_hours") or 10),
                    already_known_skills=known,
                )
                saved = save_learning_roadmap_items(
                    settings_db,
                    actor=user,
                    target_user_id=user.id,
                    occupation_id=target_occ_id,
                    resume_id=selected_resume_id,
                    items=[item.model_dump() for item in plan.items],
                )
                st.success(
                    f"Saved {len(saved)} milestone(s) for {plan.occupation_title} "
                    f"(~{plan.total_hours} study hrs / ~{plan.estimated_weeks} week(s))."
                )

    occ_items = list_learning_roadmap_items(
        settings_db,
        actor=user,
        target_user_id=user.id,
        occupation_id=target_occ_id,
    )

    if not occ_items:
        books_uri = load_asset_data_uri(
            str(Path(__file__).resolve().parents[1] / "assets" / "auth_books_stack.webp")
        )
        st.markdown(
            build_illustrated_empty_state_html(
                title="No Persisted Roadmap Yet",
                body=(
                    "Click Generate / Refresh Roadmap above to build a prioritized Phase 1 "
                    "(Essential) & Phase 2 (Optional) study schedule."
                ),
                image_uri=books_uri,
                badge="Ready to Plan",
            ),
            unsafe_allow_html=True,
        )
        return []

    total_n = len(occ_items)
    done_n = sum(1 for it in occ_items if it["status"] == "completed")
    rem_hrs = sum(int(it["estimated_hours"]) for it in occ_items if it["status"] != "completed")
    study_wk = max(1, int(profile.get("weekly_study_hours") or 10))
    rem_weeks = math.ceil(rem_hrs / study_wk) if rem_hrs > 0 else 0
    pct = round((done_n / total_n) * 100.0, 1) if total_n else 0.0

    st.progress(done_n / total_n, text=f"Progress: {done_n}/{total_n} completed ({pct}%)")
    st.caption(
        f"Remaining estimated study effort: {rem_hrs} hrs "
        f"(~{rem_weeks} week(s) at {study_wk} hrs/wk)"
    )

    upcoming_items = [it for it in occ_items if it["status"] != "completed"]
    in_prog_items = [it for it in occ_items if it["status"] == "in_progress"]
    if in_prog_items:
        st.info(
            f"**Recommended Next Action:** Continue **{in_prog_items[0]['skill_name']}** "
            f"(~{in_prog_items[0]['estimated_hours']} hrs) and verify via a mini-project."
        )
    elif upcoming_items:
        st.info(
            f"**Recommended Next Action:** Start **{upcoming_items[0]['skill_name']}** "
            f"(Phase {upcoming_items[0]['phase_order']} · "
            f"~{upcoming_items[0]['estimated_hours']} hrs)."
        )
    else:
        st.success("All milestones in this personalized roadmap are completed!")

    with st.expander("Interactive Weekly & Monthly Learning Timeline", expanded=False):
        import plotly.graph_objects as go

        cum_hrs = 0.0
        starts: list[float] = []
        durations: list[float] = []
        y_names: list[str] = []
        bar_colors: list[str] = []
        hover_txt: list[str] = []
        for it in occ_items:
            hrs = float(it["estimated_hours"])
            wk_start = cum_hrs / study_wk
            wk_dur = max(0.3, hrs / study_wk)
            cum_hrs += hrs
            month_num = int(wk_start // 4) + 1
            week_num = int(wk_start) + 1
            y_names.append(str(it["skill_name"])[:28])
            starts.append(round(wk_start, 2))
            durations.append(round(wk_dur, 2))
            bar_colors.append(
                "#16A34A"
                if it["status"] == "completed"
                else ("#6755E7" if it["status"] == "in_progress" else "#F59E0B")
            )
            hover_txt.append(
                f"<b>{it['skill_name']}</b><br>Month {month_num} · Week {week_num}<br>"
                f"Est: {int(hrs)} hrs · Status: {it['status']}"
            )
        fig_tl = go.Figure(
            go.Bar(
                y=y_names[::-1],
                x=durations[::-1],
                base=starts[::-1],
                orientation="h",
                marker_color=bar_colors[::-1],
                hovertext=hover_txt[::-1],
                hoverinfo="text",
            )
        )
        fig_tl.update_layout(
            title="Personalized Study Timeline (Weeks)",
            xaxis_title=f"Study Timeline (Weeks @ {study_wk} hrs/wk)",
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="#F6F8FC",
            font=dict(color="#1E293B", size=11),
            margin=dict(l=16, r=16, t=42, b=28),
            height=max(260, 28 * len(occ_items) + 90),
        )
        st.plotly_chart(fig_tl, use_container_width=True)

    c_f1, c_f2, c_del = st.columns([2, 2, 1], vertical_alignment="bottom")
    with c_f1:
        phase_f = st.selectbox(
            "Filter Priority Phase",
            options=["All", "Phase 1 · Essential", "Phase 2 · Optional"],
            key="cl_rm_phase_filter",
        )
    with c_f2:
        status_f = st.selectbox(
            "Filter Progress Status",
            options=["All", "not_started", "in_progress", "completed"],
            key="cl_rm_status_filter",
        )
    with c_del:
        if st.button("Clear Roadmap", key="cl_rm_clear_btn", use_container_width=True):
            delete_learning_roadmap(
                settings_db,
                actor=user,
                target_user_id=user.id,
                occupation_id=target_occ_id,
            )
            st.session_state["careerlens_rm_flash"] = "Cleared roadmap items for this role."
            st.rerun()

    filtered = [
        it
        for it in occ_items
        if (
            phase_f == "All"
            or (phase_f.startswith("Phase 1") and int(it["phase_order"]) == 1)
            or (phase_f.startswith("Phase 2") and int(it["phase_order"]) == 2)
        )
        and (status_f == "All" or it["status"] == status_f)
    ]

    status_choices = ["not_started", "in_progress", "completed"]
    status_labels = {
        "not_started": "Not Started",
        "in_progress": "In Progress",
        "completed": "Completed",
    }

    for step_idx, it in enumerate(filtered, start=1):
        iid = int(it["id"])
        badge_cls = "cl-badge-amber" if it["priority_tier"] == "essential" else "cl-badge-cyan"
        tier_label = (
            "Phase 1 · Essential" if it["priority_tier"] == "essential" else "Phase 2 · Optional"
        )
        ref = lookup_official_learning_resource(str(it["skill_name"]), db_path=settings_db)
        ref_html = (
            f'<div class="cl-disclaimer">Verified External Resource: '
            f'<a class="cl-vacancy-link" href="{esc(ref[1])}" target="_blank" '
            f'rel="noopener noreferrer">{esc(ref[0])}</a></div>'
            if ref
            else '<div class="cl-disclaimer">'
            "Internal Study Suggestion (no invented external catalog)</div>"
        )
        st_val = str(it["status"])
        step_cls = (
            "cl-roadmap-step is-done"
            if st_val == "completed"
            else ("cl-roadmap-step is-active" if st_val == "in_progress" else "cl-roadmap-step")
        )
        step_sym = "✓" if st_val == "completed" else str(step_idx)
        st.markdown(
            f'<div class="{step_cls}">'
            f'<span class="cl-step-circle">{step_sym}</span>'
            '<div class="cl-card" style="padding:0.85rem 1rem;margin-bottom:0.45rem;">'
            '<div class="cl-card-header">'
            f"<strong>{esc(it['skill_name'])}</strong>"
            f'<div><span class="cl-badge {badge_cls}">{tier_label}</span> '
            f'<span class="cl-badge cl-badge-ref">{int(it["estimated_hours"])} hrs</span></div>'
            "</div>"
            f'<div class="cl-kpi-note">{esc(it["guidance_text"])}</div>'
            f"{ref_html}"
            "</div></div>",
            unsafe_allow_html=True,
        )
        cur_done = str(it["status"]) == "completed"
        prev_done_key = f"_cl_rm_prev_done_{iid}"
        chk_key = f"cl_rm_chk_{iid}"
        if st.session_state.get(prev_done_key) != cur_done:
            st.session_state[chk_key] = cur_done
            st.session_state[prev_done_key] = cur_done
        quick_done = st.checkbox(
            f"Mark '{it['skill_name']}' completed",
            key=chk_key,
        )
        if quick_done != cur_done:
            target_st = "completed" if quick_done else "not_started"
            update_roadmap_item_progress(
                settings_db,
                actor=user,
                item_id=iid,
                status=target_st,
                notes=str(it.get("notes") or ""),
            )
            st.session_state[prev_done_key] = quick_done
            st.session_state[f"cl_rm_st_{iid}"] = target_st
            st.session_state["careerlens_rm_flash"] = (
                f"Updated '{it['skill_name']}' -> {status_labels[target_st]}."
            )
            st.rerun()

        col_st, col_nt, col_sv = st.columns([2, 3, 1], vertical_alignment="bottom")
        with col_st:
            cur_status = str(it["status"])
            new_status = st.selectbox(
                "Status",
                options=status_choices,
                index=status_choices.index(cur_status),
                format_func=lambda s: status_labels[s],
                key=f"cl_rm_st_{iid}",
            )
        with col_nt:
            new_note = st.text_input(
                "Study Notes",
                value=str(it.get("notes") or ""),
                max_chars=400,
                key=f"cl_rm_note_{iid}",
            )
        with col_sv:
            if st.button("Save", key=f"cl_rm_save_{iid}", use_container_width=True):
                update_roadmap_item_progress(
                    settings_db,
                    actor=user,
                    item_id=iid,
                    status=new_status,
                    notes=new_note,
                )
                st.session_state["careerlens_rm_flash"] = (
                    f"Updated '{it['skill_name']}' -> {status_labels[new_status]}."
                )
                st.rerun()

    return occ_items


@st.fragment
def _render_knowledge_graph_section(
    *,
    settings_db: Any,
    all_occs: list[dict[str, Any]],
    all_roadmap_items: list[dict[str, Any]],
    selected_rid: int | None,
    user: Any,
    merged_ext: ResumeExtractionResult,
    db_cache_key: str = "",
    version_key: str = "",
    recommendations: list[dict[str, Any]] | None = None,
) -> None:
    """Render interactive ESCO + India IT Career Knowledge Graph inside its tab."""
    if not all_occs:
        st.warning("No active India IT occupations available for graph visualization.")
        return
    g_ids = [int(o["id"]) for o in all_occs]
    g_labels = {int(o["id"]): f"{o['title']} [{o['category_name']}]" for o in all_occs}
    default_gid = g_ids[0]
    if all_roadmap_items:
        cand = int(all_roadmap_items[0]["occupation_id"])
        if cand in g_ids:
            default_gid = cand
    elif selected_rid is not None:
        recs = (
            recommendations
            if recommendations is not None
            else list_user_recommendations(settings_db, actor=user, resume_id=selected_rid)
        )
        if recs and int(recs[0]["occupation_id"]) in g_ids:
            default_gid = int(recs[0]["occupation_id"])

    chosen_gid = st.selectbox(
        "Select Target Occupation to Inspect Skill Graph",
        options=g_ids,
        index=g_ids.index(default_gid),
        format_func=lambda oid: g_labels[oid],
        key="cl_graph_occ_select",
    )
    occ_detail = (
        load_occupation_detail_cached(db_cache_key, chosen_gid, version_key)
        if db_cache_key
        else get_occupation_detail(settings_db, chosen_gid)
    )
    occ_rm = [it for it in all_roadmap_items if int(it["occupation_id"]) == chosen_gid]
    matched_names = [s.canonical_label for s in merged_ext.skills]
    in_prog = [it["skill_name"] for it in occ_rm if it["status"] == "in_progress"]
    completed = [it["skill_name"] for it in occ_rm if it["status"] == "completed"]

    fig = build_career_knowledge_graph_figure(
        occ_detail,
        matched_skills=matched_names,
        in_progress_skills=in_prog,
        completed_skills=completed,
    )
    if fig is not None:
        st.plotly_chart(fig, use_container_width=True)
        st.caption(
            "Interactive ESCO + India IT Career Knowledge Graph: inner ring shows core "
            "essential skills; outer ring shows optional growth skills; colors reflect "
            "your resume extraction, self-assessment, and roadmap progress."
        )


@st.fragment
def _render_structured_assessment_section(
    *,
    settings_db: Any,
    user: Any,
    profile: dict[str, Any],
) -> None:
    """Render domain-organized skill assessment questionnaire and scored history."""
    import pandas as pd

    st.info(SELF_ASSESSMENT_DISCLAIMER)
    track_names = list(ASSESSMENT_TRACKS.keys())
    chosen_track = st.selectbox(
        "Select IT Competency Track to Evaluate",
        options=track_names,
        key="cl_assess_track",
    )
    questions = ASSESSMENT_TRACKS[chosen_track]
    ratings: dict[str, int] = {}
    with st.form("cl_skill_assessment_form", clear_on_submit=False):
        st.caption(
            "Rate your practical familiarity from 1 (No exposure) to 5 (Production confident)."
        )
        for q in questions:
            ratings[q.qid] = int(
                st.slider(
                    f"{q.skill_label} — {q.prompt}",
                    min_value=1,
                    max_value=5,
                    value=3,
                    key=f"cl_assess_q_{q.qid}",
                )
            )
        sync_profile = st.checkbox(
            "Also sync skills rated >= 3 into my Career Profile self-assessment",
            value=True,
            key="cl_assess_sync",
        )
        submitted = st.form_submit_button("Submit & Score Assessment", type="primary")

    if submitted:
        ev = evaluate_skill_assessment(chosen_track, ratings)
        save_skill_assessment(
            settings_db,
            actor=user,
            target_user_id=user.id,
            category_name=ev.category_name,
            responses=ev.responses,
            average_score=ev.average_score,
            strengths=ev.strengths,
            improvement_areas=ev.improvement_areas,
            assessed_skills=ev.assessed_skills,
            disclaimer_note=ev.disclaimer_note,
        )
        if sync_profile and ev.assessed_skills:
            merged_skills = list(profile.get("self_assessed_skills") or [])
            seen_low = {s.casefold() for s in merged_skills}
            for sk in ev.assessed_skills:
                if sk.casefold() not in seen_low:
                    merged_skills.append(sk)
                    seen_low.add(sk.casefold())
            upsert_user_career_profile(
                settings_db,
                actor=user,
                target_user_id=user.id,
                target_category_name=profile.get("target_category_name"),
                preferred_city=str(profile.get("preferred_city") or "Bengaluru"),
                remote_preference=str(profile.get("remote_preference") or "hybrid"),
                experience_level=str(profile.get("experience_level") or "fresher"),
                weekly_study_hours=int(profile.get("weekly_study_hours") or 10),
                self_assessed_skills=merged_skills,
                career_goal_note=str(profile.get("career_goal_note") or ""),
            )
        st.success(
            f"Recorded {ev.category_name}: {ev.average_score:.2f} / 5.0 "
            f"({ev.readiness_percent:.1f}% self-reported coverage)."
        )

    history = list_skill_assessments(settings_db, actor=user, target_user_id=user.id)
    if history:
        latest = history[0]
        c_s, c_i = st.columns(2, gap="medium")
        with c_s:
            st.markdown("**Latest Identified Strengths (Rated 4–5)**")
            st.write(", ".join(latest.get("strengths") or []) or "None rated 4+ yet")
        with c_i:
            st.markdown("**Latest Focus Areas (Rated 1–2)**")
            st.write(", ".join(latest.get("improvement_areas") or []) or "None rated <= 2")

        st.markdown("#### Assessment History")
        hist_rows = [
            {
                "Date": h["created_at"],
                "Track": h["category_name"],
                "Avg Score (/5)": h["average_score"],
                "Strengths": ", ".join(h.get("strengths") or []) or "—",
                "Focus Areas": ", ".join(h.get("improvement_areas") or []) or "—",
            }
            for h in history
        ]
        st.dataframe(pd.DataFrame(hist_rows), use_container_width=True, hide_index=True)
    else:
        st.info("No completed skill assessments recorded yet.")


def render_roadmap_page() -> None:
    """Render Career Profile, Self-Assessment, Learning Roadmap & Career Knowledge Graph."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    user = require_page_access(
        db_target,
        allowed_roles=("user", "admin"),
        resource="ui:roadmap",
    )
    if user is None:
        return

    flash = consume_flash_message()
    if flash:
        st.success(flash)

    render_hero(
        title="Career Profile, Learning Roadmap & Knowledge Graph",
        subtitle=(
            "Configure your India IT career goals and skill self-assessment, generate a "
            "persisted ESCO-grounded learning roadmap from missing skills, and inspect the "
            "interactive Career Knowledge Graph."
        ),
        badge_text="Phase 6 · Personalized Learning & Knowledge Graph",
    )

    rm_slot = st.empty()
    rm_slot.markdown(build_skeleton_cards_html(4), unsafe_allow_html=True)
    db_str = db_target_cache_key(settings)
    dataset = load_active_dataset_cached(db_str)
    version_key = active_dataset_version_tag(dataset)
    all_occs = load_occupations_by_category_cached(db_str, None, version_key)

    raw_pref = st.session_state.get(SESSION_SELECTED_RESUME_ID)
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
        include_roadmap_items=True,
        include_resumes=True,
        include_resume_bundle=True,
        preferred_resume_id=preferred_rid,
        only_successful_resume=True,
        include_resume_text=True,
        include_resume_extraction=True,
        include_resume_recommendations=bool(all_occs),
        include_notifications=(user.role != "admin"),
    )
    if user.role != "admin":
        set_request_scoped_notifications(db_target, user, workspace["notifications"])
    rm_slot.empty()
    profile = workspace["profile"]
    all_roadmap_items = workspace["roadmap_items"]
    resumes = [
        r for r in workspace["resumes"] if r["extraction_status"] == "success"
    ]

    total_tracked = len(all_roadmap_items)
    completed_tracked = sum(1 for r in all_roadmap_items if r["status"] == "completed")
    pct_str = f"{(completed_tracked / total_tracked) * 100.0:.0f}%" if total_tracked > 0 else "0%"
    render_kpi_grid(
        [
            KpiCardSpec(
                label="Target IT Domain",
                value=str(profile.get("target_category_name") or "Not set"),
                note=f"Hub: {profile.get('preferred_city')} ({profile.get('remote_preference')})",
                tone="cyan",
            ),
            KpiCardSpec(
                label="Self-Assessed Skills",
                value=str(len(profile.get("self_assessed_skills") or [])),
                note=f"Level: {str(profile.get('experience_level')).title()}",
                tone="emerald",
            ),
            KpiCardSpec(
                label="Roadmap Milestones",
                value=f"{completed_tracked} / {total_tracked}",
                note="Tracked in SQLite",
                tone="cyan",
            ),
            KpiCardSpec(
                label="Roadmap Completion",
                value=pct_str,
                note=f"Study budget: {int(profile.get('weekly_study_hours') or 10)} hrs/wk",
                tone="emerald" if completed_tracked > 0 else "default",
            ),
        ]
    )

    selected_rid = workspace["selected_resume_id"]
    if selected_rid is not None:
        resume_bundle = workspace["resume_bundle"]
        ext_dict = resume_bundle["extraction"]
        resume_text = resume_bundle["resume_text"] or ""
        recs: list[dict[str, Any]] = resume_bundle["recommendations"]
    else:
        ext_dict = None
        resume_text = ""
        recs = []
    active_rm_tab = render_lazy_tabs(
        [
            "Career Profile & Self-Assessment",
            "Personalized Learning Roadmap",
            "Interactive Career Knowledge Graph",
            "Structured Skill Assessment",
        ],
        key="cl_roadmap_active_tab",
        label="Roadmap sections",
    )

    def _build_merged_ext() -> ResumeExtractionResult:
        vocab = get_skill_vocabulary_cached(db_str, version_key)
        return merge_self_assessed_skills(
            _rebuild_extraction(ext_dict),
            profile.get("self_assessed_skills") or (),
            vocab,
        )

    if active_rm_tab == "Career Profile & Self-Assessment":
        active_skills = load_active_skills_cached(db_str, version_key, limit=500)
        skill_options = sorted({str(s["preferred_label"]) for s in active_skills})
        existing_assessed = [
            s for s in (profile.get("self_assessed_skills") or []) if s in skill_options
        ]
        # Preserve custom-named skills if any
        for extra in profile.get("self_assessed_skills") or []:
            if extra not in skill_options:
                skill_options.append(extra)
                existing_assessed.append(extra)

        with st.form("cl_career_profile_form", clear_on_submit=False):
            st.subheader("Configure Goals & Self-Assessment")
            c1, c2 = st.columns(2)
            cat_options = ["None (Unfiltered)", *IT_CATEGORY_NAMES]
            cur_cat = profile.get("target_category_name")
            cat_idx = cat_options.index(cur_cat) if cur_cat in cat_options else 0

            with c1:
                chosen_cat = st.selectbox(
                    "Target India IT Domain",
                    options=cat_options,
                    index=cat_idx,
                    key="cl_prof_cat",
                )
                hub_options = [*INDIAN_IT_HUBS, "Remote / Anywhere in India"]
                cur_city = str(profile.get("preferred_city") or "Bengaluru")
                if cur_city not in hub_options:
                    hub_options.append(cur_city)
                chosen_city = st.selectbox(
                    "Preferred City / Hub",
                    options=hub_options,
                    index=hub_options.index(cur_city),
                    key="cl_prof_city",
                )
                remote_opts = ["hybrid", "remote", "onsite", "any"]
                chosen_remote = st.selectbox(
                    "Work Mode Preference",
                    options=remote_opts,
                    index=remote_opts.index(str(profile.get("remote_preference") or "hybrid")),
                    key="cl_prof_remote",
                )

            with c2:
                exp_opts = ["student", "fresher", "junior", "mid", "senior"]
                chosen_exp = st.selectbox(
                    "Current Experience Stage",
                    options=exp_opts,
                    index=exp_opts.index(str(profile.get("experience_level") or "fresher")),
                    key="cl_prof_exp",
                )
                study_hours = int(
                    st.number_input(
                        "Weekly Study Hours Budget (1-60)",
                        min_value=1,
                        max_value=60,
                        value=int(profile.get("weekly_study_hours") or 10),
                        step=1,
                        key="cl_prof_hours",
                    )
                )

            chosen_skills = st.multiselect(
                "Self-Assessed Technical Skills (standardized ESCO list)",
                options=skill_options,
                default=existing_assessed,
                max_selections=60,
                key="cl_prof_skills",
            )
            goal_note = st.text_area(
                "Career Objective / Focus Notes (optional, max 400 chars)",
                value=str(profile.get("career_goal_note") or ""),
                max_chars=400,
                key="cl_prof_note",
            )
            save_prof = st.form_submit_button(
                "Save Career Profile",
                type="primary",
                use_container_width=True,
            )

        if save_prof:
            try:
                with wifi_loading_overlay():
                    upsert_user_career_profile(
                        db_target,
                        actor=user,
                        target_user_id=user.id,
                        target_category_name=(
                            None if chosen_cat.startswith("None") else chosen_cat
                        ),
                        preferred_city=chosen_city,
                        remote_preference=chosen_remote,
                        experience_level=chosen_exp,
                        weekly_study_hours=study_hours,
                        self_assessed_skills=chosen_skills,
                        career_goal_note=goal_note,
                    )
            except ValueError as exc:
                st.error(f"Validation error: {exc}")
            else:
                set_flash_message("Career profile and self-assessment saved cleanly.")
                st.rerun()

    elif active_rm_tab == "Personalized Learning Roadmap":
        if not all_occs:
            st.warning("No active India IT reference occupations loaded.")
        else:
            merged_ext = _build_merged_ext()
            # Order roles cleanly by persisted recommendation scores first, then category match
            score_map = {int(r["occupation_id"]): float(r["overall_match_score"]) for r in recs}
            pref_cat = profile.get("target_category_name")
            ordered = sorted(
                all_occs,
                key=lambda o: (
                    -score_map.get(int(o["id"]), -1.0),
                    0 if pref_cat and o["category_name"] == pref_cat else 1,
                    str(o["title"]).lower(),
                ),
            )
            _render_roadmap_progress_section(
                settings_db=db_target,
                user=user,
                all_occs=ordered,
                profile=profile,
                merged_ext=merged_ext,
                resume_text=resume_text,
                selected_resume_id=selected_rid,
                version_key=version_key,
                db_cache_key=db_str,
            )

    elif active_rm_tab == "Interactive Career Knowledge Graph":
        merged_ext = _build_merged_ext()
        _render_knowledge_graph_section(
            settings_db=db_target,
            all_occs=all_occs,
            all_roadmap_items=all_roadmap_items,
            selected_rid=selected_rid,
            user=user,
            merged_ext=merged_ext,
            db_cache_key=db_str,
            version_key=version_key,
            recommendations=recs,
        )

    elif active_rm_tab == "Structured Skill Assessment":
        _render_structured_assessment_section(
            settings_db=db_target,
            user=user,
            profile=profile,
        )
