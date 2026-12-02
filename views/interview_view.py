"""Module 7: Personalized Role-Grounded IT Interview Preparation & Practice Tracking."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from careerlens.db.repositories import (
    get_resume_extraction,
    get_user_career_profile,
    list_active_occupations,
    list_interview_practice_logs,
    list_user_recommendations,
    list_user_resumes,
    log_interview_practice,
)
from careerlens.nlp.interview_prep import generate_interview_prep_pack
from careerlens.ui.components import KpiCardSpec, esc, render_hero, render_kpi_grid
from careerlens.ui.runtime import get_runtime_settings, require_page_access


def render_interview_page() -> None:
    """Render personalized Technical, Coding, Project & HR interview preparation."""
    settings = get_runtime_settings()
    user = require_page_access(
        settings.db_path,
        allowed_roles=("user", "admin"),
        resource="ui:interview",
    )
    if user is None:
        return

    render_hero(
        title="Personalized IT Interview Preparation",
        subtitle=(
            "Practice role-specific Technical, Coding, Project Explanation, and HR questions "
            "tailored to your target IT career, matched skills, and priority gaps."
        ),
        badge_text="Module 7 · Practice & Confidence Tracking",
    )
    flash_msg = st.session_state.pop("careerlens_interview_flash", None)
    if flash_msg:
        st.success(str(flash_msg))

    profile = get_user_career_profile(settings.db_path, actor=user, target_user_id=user.id)
    resumes = [
        r
        for r in list_user_resumes(settings.db_path, actor=user, target_user_id=user.id)
        if r["extraction_status"] == "success"
    ]
    latest_rid = int(resumes[0]["id"]) if resumes else None
    ext = (
        get_resume_extraction(settings.db_path, actor=user, resume_id=latest_rid)
        if latest_rid
        else None
    )
    recs = (
        list_user_recommendations(settings.db_path, actor=user, resume_id=latest_rid)
        if latest_rid
        else []
    )
    logs = list_interview_practice_logs(settings.db_path, actor=user, target_user_id=user.id)
    all_occs = list_active_occupations(settings.db_path)

    render_kpi_grid(
        [
            KpiCardSpec(
                label="Questions Practiced",
                value=str(len(logs)),
                note="Saved to SQLite history",
                tone="cyan",
            ),
            KpiCardSpec(
                label="Avg Self-Confidence",
                value=f"{sum(row['confidence_rating'] for row in logs) / len(logs):.1f} / 5"
                if logs
                else "0 / 5",
                note="Self-reported practice comfort",
                tone="emerald" if logs else "default",
            ),
            KpiCardSpec(
                label="Experience Track",
                value=str(profile.get("experience_level") or "fresher").title(),
                note=str(profile.get("target_category_name") or "All IT Categories"),
                tone="default",
            ),
        ]
    )

    if not all_occs:
        st.warning("No active India IT occupations loaded.")
        return

    rec_ids = [int(r["occupation_id"]) for r in recs]
    ordered = sorted(
        all_occs,
        key=lambda o: (
            0 if int(o["id"]) in rec_ids else 1,
            rec_ids.index(int(o["id"])) if int(o["id"]) in rec_ids else 999,
            str(o["title"]).lower(),
        ),
    )
    occ_ids = [int(o["id"]) for o in ordered]
    occ_names = {int(o["id"]): f"{o['title']} [{o['category_name']}]" for o in ordered}

    c1, c2 = st.columns([2, 1])
    with c1:
        chosen_oid = st.selectbox(
            "Target IT Occupation",
            options=occ_ids,
            format_func=lambda oid: occ_names[oid],
            key="cl_int_occ_sel",
        )
    with c2:
        opp_mode = st.selectbox(
            "Preparation Focus",
            options=["Internship / Entry-Level", "Full-Time Job"],
            key="cl_int_mode",
        )

    matched_skills = (
        [
            str(s.get("display_name") or s.get("canonical_label"))
            for s in (ext.get("extracted_skills") or [])
        ]
        if ext
        else list(profile.get("self_assessed_skills") or [])
    )
    target_rec = next((r for r in recs if int(r["occupation_id"]) == chosen_oid), None)
    missing_skills = list(target_rec.get("missing_essential_skills") or []) if target_rec else []
    role_title = next(o["title"] for o in ordered if int(o["id"]) == chosen_oid)

    pack = generate_interview_prep_pack(
        role_title=role_title,
        matched_skills=matched_skills,
        missing_skills=missing_skills,
        experience_level=str(profile.get("experience_level") or "fresher"),
        opportunity_mode=opp_mode,
    )

    practiced_pct = min(100, round((len(logs) / max(1, len(pack))) * 100))
    st.markdown(
        '<div class="cl-card" style="padding:0.85rem 1.1rem;">'
        '<div class="cl-card-header" style="margin-bottom:0.35rem;">'
        '<strong style="color:#17143D;">Preparation Progress</strong>'
        f'<span class="cl-badge cl-badge-cyan">{len(logs)} / {len(pack)} practiced '
        f"({practiced_pct}%)</span></div>"
        '<div class="cl-progress-track">'
        f'<div class="cl-progress-fill" style="width:{practiced_pct}%;"></div></div>'
        "</div>",
        unsafe_allow_html=True,
    )

    cat_filter = st.radio(
        "Filter Question Category",
        options=["All", "Technical", "Coding", "Project", "HR"],
        horizontal=True,
        key="cl_int_cat_filter",
        label_visibility="collapsed",
    )
    visible_pack = [
        (i, q)
        for i, q in enumerate(pack, start=1)
        if cat_filter == "All" or q.question_type.lower() == cat_filter.lower()
    ]

    for idx, q in visible_pack:
        badge_cls = (
            "cl-badge-cyan"
            if q.question_type == "technical"
            else ("cl-badge-emerald" if q.question_type == "coding" else "cl-badge-ref")
        )
        st.markdown(
            '<div class="cl-card">'
            '<div class="cl-card-header">'
            f"<strong>Q{idx}. {esc(q.question)}</strong>"
            f'<div><span class="cl-badge {badge_cls}">{esc(q.question_type.upper())}</span> '
            f'<span class="cl-badge cl-badge-ref">{esc(q.focus_skill)}</span></div>'
            "</div>"
            f'<div class="cl-disclaimer">Source: {esc(q.source_label)}</div>'
            "</div>",
            unsafe_allow_html=True,
        )
        with st.expander(f"Beginner Explanation & Suggested Answer — Q{idx}", expanded=False):
            st.markdown(f"**Why Interviewers Ask This:** {q.beginner_explanation}")
            st.markdown(f"**Suggested Structure:** {q.suggested_answer}")
            c_r, c_n, c_b = st.columns([1, 3, 1], vertical_alignment="bottom")
            with c_r:
                rating = st.slider(
                    "Confidence (1–5)",
                    min_value=1,
                    max_value=5,
                    value=3,
                    key=f"cl_int_rate_{chosen_oid}_{idx}",
                )
            with c_n:
                note = st.text_input(
                    "Practice Note",
                    placeholder="Key takeaway or follow-up to revise",
                    key=f"cl_int_note_{chosen_oid}_{idx}",
                )
            with c_b:
                if st.button(
                    "Mark Practiced", key=f"cl_int_log_{chosen_oid}_{idx}", use_container_width=True
                ):
                    log_interview_practice(
                        settings.db_path,
                        actor=user,
                        target_user_id=user.id,
                        occupation_id=chosen_oid,
                        role_title=role_title,
                        question_type=q.question_type,
                        question_text=q.question,
                        confidence_rating=int(rating),
                        user_notes=note,
                    )
                    st.session_state["careerlens_interview_flash"] = (
                        f"Logged practice progress for Q{idx}."
                    )
                    st.rerun()

    if logs:
        st.subheader("Recent Interview Practice Log")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Date": item["practiced_at"],
                        "Role": item["role_title"],
                        "Type": item["question_type"].upper(),
                        "Confidence": f"{item['confidence_rating']}/5",
                        "Question": item["question_text"][:90],
                        "Notes": item["user_notes"] or "—",
                    }
                    for item in logs[:20]
                ]
            ),
            use_container_width=True,
            hide_index=True,
        )


if __name__ == "__main__":
    render_interview_page()
