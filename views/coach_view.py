"""Module 4: Reference-Aligned AI Career Coach with Google Gen AI SDK & Multi-Chat History."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from careerlens.db.repositories import (
    append_ai_coach_message,
    clear_ai_coach_messages,
    delete_ai_coach_messages_after,
    get_resume_extraction,
    get_user_career_profile,
    list_ai_coach_conversations,
    list_ai_coach_messages,
    list_interview_practice_logs,
    list_learning_roadmap_items,
    list_readiness_history,
    list_user_recommendations,
    list_user_resumes,
    load_user_workspace_bundle,
    rename_ai_coach_conversation,
)
from careerlens.nlp.ai_coach import SUGGESTED_COACH_CARDS, stream_coach_reply
from careerlens.nlp.coach_visuals import (
    filter_ranked_vacancies_for_query,
    plan_coach_response_intent,
)
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.providers.base import JobSearchQuery, is_valid_http_url
from careerlens.providers.companies import match_employer_from_text
from careerlens.providers.job_matcher import VacancyMatchInput, rank_vacancies_for_candidate
from careerlens.providers.manager import JobSearchManager, list_cached_vacancies
from careerlens.ui.coach_visual_renderer import render_coach_visual_block
from careerlens.ui.components import (
    esc,
    format_internship_compensation_badge,
    load_asset_data_uri,
)
from careerlens.ui.runtime import (
    SESSION_SELECTED_RESUME_ID,
    db_target_cache_key,
    get_career_matcher_cached,
    get_db_target,
    get_runtime_settings,
    get_skill_vocabulary_cached,
    require_page_access,
    set_request_scoped_notifications,
)

_COACH_STAGE_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "careerlens" / "ui" / "coach_stage"
)
_COACH_COMPOSER_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "careerlens" / "ui" / "coach_composer"
)
logger = logging.getLogger(__name__)


def _inline_typing_markup() -> str:
    """Render an inline, non-blocking AI typing indicator inside the chat feed."""
    return (
        '<div class="cl-coach-typing-card" data-cl-server-typing="1" '
        'role="status" aria-live="polite">'
        '<span class="cl-coach-typing-badge">AI</span>'
        '<span class="cl-coach-typing-label">CareerLens AI is thinking</span>'
        '<span class="cl-typing-dots" aria-hidden="true">'
        "<span></span><span></span><span></span></span></div>"
    )


def _stream_with_typing_handoff(chunks: Any, typing_holder: Any):
    """Yield streamed chunks while clearing the inline typing indicator on first token."""
    cleared = False
    for chunk in chunks:
        if chunk and not cleared:
            typing_holder.empty()
            cleared = True
        yield chunk
    if not cleared:
        typing_holder.empty()
_careerlens_coach_stage = components.declare_component(
    "careerlens_coach_stage",
    path=str(_COACH_STAGE_DIR),
)
_careerlens_coach_composer = components.declare_component(
    "careerlens_coach_composer",
    path=str(_COACH_COMPOSER_DIR),
)

_CARD_ICONS: dict[str, str] = {
    "compass": (
        '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><circle cx="12" cy="12" r="9"/>'
        '<polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/></svg>'
    ),
    "chart": (
        '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><path d="M18 20V10"/><path d="M12 20V4"/><path d="M6 20v-6"/></svg>'
    ),
    "doc": (
        '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>'
        '<polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/></svg>'
    ),
    "briefcase": (
        '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><rect x="3" y="7" width="18" height="13" rx="2"/>'
        '<path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>'
    ),
}


def _initials_for_name(name: str) -> str:
    parts = [p[0].upper() for p in name.strip().split() if p]
    return ("".join(parts[:2]) or "CL").upper()


def _format_msg_time(iso_ts: str) -> str:
    raw = (iso_ts or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%I:%M %p").lstrip("0")
    except ValueError:
        return raw[11:16] if len(raw) >= 16 else raw


def _build_workspace_context(
    db_path: Any,
    user: Any,
    *,
    selected_resume_id: int | None = None,
    use_resume: bool = True,
    include_profile: bool = True,
    resumes: list[dict[str, Any]] | None = None,
    profile_data: dict[str, Any] | None = None,
    ext_data: dict[str, Any] | None = None,
    has_loaded_ext: bool = False,
    recs_data: list[dict[str, Any]] | None = None,
    roadmap_data: list[dict[str, Any]] | None = None,
    readiness_data: list[dict[str, Any]] | None = None,
    interview_logs_data: list[dict[str, Any]] | None = None,
    include_vacancies: bool = True,
) -> dict[str, Any]:
    """Assemble strictly non-PII career intelligence context from SQLite repositories."""
    profile = (
        (
            profile_data
            if profile_data is not None
            else get_user_career_profile(db_path, actor=user, target_user_id=user.id)
        )
        if include_profile
        else {}
    )
    resolved_resumes = (
        resumes
        if resumes is not None
        else [
            r
            for r in list_user_resumes(db_path, actor=user, target_user_id=user.id)
            if r["extraction_status"] == "success"
        ]
    )
    latest_rid: int | None = None
    if use_resume and resolved_resumes:
        valid_ids = {int(r["id"]) for r in resolved_resumes}
        if selected_resume_id is not None and int(selected_resume_id) in valid_ids:
            latest_rid = int(selected_resume_id)
        else:
            latest_rid = int(resolved_resumes[0]["id"])
    ext = (
        ext_data
        if has_loaded_ext
        else (get_resume_extraction(db_path, actor=user, resume_id=latest_rid) if latest_rid else None)
    )
    recs = (
        recs_data
        if recs_data is not None
        else (
            list_user_recommendations(db_path, actor=user, resume_id=latest_rid)
            if latest_rid
            else []
        )
    )
    roadmap = (
        roadmap_data
        if roadmap_data is not None
        else list_learning_roadmap_items(db_path, actor=user, target_user_id=user.id)
    )
    readiness = (
        readiness_data
        if readiness_data is not None
        else list_readiness_history(db_path, actor=user, target_user_id=user.id, limit=1)
    )
    interview_logs = (
        interview_logs_data
        if interview_logs_data is not None
        else list_interview_practice_logs(db_path, actor=user, target_user_id=user.id, limit=10)
    )

    extracted_names: list[str] = (
        [
            str(s.get("display_name") or s.get("canonical_label"))
            for s in (ext.get("extracted_skills") or [])
        ]
        if ext
        else []
    )
    if include_profile:
        for sk in profile.get("self_assessed_skills") or []:
            if sk not in extracted_names:
                extracted_names.append(sk)

    upcoming = [r for r in roadmap if r["status"] != "completed"]
    next_ms = (
        f"{upcoming[0]['skill_name']} (~{upcoming[0]['estimated_hours']} hrs)"
        if upcoming
        else None
    )
    top_matches = [
        {
            "title": r["occupation_title"],
            "alignment_pct": round(float(r.get("alignment_score") or 0.0) * 100.0, 1),
        }
        for r in recs[:3]
    ]

    return {
        "target_category": profile.get("target_category_name"),
        "preferred_city": profile.get("preferred_city"),
        "experience_level": profile.get("experience_level"),
        "top_role": recs[0]["occupation_title"] if recs else None,
        "top_role_alignment_pct": (
            round(float(recs[0].get("alignment_score") or 0.0) * 100.0, 1) if recs else None
        ),
        "top_matches": top_matches,
        "readiness_score": readiness[0]["readiness_score"] if readiness else None,
        "extracted_skills": extracted_names,
        "missing_essential_skills": (
            list(recs[0].get("missing_essential_skills") or []) if recs else []
        ),
        "missing_optional_skills": (
            list(recs[0].get("missing_optional_skills") or []) if recs else []
        ),
        "roadmap_completed": sum(1 for r in roadmap if r["status"] == "completed"),
        "roadmap_in_progress": sum(1 for r in roadmap if r["status"] == "in_progress"),
        "roadmap_total": len(roadmap),
        "next_milestone": next_ms,
        "next_milestone_status": upcoming[0]["status"] if upcoming else None,
        "interview_practiced_count": len(interview_logs),
        "interview_recent_topics": [
            str(log.get("role_title") or "") for log in interview_logs[:4] if log.get("role_title")
        ],
        "matching_active_vacancies": (
            _gather_matching_vacancies_for_coach(
                db_path,
                extracted_names=extracted_names,
                profile=profile,
                ext=ext,
                recs=recs,
            )
            if include_vacancies
            else []
        ),
    }


def _gather_matching_vacancies_for_coach(
    db_path: Path,
    *,
    extracted_names: Sequence[str],
    profile: dict[str, Any],
    ext: dict[str, Any] | None,
    recs: list[dict[str, Any]],
    job_filter: Any = None,
    allow_live_fetch: bool = False,
) -> list[dict[str, Any]]:
    """Return top live-retrieved active SQLite vacancies matched cleanly for Coach grounding."""
    comp_filter = str(getattr(job_filter, "company_filter", "") or "").strip()
    city_filter = str(getattr(job_filter, "city_filter", "") or "")
    is_intern_q = bool(getattr(job_filter, "internship_only", False))
    try:
        cached_jobs = list_cached_vacancies(
            db_path,
            company_name=comp_filter or None,
            employment_type="internship" if is_intern_q else None,
            limit=120,
        )
        # On-demand live fetch for internship or feed-supported company queries
        if allow_live_fetch and is_intern_q and len(cached_jobs) < 5:
            settings = get_runtime_settings()
            mgr = JobSearchManager(settings)
            role_kws = list(getattr(job_filter, "role_keywords", ()) or ())
            kw_str = f"{role_kws[0]} intern" if role_kws else "intern"
            mgr.search_jobs(
                db_path,
                JobSearchQuery(
                    keywords=kw_str,
                    location=city_filter,
                    page=1,
                    results_per_page=20,
                    remote_only=bool(getattr(job_filter, "remote_only", False)),
                    employment_type="internship",
                ),
                provider_mode="internships_india",
                include_remote_supplement=True,
                bypass_cache=False,
            )
            cached_jobs = list_cached_vacancies(
                db_path,
                company_name=comp_filter or None,
                employment_type="internship",
                limit=120,
            )
        elif not cached_jobs and comp_filter:
            emp = match_employer_from_text(comp_filter)
            if emp and emp.feed_provider:
                settings = get_runtime_settings()
                mgr = JobSearchManager(settings)
                q = JobSearchQuery(
                    keywords=emp.company_name,
                    location=city_filter,
                    page=1,
                    results_per_page=25,
                )
                mgr.search_jobs(
                    db_path,
                    q,
                    provider_mode=emp.feed_provider,
                    bypass_cache=False,
                )
                cached_jobs = list_cached_vacancies(
                    db_path,
                    company_name=comp_filter,
                    limit=80,
                )
    except Exception:
        return []
    if not cached_jobs:
        return []

    exp_obj = (ext or {}).get("extracted_experience") or {}
    prof_yrs = float(exp_obj.get("total_years") or 0.0)
    exp_lvl = str(profile.get("experience_level") or "fresher")
    pref_city = str(city_filter or profile.get("preferred_city") or "")
    pref_cats = tuple(str(r.get("category_name") or "") for r in recs[:2] if r.get("category_name"))

    cand = VacancyMatchInput(
        confirmed_skills=tuple(extracted_names),
        resume_text="",
        professional_experience_years=prof_yrs,
        is_student=(exp_lvl == "student"),
        experience_level=exp_lvl,
        preferred_categories=pref_cats,
        preferred_cities=(pref_city,) if pref_city else (),
        target_employment_type="internship" if is_intern_q else "any",
    )
    ranked = rank_vacancies_for_candidate(cached_jobs, cand, reference_skills=extracted_names)
    ranked = filter_ranked_vacancies_for_query(ranked, job_filter, exp_lvl=exp_lvl)

    out: list[dict[str, Any]] = []
    for item in ranked[:6]:
        v = item.vacancy
        target_url = v.apply_url if is_valid_http_url(v.apply_url) else v.redirect_url
        stipend_lbl, _ = format_internship_compensation_badge(v)
        out.append(
            {
                "title": v.title,
                "company": v.company_name,
                "city": v.city or v.location_raw,
                "work_mode": v.work_mode,
                "employment_type": v.employment_type,
                "compensation_status": v.compensation_status,
                "stipend_label": stipend_lbl,
                "stipend_monthly_inr": v.stipend_monthly_inr,
                "eligible_grad_years": list(v.eligible_grad_years),
                "safety_status": v.safety_status,
                "fee_status": v.fee_status,
                "match_score": item.match_score,
                "eligibility_status": item.eligibility_status,
                "missing_skills": list(item.missing_required_skills[:4]),
                "apply_url": target_url if is_valid_http_url(target_url) else "",
            }
        )
    return out


def _copy_to_clipboard_script(text: str) -> None:
    safe_json = json.dumps(text).replace("</", "<\\/")
    components.html(
        f"""
        <script>
        (function() {{
          try {{
            const text = {safe_json};
            if (navigator.clipboard && navigator.clipboard.writeText) {{
              navigator.clipboard.writeText(text).catch(function() {{}});
            }}
          }} catch (e) {{}}
        }})();
        </script>
        """,
        height=0,
    )


def _switch_page_if_available(page_key: str) -> None:
    nav_pages = st.session_state.get("_cl_nav_pages") or {}
    target = nav_pages.get(page_key)
    if target is not None:
        st.switch_page(target)


def render_coach_page() -> None:
    """Render reference-aligned AI Career Coach with Google Gen AI SDK & persistent chats."""
    settings = get_runtime_settings()
    user = require_page_access(
        get_db_target(settings),
        allowed_roles=("user", "admin"),
        resource="ui:coach",
    )
    if user is None:
        return

    # Paint static Coach marker & skeleton immediately before DB reads.
    st.markdown(
        '<div class="cl-coach-page-marker" aria-hidden="true"></div>',
        unsafe_allow_html=True,
    )
    coach_loading_slot = st.empty()
    coach_loading_slot.markdown(
        '<h2 style="margin:0 0 0.4rem 0;font-size:1.35rem;color:#17143D;">AI Career Coach</h2>'
        '<div style="height:14px;width:46%;border-radius:6px;background:#ebe5ff;margin-bottom:0.8rem;"></div>',
        unsafe_allow_html=True,
    )

    raw_pref = st.session_state.get("cl_coach_selected_resume_id") or st.session_state.get(
        SESSION_SELECTED_RESUME_ID
    )
    preferred_rid = (
        raw_pref
        if (not isinstance(raw_pref, bool) and isinstance(raw_pref, int) and raw_pref > 0)
        else None
    )
    if st.session_state.get("cl_coach_conv_owner") != user.id:
        st.session_state["cl_coach_conv_owner"] = user.id
        st.session_state.pop("cl_coach_conv_id", None)
        st.session_state.pop("cl_coach_conv_picker", None)
        st.session_state.pop("cl_coach_is_fresh_new_chat", None)
        st.session_state.pop("cl_coach_last_unavailable", None)
        for tkey in (
            "cl_coach_copied_id",
            "cl_coach_last_error",
            "cl_coach_failed_prompt",
            "cl_coach_failed_conv_id",
            "cl_coach_last_error_code",
            "cl_coach_last_error_hint",
        ):
            st.session_state.pop(tkey, None)

    raw_conv_id = st.session_state.get("cl_coach_conv_id")
    requested_conv_id = str(raw_conv_id) if raw_conv_id else None
    workspace = load_user_workspace_bundle(
        get_db_target(settings),
        actor=user,
        target_user_id=user.id,
        include_privacy_prefs=True,
        include_profile=True,
        include_resumes=True,
        include_resume_bundle=True,
        preferred_resume_id=preferred_rid,
        only_successful_resume=True,
        include_resume_text=False,
        include_resume_extraction=True,
        include_resume_recommendations=True,
        include_roadmap_items=True,
        include_readiness_history=True,
        readiness_history_limit=1,
        include_interview_logs=True,
        interview_logs_limit=10,
        include_coach_conversations=True,
        include_coach_messages=True,
        coach_conversation_id=requested_conv_id,
        include_notifications=(user.role != "admin"),
    )
    if user.role != "admin":
        set_request_scoped_notifications(get_db_target(settings), user, workspace["notifications"])
    prefs = workspace["privacy_prefs"]
    share_workspace_ai = bool(prefs.get("consent_external_ai", False))
    last_unavail = bool(st.session_state.get("cl_coach_last_unavailable", False))
    last_err_hint = str(st.session_state.get("cl_coach_last_error_hint") or "").strip()
    if not settings.has_gemini_credentials:
        offline_notice: str | None = "Offline Summary Mode"
    elif last_unavail:
        offline_notice = "AI Temporarily Unavailable · Offline Summary"
    else:
        offline_notice = None
    coach_live_ready = settings.has_gemini_credentials and not last_unavail

    saved_resumes = [
        r for r in workspace["resumes"] if r["extraction_status"] == "success"
    ]
    if "cl_coach_use_resume" not in st.session_state:
        st.session_state["cl_coach_use_resume"] = bool(saved_resumes)
    if "cl_coach_include_profile" not in st.session_state:
        st.session_state["cl_coach_include_profile"] = True

    use_resume = bool(st.session_state.get("cl_coach_use_resume", bool(saved_resumes)))
    include_profile = bool(st.session_state.get("cl_coach_include_profile", True))

    selected_rid = workspace["selected_resume_id"]
    st.session_state["cl_coach_selected_resume_id"] = selected_rid

    active_resume_row = next(
        (r for r in saved_resumes if int(r["id"]) == selected_rid), None
    )
    active_resume_name = (
        str(active_resume_row.get("original_filename") or "")
        if active_resume_row is not None and use_resume
        else ""
    )

    bundle = workspace["resume_bundle"]
    ctx = _build_workspace_context(
        get_db_target(settings),
        user,
        selected_resume_id=selected_rid,
        use_resume=use_resume,
        include_profile=include_profile,
        resumes=saved_resumes,
        profile_data=workspace["profile"],
        ext_data=(bundle["extraction"] if (use_resume and bundle["exists"]) else None),
        has_loaded_ext=True,
        recs_data=(bundle["recommendations"] if (use_resume and bundle["exists"]) else []),
        roadmap_data=workspace["roadmap_items"],
        readiness_data=workspace["readiness_history"],
        interview_logs_data=workspace["interview_logs"],
        include_vacancies=False,
    )
    char_uri = load_asset_data_uri(
        str(settings.project_root / "assets" / "coach_robot_mascot.webp")
    )
    user_initials = _initials_for_name(user.full_name or user.username)
    coach_loading_slot.empty()

    c_main, c_ctx = st.columns([2.35, 0.95], gap="large")

    # ------------------------------------------------------------------
    # Right Column: Clean Collapsible Workspace Context Panel
    # ------------------------------------------------------------------
    with c_ctx:
        st.markdown(
            '<div class="cl-coach-ctx-anchor" aria-hidden="true"></div>',
            unsafe_allow_html=True,
        )
        with st.container(key="cl_coach_ctx_cards"):
            show_ctx = st.checkbox("User Context Panel", value=True, key="cl_coach_show_ctx")
            if show_ctx:
                target_role = (
                    ctx.get("top_role") or ctx.get("target_category") or "Not selected yet"
                )
                align_pct = ctx.get("top_role_alignment_pct")
                align_note = (
                    f"{align_pct}% alignment match"
                    if align_pct is not None
                    else (ctx.get("preferred_city") or "Set profile in Career & Skill Gap")
                )
                st.markdown(
                    '<div class="cl-ctx-card">'
                    '<div class="cl-ctx-label">Target Career</div>'
                    f'<div class="cl-ctx-value">{esc(target_role)}</div>'
                    f'<div class="cl-kpi-note" style="margin-top:0.2rem;">{esc(align_note)}</div>'
                    "</div>",
                    unsafe_allow_html=True,
                )

                skills = list(ctx.get("extracted_skills") or [])
                if skills:
                    shown = skills[:5]
                    extra = len(skills) - len(shown)
                    pills_html = " ".join(
                        '<span class="cl-badge cl-badge-cyan" style="margin:2px 2px 2px 0;">'
                        f"{esc(s)}</span>"
                        for s in shown
                    )
                    if extra > 0:
                        pills_html += (
                            ' <span class="cl-badge cl-badge-ref" style="margin:2px 0;">'
                            f"+{extra}</span>"
                        )
                else:
                    pills_html = '<div class="cl-kpi-note">Upload a resume or select skills.</div>'

                st.markdown(
                    '<div class="cl-ctx-card">'
                    '<div class="cl-ctx-label">Tracked Skills</div>'
                    f'<div style="margin-top:0.25rem;">{pills_html}</div>'
                    "</div>",
                    unsafe_allow_html=True,
                )

                readiness_val = ctx.get("readiness_score")
                if readiness_val is not None:
                    r_num = max(0.0, min(100.0, float(readiness_val)))
                    r_html = (
                        f'<div class="cl-ctx-value">{r_num:.0f}%</div>'
                        '<div class="cl-progress-track" style="margin-top:0.45rem;">'
                        f'<div class="cl-progress-fill" style="width:{r_num:.0f}%;"></div></div>'
                    )
                else:
                    r_html = (
                        '<div class="cl-ctx-value">--</div>'
                        '<div class="cl-kpi-note" style="margin-top:0.2rem;">'
                        "Upload a resume to calculate score.</div>"
                    )
                st.markdown(
                    '<div class="cl-ctx-card">'
                    '<div class="cl-ctx-label">Readiness Score</div>'
                    f"{r_html}"
                    "</div>",
                    unsafe_allow_html=True,
                )

                ms_txt = ctx.get("next_milestone") or (
                    "All saved milestones completed!"
                    if ctx.get("roadmap_total")
                    else "Generate your Learning Roadmap"
                )
                rm_total = ctx.get("roadmap_total", 0)
                rm_note = f"{ctx.get('roadmap_completed', 0)}/{rm_total} completed"
                st.markdown(
                    '<div class="cl-ctx-card">'
                    '<div class="cl-ctx-label">Current Learning Milestone</div>'
                    f'<div class="cl-ctx-value" style="font-size:0.9rem;">{esc(ms_txt)}</div>'
                    f'<div class="cl-kpi-note" style="margin-top:0.2rem;">{esc(rm_note)}</div>'
                    "</div>",
                    unsafe_allow_html=True,
                )

                nav1, nav2 = st.columns(2, gap="small")
                with nav1:
                    if st.button("Skill Gap", key="cl_coach_nav_gap", use_container_width=True):
                        _switch_page_if_available("recommendations")
                with nav2:
                    if st.button("Roadmap", key="cl_coach_nav_rm", use_container_width=True):
                        _switch_page_if_available("roadmap")

                st.caption(
                    "Saved profile & skills are included in AI answers (manage in Settings & Privacy)."
                    if share_workspace_ai
                    else "Private view: saved resume & profile data stay local unless shared in Settings & Privacy."
                )

    # ------------------------------------------------------------------
    # Left/Main Column: Compact Topbar, Scrollable Chat & Fixed Bottom Composer
    # ------------------------------------------------------------------
    with c_main:
        st.markdown(
            '<div class="cl-coach-main-anchor" aria-hidden="true"></div>',
            unsafe_allow_html=True,
        )

        def _clear_transient_thread_state() -> None:
            for tkey in (
                "cl_coach_copied_id",
                "cl_coach_last_error",
                "cl_coach_failed_prompt",
                "cl_coach_failed_conv_id",
                "cl_coach_last_error_code",
                "cl_coach_last_error_hint",
            ):
                st.session_state.pop(tkey, None)

        def _start_new_coach_conversation(existing_ids: set[str] | None = None) -> None:
            """Create a genuinely fresh unique conversation ID on every + New Chat click."""
            cur_id = str(st.session_state.get("cl_coach_conv_id") or "")
            taken = set(existing_ids or ())
            if cur_id:
                taken.add(cur_id)
            new_id = f"chat-{uuid.uuid4().hex[:10]}"
            while new_id in taken:
                new_id = f"chat-{uuid.uuid4().hex[:10]}"
            st.session_state["cl_coach_conv_id"] = new_id
            st.session_state["cl_coach_conv_picker"] = None
            st.session_state["cl_coach_is_fresh_new_chat"] = True
            st.session_state["cl_coach_scroll_seq"] = 0
            st.session_state["cl_coach_upload_drawer_open"] = False
            st.session_state["cl_coach_resume_picker_open"] = False
            st.session_state.pop("cl_coach_flash_msg", None)
            st.session_state.pop("cl_coach_last_unavailable", None)
            st.session_state.pop("cl_coach_thinking", None)
            _clear_transient_thread_state()

        def _on_conv_picker_change() -> None:
            """Switch active conversation only on explicit user dropdown selection."""
            picked = str(st.session_state.get("cl_coach_conv_picker") or "").strip()
            if picked and picked != str(st.session_state.get("cl_coach_conv_id") or ""):
                st.session_state["cl_coach_conv_id"] = picked
                st.session_state["cl_coach_is_fresh_new_chat"] = False
                st.session_state.pop("cl_coach_last_unavailable", None)
                st.session_state.pop("cl_coach_thinking", None)
                _clear_transient_thread_state()

        conversations = workspace["coach_conversations"]
        if "cl_coach_conv_id" not in st.session_state:
            initial_conv_id = str(
                workspace["selected_coach_conversation_id"]
                or (conversations[0]["conversation_id"] if conversations else "default")
            )
            st.session_state["cl_coach_conv_id"] = initial_conv_id
            st.session_state["cl_coach_conv_picker"] = initial_conv_id
        active_conv_id = str(st.session_state["cl_coach_conv_id"])

        history = (
            workspace["coach_messages"]
            if active_conv_id == str(workspace["selected_coach_conversation_id"] or "")
            else list_ai_coach_messages(
                get_db_target(settings),
                actor=user,
                target_user_id=user.id,
                conversation_id=active_conv_id,
            )
        )

        # 1) Fixed Compact Top Header & Multi-Conversation Bar
        with st.container(key="cl_coach_topbar"):
            with st.container(key="cl_coach_status_head"):
                if history:
                    hdr_avatar = (
                        f'<img class="cl-coach-mini-avatar" src="{char_uri}" alt="" />'
                        if char_uri
                        else '<span class="cl-coach-mini-dot">AI</span>'
                    )
                    offline_chip = (
                        f'<span class="cl-badge cl-badge-cyan">{esc(offline_notice)}</span>'
                        if offline_notice
                        else ""
                    )
                    st.markdown(
                        '<div class="cl-coach-compact-head">'
                        f'<div class="cl-coach-compact-id">{hdr_avatar}'
                        '<div><div class="cl-coach-compact-title">AI Career Coach</div>'
                        '<div class="cl-coach-compact-sub">Your personal career assistant</div>'
                        "</div></div>"
                        f"{offline_chip}"
                        "</div>",
                        unsafe_allow_html=True,
                    )
                elif offline_notice:
                    hint_suffix = f" — {last_err_hint}" if last_err_hint else ""
                    st.markdown(
                        '<div class="cl-offline-notice">'
                        f"<span>{esc(offline_notice + hint_suffix)}</span>"
                        "</div>",
                        unsafe_allow_html=True,
                    )

            existing_conv_ids = {str(c["conversation_id"]) for c in conversations}
            tb1, tb2, tb3 = st.columns([0.24, 0.50, 0.26], gap="small")
            with tb1:
                st.button(
                    "+ New Chat",
                    key="cl_coach_new_chat",
                    on_click=_start_new_coach_conversation,
                    kwargs={"existing_ids": existing_conv_ids},
                    use_container_width=True,
                )

            with tb2:
                if conversations:
                    conv_ids = [c["conversation_id"] for c in conversations]
                    conv_labels = {
                        c["conversation_id"]: (
                            f"{c['title']} ({c['message_count']} msgs · "
                            f"{_format_msg_time(str(c['last_updated_at']))})"
                        )
                        for c in conversations
                    }
                    expected_picker = active_conv_id if active_conv_id in conv_ids else None
                    if st.session_state.get("cl_coach_conv_picker") != expected_picker:
                        st.session_state["cl_coach_conv_picker"] = expected_picker
                    picker_idx = (
                        conv_ids.index(active_conv_id) if active_conv_id in conv_ids else None
                    )
                    st.selectbox(
                        "Conversation History",
                        options=conv_ids,
                        index=picker_idx,
                        placeholder="New Conversation (Unsaved)",
                        format_func=lambda cid: conv_labels.get(cid, cid),
                        label_visibility="collapsed",
                        key="cl_coach_conv_picker",
                        on_change=_on_conv_picker_change,
                    )
                else:
                    st.caption("Current session ready · History persists automatically")

            with tb3:
                active_meta = next(
                    (c for c in conversations if c["conversation_id"] == active_conv_id), None
                )
                with st.popover("History / Edit", use_container_width=True):
                    if active_meta:
                        new_name = st.text_input(
                            "Rename Conversation",
                            value=str(active_meta["title"]),
                            key=f"cl_coach_rename_input_{active_conv_id}",
                        )
                        if st.button(
                            "Save Name",
                            key="cl_coach_rename_btn",
                            use_container_width=True,
                        ):
                            try:
                                rename_ai_coach_conversation(
                                    get_db_target(settings),
                                    actor=user,
                                    target_user_id=user.id,
                                    conversation_id=active_conv_id,
                                    new_title=new_name,
                                )
                                st.rerun()
                            except ValueError as exc:
                                st.error(str(exc))

                        if st.button(
                            "Delete Conversation",
                            key="cl_coach_delete_conv",
                            use_container_width=True,
                        ):
                            clear_ai_coach_messages(
                                get_db_target(settings),
                                actor=user,
                                target_user_id=user.id,
                                conversation_id=active_conv_id,
                            )
                            remaining = list_ai_coach_conversations(
                                get_db_target(settings), actor=user, target_user_id=user.id
                            )
                            next_conv_id = (
                                remaining[0]["conversation_id"] if remaining else "default"
                            )
                            st.session_state["cl_coach_conv_id"] = next_conv_id
                            st.session_state["cl_coach_is_fresh_new_chat"] = not bool(remaining)
                            _clear_transient_thread_state()
                            st.rerun()
                    else:
                        st.caption("Send a message first to save, rename, or delete this thread.")

        # 2) Independently Scrollable Conversation Area
        role_hint = ctx.get("top_role") or ctx.get("target_category") or "India IT Career Guidance"
        skill_hint = f"{len(ctx.get('extracted_skills') or [])} tracked skill(s)"
        is_thinking = bool(st.session_state.get("cl_coach_thinking", False))

        picked_question: str | None = None
        regenerate_target: dict[str, Any] | None = None
        retry_prompt: str | None = None

        scroll_box = st.container(key="cl_coach_scroll_box")
        with scroll_box:
            _careerlens_coach_stage(
                gemini_connected=coach_live_ready,
                is_thinking=is_thinking,
                offline_label=offline_notice or "",
                context_hint=f"{role_hint} · {skill_hint}",
                key="cl_coach_hero_stage",
            )

            q_cols = st.columns(4, gap="small")
            for idx, card in enumerate(SUGGESTED_COACH_CARDS):
                with q_cols[idx]:
                    with st.container(key=f"cl_coach_card_{idx}"):
                        icon_svg = _CARD_ICONS.get(card["icon"], _CARD_ICONS["compass"])
                        st.markdown(
                            '<div class="cl-sq-head">'
                            f'<span class="cl-sq-icon">{icon_svg}</span>'
                            '<span class="cl-sq-hint">Ask &rarr;</span>'
                            "</div>",
                            unsafe_allow_html=True,
                        )
                        if st.button(
                            card["question"],
                            key=f"cl_coach_sq_btn_{idx}",
                            use_container_width=True,
                        ):
                            picked_question = card["question"]

            if not history and not picked_question:
                empty_img = (
                    f'<img class="cl-empty-box-img" src="{char_uri}" alt="" />'
                    if char_uri
                    else ""
                )
                is_fresh_chat = bool(
                    st.session_state.get("cl_coach_is_fresh_new_chat") or conversations
                )
                empty_title = (
                    "New Conversation Started" if is_fresh_chat else "Ready when you are"
                )
                empty_desc = (
                    f"This is a fresh, empty thread — your previous {len(conversations)} "
                    "conversation(s) remain saved in the History selector above. Pick a "
                    "quick card or ask in English, Hindi, or Hinglish below to auto-title "
                    "and save this chat."
                    if conversations
                    else "Pick one of the four quick cards above or ask in English, Hindi, "
                    "or Hinglish below to start personalized career coaching."
                )
                st.markdown(
                    '<div class="cl-empty-box" style="margin-top:0.65rem;">'
                    + empty_img
                    + "<div>"
                    '<div class="cl-card-title" style="margin-bottom:0.2rem;">'
                    f"{esc(empty_title)}</div>"
                    '<div class="cl-kpi-note">'
                    f"{esc(empty_desc)}"
                    "</div></div></div>",
                    unsafe_allow_html=True,
                )
            elif history:
                for i, msg in enumerate(history):
                    mid = int(msg["id"])
                    ts_lbl = _format_msg_time(str(msg.get("created_at") or ""))
                    if msg["role"] == "user":
                        st.markdown(
                            '<div class="cl-msg-row cl-msg-user">'
                            '<div class="cl-bubble-user">'
                            f'<div class="cl-bubble-text">{esc(msg["message_text"])}</div>'
                            '<div class="cl-msg-meta" style="text-align:right;">'
                            f"{esc(ts_lbl)}</div>"
                            "</div>"
                            f'<div class="cl-user-avatar">{esc(user_initials)}</div>'
                            "</div>",
                            unsafe_allow_html=True,
                        )
                    else:
                        with st.container(key=f"cl_bot_msg_{mid}"):
                            prov = str(msg.get("provider_name") or "CareerLens AI")
                            is_live_src = (
                                "Gemini" in prov
                                and "Summary" not in prov
                                and "Fallback" not in prov
                            )
                            avatar_html = (
                                f'<img class="cl-bot-avatar" src="{char_uri}" alt="" />'
                                if char_uri
                                else ""
                            )
                            offline_tag = (
                                ""
                                if is_live_src
                                else '<span class="cl-badge cl-badge-cyan">Offline Summary</span> '
                            )
                            st.markdown(
                                '<div class="cl-bot-head">'
                                f'<span class="cl-bot-id">{avatar_html}'
                                "<span>CareerLens AI Coach</span></span>"
                                f'<span>{offline_tag}'
                                f'<span class="cl-msg-meta">{esc(ts_lbl)}</span></span>'
                                "</div>",
                                unsafe_allow_html=True,
                            )
                            st.markdown(msg["message_text"])
                            followup_picked = render_coach_visual_block(
                                msg_id=mid,
                                raw_visual_payload=msg.get("visual_payload"),
                                settings=settings,
                                user=user,
                                ctx=ctx,
                                share_workspace_ai=share_workspace_ai,
                                selected_resume_id=selected_rid,
                            )
                            if followup_picked and not picked_question:
                                picked_question = followup_picked

                            act1, act2, _ = st.columns([0.16, 0.22, 0.62], gap="small")
                            with act1:
                                if st.button("Copy", key=f"cl_coach_copy_{mid}"):
                                    _copy_to_clipboard_script(str(msg["message_text"]))
                                    st.session_state["cl_coach_copied_id"] = mid
                                    st.toast("Copied response to clipboard.")
                            with act2:
                                if st.button("Regenerate", key=f"cl_coach_regen_{mid}"):
                                    prior_user = next(
                                        (
                                            history[j]
                                            for j in range(i - 1, -1, -1)
                                            if history[j]["role"] == "user"
                                        ),
                                        None,
                                    )
                                    if prior_user is not None:
                                        regenerate_target = {
                                            "assistant_id": mid,
                                            "question": str(prior_user["message_text"]),
                                            "history_before": history[: max(0, i - 1)],
                                        }

                            if st.session_state.get("cl_coach_copied_id") == mid:
                                with st.expander("Selectable Copy Text", expanded=False):
                                    st.code(str(msg["message_text"]), language=None)

            err_msg = str(st.session_state.get("cl_coach_last_error") or "").strip()
            failed_q = str(st.session_state.get("cl_coach_failed_prompt") or "").strip()
            failed_conv = str(st.session_state.get("cl_coach_failed_conv_id") or "")
            if err_msg and failed_q and (not failed_conv or failed_conv == active_conv_id):
                st.markdown(
                    '<div class="cl-coach-error-card" role="alert">'
                    '<div class="cl-coach-error-title">Could not generate a response</div>'
                    f'<div class="cl-coach-error-desc">{esc(err_msg)}</div>'
                    "</div>",
                    unsafe_allow_html=True,
                )
                err_c1, err_c2, _ = st.columns([0.18, 0.2, 0.62], gap="small")
                with err_c1:
                    if st.button("Retry", type="primary", key="cl_coach_retry_btn"):
                        st.session_state.pop("cl_coach_last_error", None)
                        st.session_state.pop("cl_coach_failed_conv_id", None)
                        retry_prompt = str(
                            st.session_state.pop("cl_coach_failed_prompt", "") or ""
                        ).strip()
                with err_c2:
                    if st.button("Dismiss", key="cl_coach_dismiss_err_btn"):
                        st.session_state.pop("cl_coach_last_error", None)
                        st.session_state.pop("cl_coach_failed_prompt", None)
                        st.session_state.pop("cl_coach_failed_conv_id", None)
                        st.rerun()

        # 3) Compact Plus-Menu Drawers & Active Context Chips (above composer)
        with st.container(key="cl_coach_aux_strip"):
            if flash_msg := st.session_state.pop("cl_coach_flash_msg", None):
                st.toast(str(flash_msg))

            if st.session_state.get("cl_coach_upload_drawer_open"):
                with st.container(key="cl_coach_upload_drawer"):
                    st.markdown("**Attach a Resume for Coaching**")
                    st.caption(
                        "Validated locally (PDF/TXT). Raw resume files stay local; saved skills are "
                        "included in AI replies only when enabled in Settings & Privacy."
                    )
                    up_file = st.file_uploader(
                        "Choose a PDF or TXT resume file",
                        type=["pdf", "txt"],
                        accept_multiple_files=False,
                        key="cl_coach_resume_uploader",
                    )
                    uc1, uc2 = st.columns([1.4, 1.0], gap="small")
                    with uc1:
                        if st.button(
                            "Analyze & Attach",
                            type="primary",
                            key="cl_coach_upload_go",
                            use_container_width=True,
                        ):
                            if up_file is None:
                                st.warning("Select a `.pdf` or `.txt` file first.")
                            else:
                                try:
                                    matcher = get_career_matcher_cached(
                                        db_target_cache_key(settings), "active"
                                    )
                                    vocab = get_skill_vocabulary_cached(
                                        db_target_cache_key(settings), "active"
                                    )
                                    res = process_and_store_resume(
                                        get_db_target(settings),
                                        settings.uploads_dir,
                                        actor=user,
                                        filename=up_file.name,
                                        content=up_file.getvalue(),
                                        matcher=matcher,
                                        vocabulary=vocab,
                                    )
                                    if res.extraction_status == "success":
                                        st.session_state[SESSION_SELECTED_RESUME_ID] = res.resume_id
                                        st.session_state["cl_coach_selected_resume_id"] = (
                                            res.resume_id
                                        )
                                        st.session_state["cl_coach_use_resume"] = True
                                        st.session_state["cl_coach_upload_drawer_open"] = False
                                        st.session_state["cl_coach_flash_msg"] = (
                                            f"Attached {res.original_filename} to coach context."
                                        )
                                        st.rerun()
                                    else:
                                        st.warning(
                                            res.error_message
                                            or "Resume could not be parsed cleanly."
                                        )
                                except Exception as exc:
                                    st.error(f"Upload failed safely: {exc}")
                    with uc2:
                        if st.button(
                            "Cancel",
                            key="cl_coach_upload_cancel",
                            use_container_width=True,
                        ):
                            st.session_state["cl_coach_upload_drawer_open"] = False
                            st.rerun()

            if st.session_state.get("cl_coach_resume_picker_open"):
                with st.container(key="cl_coach_resume_picker_drawer"):
                    st.markdown("**Choose Saved Resume Context**")
                    if not saved_resumes:
                        st.caption("No analyzed resumes found yet. Upload one to attach skills.")
                        rp1, rp2 = st.columns(2, gap="small")
                        with rp1:
                            if st.button(
                                "Upload Resume",
                                type="primary",
                                key="cl_coach_picker_open_up",
                                use_container_width=True,
                            ):
                                st.session_state["cl_coach_resume_picker_open"] = False
                                st.session_state["cl_coach_upload_drawer_open"] = True
                                st.rerun()
                        with rp2:
                            if st.button(
                                "Close",
                                key="cl_coach_picker_close_empty",
                                use_container_width=True,
                            ):
                                st.session_state["cl_coach_resume_picker_open"] = False
                                st.rerun()
                    else:
                        r_ids = [int(r["id"]) for r in saved_resumes]
                        r_labels = {
                            int(r["id"]): (
                                f"{r['original_filename']} ({str(r.get('uploaded_at') or '')[:10]})"
                            )
                            for r in saved_resumes
                        }
                        default_idx = r_ids.index(selected_rid) if selected_rid in r_ids else 0
                        picked_rid = st.selectbox(
                            "Saved Resume",
                            options=r_ids,
                            index=default_idx,
                            format_func=lambda rid: r_labels.get(rid, str(rid)),
                            key="cl_coach_saved_resume_select",
                        )
                        rp1, rp2, rp3 = st.columns(3, gap="small")
                        with rp1:
                            if st.button(
                                "Attach",
                                type="primary",
                                key="cl_coach_picker_attach",
                                use_container_width=True,
                            ):
                                st.session_state["cl_coach_selected_resume_id"] = int(picked_rid)
                                st.session_state[SESSION_SELECTED_RESUME_ID] = int(picked_rid)
                                st.session_state["cl_coach_use_resume"] = True
                                st.session_state["cl_coach_resume_picker_open"] = False
                                st.session_state["cl_coach_flash_msg"] = "Resume context attached."
                                st.rerun()
                        with rp2:
                            if st.button(
                                "Detach",
                                key="cl_coach_picker_detach",
                                use_container_width=True,
                            ):
                                st.session_state["cl_coach_use_resume"] = False
                                st.session_state["cl_coach_resume_picker_open"] = False
                                st.session_state["cl_coach_flash_msg"] = "Resume context detached."
                                st.rerun()
                        with rp3:
                            if st.button(
                                "Close",
                                key="cl_coach_picker_close",
                                use_container_width=True,
                            ):
                                st.session_state["cl_coach_resume_picker_open"] = False
                                st.rerun()

            if active_resume_name or not include_profile:
                chip_parts: list[str] = []
                if active_resume_name:
                    chip_parts.append(
                        f'<span class="cl-ctx-chip">Resume: {esc(active_resume_name)}</span>'
                    )
                if include_profile:
                    chip_parts.append('<span class="cl-ctx-chip">Career Profile: On</span>')
                else:
                    chip_parts.append(
                        '<span class="cl-ctx-chip is-muted">Career Profile: Off</span>'
                    )
                st.markdown(
                    '<div class="cl-ctx-chips-row">' + "".join(chip_parts) + "</div>",
                    unsafe_allow_html=True,
                )

        # 4) Permanently Bottom-Anchored ChatGPT-Style Composer
        composer_evt: Any = None
        with st.container(key="cl_coach_composer_dock"):
            composer_evt = _careerlens_coach_composer(
                conv_id=active_conv_id,
                is_thinking=is_thinking,
                submitted_nonce=str(st.session_state.get("cl_coach_submitted_nonce") or ""),
                scroll_seq=int(st.session_state.get("cl_coach_scroll_seq", 0)),
                has_resume=bool(saved_resumes),
                use_resume=use_resume,
                active_resume_name=active_resume_name,
                include_profile=include_profile,
                suggested_questions=[c["question"] for c in SUGGESTED_COACH_CARDS],
                key="cl_coach_composer_widget",
                default=None,
            )
            st.markdown(
                '<div class="cl-coach-disclosure">'
                "Submitted chat messages are processed by Google Gemini. "
                "Saved records stay private unless shared."
                "</div>",
                unsafe_allow_html=True,
            )

        raw_typed: str | None = None
        submitted_event_nonce: str = ""
        if isinstance(composer_evt, dict):
            evt_nonce = str(composer_evt.get("nonce") or "")
            if evt_nonce and evt_nonce != st.session_state.get("cl_coach_last_composer_nonce"):
                st.session_state["cl_coach_last_composer_nonce"] = evt_nonce
                evt_type = str(composer_evt.get("type") or "")
                if evt_type == "action":
                    act = str(composer_evt.get("action") or "")
                    if act == "upload_resume":
                        st.session_state["cl_coach_resume_picker_open"] = False
                        st.session_state["cl_coach_upload_drawer_open"] = not bool(
                            st.session_state.get("cl_coach_upload_drawer_open")
                        )
                        st.rerun()
                    elif act == "use_existing_resume":
                        st.session_state["cl_coach_upload_drawer_open"] = False
                        if not saved_resumes or len(saved_resumes) > 1:
                            st.session_state["cl_coach_resume_picker_open"] = not bool(
                                st.session_state.get("cl_coach_resume_picker_open")
                            )
                        else:
                            new_use = not use_resume
                            st.session_state["cl_coach_use_resume"] = new_use
                            st.session_state["cl_coach_flash_msg"] = (
                                f"Attached {saved_resumes[0]['original_filename']}."
                                if new_use
                                else "Detached saved resume from chat context."
                            )
                        st.rerun()
                    elif act == "toggle_profile":
                        new_prof = not include_profile
                        st.session_state["cl_coach_include_profile"] = new_prof
                        st.session_state["cl_coach_flash_msg"] = (
                            "Career Profile included in coach context."
                            if new_prof
                            else "Career Profile excluded from coach context."
                        )
                        st.rerun()
                elif evt_type == "submit":
                    candidate_txt = str(composer_evt.get("text") or "").strip()
                    if candidate_txt:
                        raw_typed = candidate_txt
                        submitted_event_nonce = evt_nonce

        # 5) Dispatch Regeneration OR New Prompt (streams inside scroll_box)
        active_prompt: str | None = None
        prompt_history: list[dict[str, Any]] = history
        is_regen = False

        if regenerate_target is not None:
            delete_ai_coach_messages_after(
                get_db_target(settings),
                actor=user,
                target_user_id=user.id,
                conversation_id=active_conv_id,
                min_message_id_inclusive=int(regenerate_target["assistant_id"]),
            )
            active_prompt = str(regenerate_target["question"])
            prompt_history = list(regenerate_target["history_before"])
            is_regen = True
        elif retry_prompt:
            active_prompt = retry_prompt
            if (
                prompt_history
                and prompt_history[-1].get("role") == "user"
                and str(prompt_history[-1].get("message_text") or "").strip() == retry_prompt
            ):
                prompt_history = list(prompt_history[:-1])
            is_regen = True
        else:
            active_prompt = picked_question or raw_typed

        if active_prompt:
            st.session_state["cl_coach_is_fresh_new_chat"] = False
            st.session_state.pop("cl_coach_last_error", None)
            st.session_state.pop("cl_coach_failed_prompt", None)
            st.session_state.pop("cl_coach_failed_conv_id", None)
            with scroll_box:
                if not is_regen:
                    append_ai_coach_message(
                        get_db_target(settings),
                        actor=user,
                        target_user_id=user.id,
                        role="user",
                        provider_name="user",
                        message_text=active_prompt,
                        conversation_id=active_conv_id,
                    )
                    st.markdown(
                        '<div class="cl-msg-row cl-msg-user">'
                        '<div class="cl-bubble-user">'
                        f'<div class="cl-bubble-text">{esc(active_prompt)}</div>'
                        "</div>"
                        f'<div class="cl-user-avatar">{esc(user_initials)}</div>'
                        "</div>",
                        unsafe_allow_html=True,
                    )

                typing_holder = st.empty()
                typing_holder.markdown(_inline_typing_markup(), unsafe_allow_html=True)
                try:
                    active_plan = plan_coach_response_intent(
                        active_prompt,
                        consent_external_ai=share_workspace_ai,
                        workspace_context=ctx if share_workspace_ai else {},
                    )
                    dispatch_ctx = dict(ctx) if share_workspace_ai else {}
                    if active_plan.requires_live_jobs and active_plan.job_filter is not None:
                        matched_jobs = _gather_matching_vacancies_for_coach(
                            get_db_target(settings),
                            extracted_names=(
                                list(ctx.get("extracted_skills") or [])
                                if share_workspace_ai
                                else []
                            ),
                            profile={
                                "experience_level": ctx.get("experience_level") or "fresher",
                                "preferred_city": ctx.get("preferred_city") or "",
                            },
                            ext=None,
                            recs=[],
                            job_filter=active_plan.job_filter,
                            allow_live_fetch=True,
                        )
                        dispatch_ctx["matching_active_vacancies"] = matched_jobs
                        comp_name = str(getattr(active_plan.job_filter, "company_filter", "") or "")
                        mentioned = list(
                            getattr(active_plan.job_filter, "mentioned_companies", ()) or ()
                        )
                        target_co = comp_name or (mentioned[0] if len(mentioned) == 1 else "")
                        if target_co:
                            emp_match = match_employer_from_text(target_co)
                            if emp_match is not None:
                                dispatch_ctx["company_portal_info"] = {
                                    "company_name": emp_match.company_name,
                                    "career_portal_url": emp_match.career_portal_url,
                                    "feed_supported": bool(emp_match.feed_provider),
                                    "integration_note": emp_match.integration_note,
                                }
                        elif mentioned:
                            portals = []
                            for mname in mentioned:
                                emp_m = match_employer_from_text(mname)
                                if emp_m is not None:
                                    portals.append(
                                        {
                                            "company_name": emp_m.company_name,
                                            "career_portal_url": emp_m.career_portal_url,
                                            "feed_supported": bool(emp_m.feed_provider),
                                        }
                                    )
                            if portals:
                                dispatch_ctx["mentioned_company_portals"] = portals
                    elif share_workspace_ai:
                        dispatch_ctx["matching_active_vacancies"] = (
                            _gather_matching_vacancies_for_coach(
                                get_db_target(settings),
                                extracted_names=list(ctx.get("extracted_skills") or []),
                                profile=workspace["profile"] if include_profile else {},
                                ext=(bundle["extraction"] if (use_resume and bundle["exists"]) else None),
                                recs=(
                                    bundle["recommendations"]
                                    if (use_resume and bundle["exists"])
                                    else []
                                ),
                                allow_live_fetch=False,
                            )
                        )
                    chunk_iter, outcome = stream_coach_reply(
                        settings=settings,
                        question=active_prompt,
                        consent_external_ai=share_workspace_ai,
                        workspace_context=dispatch_ctx,
                        history=prompt_history,
                        db_path=get_db_target(settings),
                        plan=active_plan,
                    )
                    streamed_out = st.write_stream(
                        _stream_with_typing_handoff(chunk_iter, typing_holder)
                    )
                    is_prov_unavail = (
                        outcome.get("status") != "live_ai" and settings.has_gemini_credentials
                    )
                    st.session_state["cl_coach_last_unavailable"] = is_prov_unavail
                    if is_prov_unavail:
                        st.session_state["cl_coach_last_error_code"] = str(
                            outcome.get("error_code") or ""
                        )
                        st.session_state["cl_coach_last_error_hint"] = str(
                            outcome.get("error_message") or ""
                        )
                    else:
                        st.session_state.pop("cl_coach_last_error_code", None)
                        st.session_state.pop("cl_coach_last_error_hint", None)
                    final_text = str(outcome.get("full_text") or streamed_out or "").strip()
                    append_ai_coach_message(
                        get_db_target(settings),
                        actor=user,
                        target_user_id=user.id,
                        role="assistant",
                        provider_name=str(outcome.get("provider_label") or "CareerLens AI"),
                        message_text=final_text,
                        used_context=dict(outcome.get("used_context_summary") or {}),
                        visual_payload=dict(outcome.get("visual_payload") or {}),
                        conversation_id=active_conv_id,
                    )
                except Exception as exc:
                    typing_holder.empty()
                    logger.warning("AI Career Coach response generation failed cleanly: %s", exc)
                    st.session_state["cl_coach_failed_prompt"] = active_prompt
                    st.session_state["cl_coach_failed_conv_id"] = active_conv_id
                    st.session_state["cl_coach_last_error"] = (
                        "Unable to reach the AI assistant right now. Your question is saved "
                        "above—click Retry to generate the response again."
                    )
                    if submitted_event_nonce:
                        st.session_state["cl_coach_submitted_nonce"] = submitted_event_nonce
                    st.rerun()
            if submitted_event_nonce:
                st.session_state["cl_coach_submitted_nonce"] = submitted_event_nonce
            st.session_state["cl_coach_scroll_seq"] = (
                int(st.session_state.get("cl_coach_scroll_seq", 0)) + 1
            )
            st.rerun()


if __name__ == "__main__":
    render_coach_page()
