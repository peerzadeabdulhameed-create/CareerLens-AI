"""Module 7: Comprehensive IT Interview Studio (Mock AI, Evaluation, Coding, Timers & Analytics)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components

from careerlens.db.repositories import (
    create_interview_session,
    get_interview_session,
    list_coding_submissions,
    list_interview_sessions,
    list_interview_turns,
    load_user_workspace_bundle,
    log_coding_submission,
    log_interview_practice,
    record_interview_turn,
    update_interview_session_state,
)
from careerlens.nlp.coding_practice import (
    CODING_DIFFICULTIES,
    CODING_LANGUAGES,
    CodingProblem,
    evaluate_coding_submission,
    get_coding_problem,
    list_coding_problems,
)
from careerlens.nlp.interview_prep import (
    EXPERIENCE_TRACKS,
    INTERVIEW_CATEGORIES,
    CandidateInterviewContext,
    build_candidate_interview_context,
    build_session_final_report,
    category_display_label,
    evaluate_interview_answer,
    generate_interview_prep_pack,
    generate_mock_interview_question,
)
from careerlens.ui.components import (
    KpiCardSpec,
    build_skeleton_cards_html,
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
    load_occupations_by_category_cached,
    require_page_access,
    set_request_scoped_notifications,
)

_TIMER_WIDGET_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "careerlens" / "ui" / "interview_timer"
)
_EDITOR_WIDGET_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "careerlens" / "ui" / "code_editor_widget"
)
_careerlens_interview_timer = components.declare_component(
    "careerlens_interview_timer",
    path=str(_TIMER_WIDGET_DIR),
)
_careerlens_code_editor = components.declare_component(
    "careerlens_code_editor",
    path=str(_EDITOR_WIDGET_DIR),
)

_PLOTLY_CONFIG: dict[str, Any] = {"displayModeBar": False, "responsive": True}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _ensure_timer_state(session: dict[str, Any], turn_index: int) -> dict[str, Any]:
    """Maintain monotonic epoch-anchored timer state in session_state across reruns."""
    sid = int(session["id"])
    cur = st.session_state.get("cl_int_timer_state")
    now = _now_ms()
    is_paused = session.get("status") != "active"
    if not isinstance(cur, dict) or int(cur.get("session_id") or 0) != sid:
        base_sess_ms = int(session.get("elapsed_seconds") or 0) * 1000
        cur = {
            "session_id": sid,
            "turn_index": turn_index,
            "q_accumulated_ms": 0,
            "q_started_epoch_ms": 0 if is_paused else now,
            "sess_accumulated_ms": base_sess_ms,
            "sess_started_epoch_ms": 0 if is_paused else now,
            "paused": is_paused,
            "last_evt_nonce": "",
        }
        st.session_state["cl_int_timer_state"] = cur
    elif int(cur.get("turn_index") or 0) != turn_index:
        # Advance question countdown without resetting the overall session clock
        prev_s_extra = (
            max(0, now - int(cur.get("sess_started_epoch_ms") or now))
            if not cur.get("paused") and cur.get("sess_started_epoch_ms")
            else 0
        )
        cur["turn_index"] = turn_index
        cur["q_accumulated_ms"] = 0
        cur["q_started_epoch_ms"] = 0 if is_paused else now
        cur["sess_accumulated_ms"] = int(cur.get("sess_accumulated_ms") or 0) + prev_s_extra
        cur["sess_started_epoch_ms"] = 0 if is_paused else now
        cur["paused"] = is_paused
    return cur


def _freeze_or_resume_timer(
    timer_state: dict[str, Any],
    *,
    pause: bool,
) -> dict[str, int]:
    """Toggle pause/resume cleanly without losing accumulated question or session time."""
    now = _now_ms()
    currently_paused = bool(timer_state.get("paused"))
    if pause and not currently_paused:
        if timer_state.get("q_started_epoch_ms"):
            timer_state["q_accumulated_ms"] = int(timer_state.get("q_accumulated_ms") or 0) + max(
                0, now - int(timer_state["q_started_epoch_ms"])
            )
        if timer_state.get("sess_started_epoch_ms"):
            timer_state["sess_accumulated_ms"] = int(
                timer_state.get("sess_accumulated_ms") or 0
            ) + max(0, now - int(timer_state["sess_started_epoch_ms"]))
        timer_state["q_started_epoch_ms"] = 0
        timer_state["sess_started_epoch_ms"] = 0
        timer_state["paused"] = True
    elif not pause and currently_paused:
        timer_state["q_started_epoch_ms"] = now
        timer_state["sess_started_epoch_ms"] = now
        timer_state["paused"] = False

    q_ms = int(timer_state.get("q_accumulated_ms") or 0)
    s_ms = int(timer_state.get("sess_accumulated_ms") or 0)
    if not timer_state.get("paused"):
        if timer_state.get("q_started_epoch_ms"):
            q_ms += max(0, now - int(timer_state["q_started_epoch_ms"]))
        if timer_state.get("sess_started_epoch_ms"):
            s_ms += max(0, now - int(timer_state["sess_started_epoch_ms"]))
    return {"q_sec": q_ms // 1000, "sess_sec": s_ms // 1000}


def _render_score_card(eval_data: dict[str, Any] | Any) -> None:
    """Render Feature 2 AI answer evaluation breakdown cleanly."""
    if isinstance(eval_data, dict):
        score = float(eval_data.get("score") or 0.0)
        acc = float(eval_data.get("technical_accuracy") or 0.0)
        rel = float(eval_data.get("relevance_score") or 0.0)
        cla = float(eval_data.get("clarity_score") or 0.0)
        strengths = list(eval_data.get("strengths") or [])
        missing = list(eval_data.get("missing_points") or [])
        suggested = str(eval_data.get("suggested_answer") or "")
        tips = list(eval_data.get("improvement_tips") or [])
        src = str(eval_data.get("evaluation_source") or "local_rubric")
        note = str(eval_data.get("evaluation_note") or "")
    else:
        score = float(eval_data.score)
        acc = float(eval_data.technical_accuracy)
        rel = float(eval_data.relevance_score)
        cla = float(eval_data.clarity_score)
        strengths = list(eval_data.strengths)
        missing = list(eval_data.missing_points)
        suggested = str(eval_data.suggested_answer)
        tips = list(eval_data.improvement_tips)
        src = str(eval_data.evaluation_source)
        note = str(eval_data.evaluation_note)

    src_badge = "Live Gemini Evaluator" if src == "gemini" else "Deterministic Answer Rubric"
    st.markdown(
        '<div class="cl-int-eval-card">'
        '<div class="cl-card-header">'
        '<strong style="color:#17143D;">AI Answer Evaluation</strong>'
        f'<span class="cl-badge cl-badge-cyan">{esc(src_badge)}</span>'
        "</div>"
        '<div class="cl-int-score-row">'
        '<div class="cl-int-metric-box is-primary">'
        '<div class="cl-int-metric-lbl">Answer Score</div>'
        f'<div class="cl-int-metric-val">{score:.0f}/100</div>'
        "</div>"
        '<div class="cl-int-metric-box">'
        '<div class="cl-int-metric-lbl">Technical Accuracy</div>'
        f'<div class="cl-int-metric-val">{acc:.0f}%</div>'
        "</div>"
        '<div class="cl-int-metric-box">'
        '<div class="cl-int-metric-lbl">Relevance</div>'
        f'<div class="cl-int-metric-val">{rel:.0f}%</div>'
        "</div>"
        '<div class="cl-int-metric-box">'
        '<div class="cl-int-metric-lbl">Clarity</div>'
        f'<div class="cl-int-metric-val">{cla:.0f}%</div>'
        "</div>"
        "</div>"
        f'<div class="cl-disclaimer">{esc(note)}</div>'
        "</div>",
        unsafe_allow_html=True,
    )

    c_s, c_m = st.columns(2, gap="medium")
    with c_s:
        st.markdown("**Strengths Observed**")
        if strengths:
            for item in strengths:
                st.markdown(f"- {item}")
        else:
            st.caption("No strong technical highlights detected yet in this response.")
    with c_m:
        st.markdown("**Missing Points & Gaps**")
        if missing:
            for item in missing:
                st.markdown(f"- {item}")
        else:
            st.caption("No major omissions detected.")

    with st.expander("Suggested Improved Answer & Coaching Tips", expanded=True):
        st.markdown(f"**Suggested Improved Answer:** {suggested}")
        if tips:
            st.markdown("**Tips for Next Answer:**")
            for tip in tips:
                st.markdown(f"- {tip}")


def _render_mock_interview_tab(
    *,
    settings: Any,
    user: Any,
    ordered_occs: list[dict[str, Any]],
    profile: dict[str, Any],
    ext: dict[str, Any] | None,
    recs: list[dict[str, Any]],
    roadmap_items: list[dict[str, Any]],
    consent_external_ai: bool,
    recent_sessions: list[dict[str, Any]] | None = None,
) -> None:
    """Feature 1, 2 & 4: Interactive Timed AI Mock Interview + Evaluation + Report."""
    # Clear stale cross-user session pointer if different account logged in
    owner_guard = st.session_state.get("cl_mock_session_owner")
    if owner_guard is not None and int(owner_guard) != int(user.id):
        for k in (
            "cl_mock_active_sid",
            "cl_mock_current_draft",
            "cl_mock_last_eval_turn_id",
            "cl_int_timer_state",
        ):
            st.session_state.pop(k, None)

    active_sid = st.session_state.get("cl_mock_active_sid")
    session_row: dict[str, Any] | None = None
    if active_sid is not None:
        session_row = get_interview_session(
            get_db_target(settings), actor=user, session_id=int(active_sid)
        )
        if session_row is None or int(session_row["user_id"]) != int(user.id):
            st.session_state.pop("cl_mock_active_sid", None)
            session_row = None

    occ_ids = [int(o["id"]) for o in ordered_occs]
    occ_names = {int(o["id"]): f"{o['title']} [{o['category_name']}]" for o in ordered_occs}

    def _context_for_occ(oid: int | None, exp_lvl: str) -> CandidateInterviewContext:
        r_title = next(
            (o["title"] for o in ordered_occs if int(o["id"]) == int(oid or -1)),
            ordered_occs[0]["title"] if ordered_occs else "Software Engineer",
        )
        t_rec = next((r for r in recs if int(r["occupation_id"]) == int(oid or -1)), None)
        return build_candidate_interview_context(
            role_title=r_title,
            profile=profile,
            extraction=ext,
            recommendation=t_rec,
            roadmap_items=roadmap_items,
            experience_override=exp_lvl,
        )

    # Setup form when no active/completed mock interview is focused
    if session_row is None:
        if settings.has_gemini_credentials:
            ai_badge = (
                "Live Google Gemini AI Active (Saved resume skills & gaps personalized)"
                if consent_external_ai
                else (
                    "Live Google Gemini AI Active (Privacy mode: resume kept local; "
                    "target role & your submitted answers evaluated live)"
                )
            )
        else:
            ai_badge = "Gemini API Unconfigured: Local Personalized Interview Engine"
        st.markdown(
            f'<div class="cl-int-ctx-strip"><strong>Engine Status:</strong> {esc(ai_badge)}</div>',
            unsafe_allow_html=True,
        )

        c1, c2, c3 = st.columns([2, 1, 1.3], gap="small")
        with c1:
            sel_oid = st.selectbox(
                "Target IT Occupation",
                options=occ_ids,
                format_func=lambda oid: occ_names[oid],
                key="cl_mock_occ",
            )
        with c2:
            prof_exp = str(profile.get("experience_level") or "Fresher").title()
            exp_idx = (
                EXPERIENCE_TRACKS.index(prof_exp)
                if prof_exp in EXPERIENCE_TRACKS
                else EXPERIENCE_TRACKS.index("Fresher")
            )
            sel_exp = st.selectbox(
                "Experience Level",
                options=list(EXPERIENCE_TRACKS),
                index=exp_idx,
                key="cl_mock_exp",
            )
        with c3:
            cat_keys = [k for k, _ in INTERVIEW_CATEGORIES]
            cat_map = dict(INTERVIEW_CATEGORIES)
            sel_cat = st.selectbox(
                "Interview Category",
                options=cat_keys,
                format_func=lambda k: cat_map[k],
                key="cl_mock_cat",
            )

        c4, c5 = st.columns(2, gap="small")
        with c4:
            q_limit = st.selectbox(
                "Per-Question Time Limit",
                options=[60, 120, 180, 300],
                index=2,
                format_func=lambda sec: f"{sec // 60} min ({sec}s)",
                key="cl_mock_limit",
            )
        with c5:
            q_count = st.selectbox(
                "Mock Round Length",
                options=[3, 5, 7],
                index=1,
                format_func=lambda n: f"{n} Questions",
                key="cl_mock_total_q",
            )

        ctx_preview = _context_for_occ(sel_oid, sel_exp)
        skills_str = ", ".join(ctx_preview.matched_skills[:6]) or "Upload resume in Resume & Skills"
        gaps_str = ", ".join(ctx_preview.missing_skills[:4]) or "None flagged yet"
        st.markdown(
            '<div class="cl-int-ctx-strip">'
            f"<strong>Personalized For:</strong> {esc(ctx_preview.role_title)} ({esc(ctx_preview.experience_level)}) "
            f"&middot; <strong>Skills:</strong> {esc(skills_str)} "
            f"&middot; <strong>Priority Gaps:</strong> {esc(gaps_str)}"
            "</div>",
            unsafe_allow_html=True,
        )

        if st.button("Start Mock Interview", type="primary", key="cl_mock_start_btn"):
            created = create_interview_session(
                get_db_target(settings),
                actor=user,
                target_user_id=user.id,
                occupation_id=sel_oid,
                role_title=ctx_preview.role_title,
                experience_level=sel_exp,
                category=sel_cat,
                question_limit_seconds=int(q_limit),
                total_questions=int(q_count),
            )
            draft = generate_mock_interview_question(
                settings=settings,
                consent_external_ai=consent_external_ai,
                candidate_ctx=ctx_preview,
                category=sel_cat,
                turn_index=1,
                previous_questions=(),
                db_path=get_db_target(settings),
            )
            st.session_state["cl_mock_session_owner"] = int(user.id)
            st.session_state["cl_mock_active_sid"] = int(created["id"])
            st.session_state["cl_mock_current_draft"] = draft.model_dump()
            st.session_state.pop("cl_mock_last_eval_turn_id", None)
            st.session_state.pop("cl_int_timer_state", None)
            st.rerun()

        recent_sess = (
            recent_sessions
            if recent_sessions is not None
            else list_interview_sessions(
                get_db_target(settings), actor=user, target_user_id=user.id, limit=5
            )
        )
        resumable = [s for s in recent_sess if s["status"] in {"active", "paused"}]
        if resumable:
            st.caption("Resume an in-progress mock session:")
            for r_s in resumable[:3]:
                s_num = int(r_s.get("session_number") or r_s["id"])
                lbl = (
                    f"Resume Session #{s_num} — {r_s['role_title']} · "
                    f"{category_display_label(r_s['category'])} "
                    f"({r_s['answered_count']}/{r_s['total_questions']} answered)"
                )
                if st.button(lbl, key=f"cl_resume_sess_{r_s['id']}"):
                    st.session_state["cl_mock_session_owner"] = int(user.id)
                    st.session_state["cl_mock_active_sid"] = int(r_s["id"])
                    st.session_state.pop("cl_mock_current_draft", None)
                    st.session_state.pop("cl_int_timer_state", None)
                    st.rerun()
        return

    # ---------------- ACTIVE / PAUSED / COMPLETED SESSION ----------------
    sid = int(session_row["id"])
    turns = list_interview_turns(get_db_target(settings), actor=user, session_id=sid)
    user_sessions = list_interview_sessions(
        get_db_target(settings), actor=user, target_user_id=user.id, limit=200
    )
    display_sess_num = next(
        (int(s.get("session_number") or sid) for s in user_sessions if int(s["id"]) == sid),
        sid,
    )
    cand_ctx = _context_for_occ(
        session_row.get("occupation_id"),
        str(session_row.get("experience_level") or "Fresher"),
    )
    last_eval_tid = st.session_state.get("cl_mock_last_eval_turn_id")
    showing_feedback = bool(
        last_eval_tid and turns and int(turns[-1]["id"]) == int(last_eval_tid)
    )

    if session_row["status"] in {"completed", "ended"} and not showing_feedback:
        report = session_row.get("final_report") or build_session_final_report(
            session=session_row, turns=turns, candidate_ctx=cand_ctx
        )
        st.markdown(
            '<div class="cl-int-eval-card">'
            '<div class="cl-card-header">'
            f'<strong style="color:#17143D;">Final Mock Interview Report — {esc(session_row["role_title"])}</strong>'
            f'<span class="cl-badge cl-badge-emerald">{esc(str(report.get("readiness_band") or "Completed"))}</span>'
            "</div>"
            '<div class="cl-int-score-row">'
            '<div class="cl-int-metric-box is-primary">'
            '<div class="cl-int-metric-lbl">Overall Score</div>'
            f'<div class="cl-int-metric-val">{float(report.get("overall_score") or 0):.1f}/100</div>'
            "</div>"
            '<div class="cl-int-metric-box">'
            '<div class="cl-int-metric-lbl">Accuracy</div>'
            f'<div class="cl-int-metric-val">{float(report.get("avg_technical_accuracy") or 0):.0f}%</div>'
            "</div>"
            '<div class="cl-int-metric-box">'
            '<div class="cl-int-metric-lbl">Relevance</div>'
            f'<div class="cl-int-metric-val">{float(report.get("avg_relevance") or 0):.0f}%</div>'
            "</div>"
            '<div class="cl-int-metric-box">'
            '<div class="cl-int-metric-lbl">Clarity</div>'
            f'<div class="cl-int-metric-val">{float(report.get("avg_clarity") or 0):.0f}%</div>'
            "</div>"
            "</div>"
            f'<div class="cl-disclaimer">Questions Answered: {len(turns)} / {session_row["total_questions"]} '
            f"&middot; Total Time: {int(session_row.get('elapsed_seconds') or 0)}s</div>"
            "</div>",
            unsafe_allow_html=True,
        )

        r1, r2 = st.columns(2, gap="medium")
        with r1:
            st.markdown("**Strongest Areas**")
            for area in report.get("strongest_areas") or [
                "Complete additional turns for topic ranking."
            ]:
                st.markdown(f"- {area}")
        with r2:
            st.markdown("**Priority Improvement Recommendations**")
            for rec_txt in report.get("recommendations") or []:
                st.markdown(f"- {rec_txt}")

        if turns:
            with st.expander(
                f"Review All {len(turns)} Question & Answer Evaluations", expanded=False
            ):
                for t in turns:
                    st.markdown(
                        f"**Q{t['turn_index']} [{t['focus_topic']}] — Score {t['score']:.0f}/100:** "
                        f"{t['question_text']}"
                    )
                    st.caption(
                        f"Your answer ({t['input_mode']}, {t['time_spent_seconds']}s): {t['answer_text']}"
                    )
                    st.markdown(f"Suggested answer: {t['suggested_answer']}")
                    st.divider()

        if st.button("Start New Mock Interview", type="primary", key="cl_mock_new_round"):
            for k in (
                "cl_mock_active_sid",
                "cl_mock_current_draft",
                "cl_mock_last_eval_turn_id",
                "cl_int_timer_state",
            ):
                st.session_state.pop(k, None)
            st.rerun()
        return

    # Active or Paused mock turn
    total_q = int(session_row["total_questions"])
    next_turn_idx = len(turns) + 1

    progress_val = min(100, round((len(turns) / max(1, total_q)) * 100))
    step_label = (
        f"Question {len(turns)} of {total_q} · Review Feedback"
        if showing_feedback
        else f"Question {min(next_turn_idx, total_q)} of {total_q} ({progress_val}% done)"
    )
    st.markdown(
        '<div class="cl-card" style="padding:0.75rem 1rem;">'
        '<div class="cl-card-header" style="margin-bottom:0.3rem;">'
        f'<strong style="color:#17143D;">Mock Session #{display_sess_num} &middot; '
        f"{esc(session_row['role_title'])} ({esc(category_display_label(session_row['category']))})</strong>"
        f'<span class="cl-badge cl-badge-cyan">{esc(step_label)}</span></div>'
        '<div class="cl-progress-track">'
        f'<div class="cl-progress-fill" style="width:{progress_val}%;"></div></div>'
        "</div>",
        unsafe_allow_html=True,
    )

    timer_state = _ensure_timer_state(
        session_row, len(turns) if showing_feedback else next_turn_idx
    )
    ans_key = f"cl_mock_ans_{sid}_{next_turn_idx}"
    mode_key = f"cl_mock_ans_mode_{sid}_{next_turn_idx}"

    # Render live countdown + overall timer + Pause/Resume + Voice dictation bar
    widget_q_acc_ms = (
        int(turns[-1]["time_spent_seconds"]) * 1000
        if showing_feedback and turns
        else int(timer_state["q_accumulated_ms"])
    )
    timer_evt = _careerlens_interview_timer(
        session_id=sid,
        turn_index=timer_state["turn_index"],
        question_limit_seconds=int(session_row["question_limit_seconds"]),
        q_accumulated_ms=widget_q_acc_ms,
        q_started_epoch_ms=0 if showing_feedback else int(timer_state["q_started_epoch_ms"]),
        sess_accumulated_ms=int(timer_state["sess_accumulated_ms"]),
        sess_started_epoch_ms=0
        if showing_feedback
        else int(timer_state["sess_started_epoch_ms"]),
        paused=True if showing_feedback else bool(timer_state["paused"]),
        status="review" if showing_feedback else str(session_row["status"]),
        key=f"cl_timer_widget_{sid}",
        default=None,
    )

    if isinstance(timer_evt, dict):
        evt_nonce = str(timer_evt.get("nonce") or "")
        if evt_nonce and evt_nonce != str(timer_state.get("last_evt_nonce") or ""):
            timer_state["last_evt_nonce"] = evt_nonce
            act = str(timer_evt.get("action") or "")
            if act in {"pause", "resume"}:
                want_pause = act == "pause"
                snap = _freeze_or_resume_timer(timer_state, pause=want_pause)
                update_interview_session_state(
                    get_db_target(settings),
                    actor=user,
                    session_id=sid,
                    status="paused" if want_pause else "active",
                    elapsed_seconds=snap["sess_sec"],
                )
                st.rerun()
            elif act == "voice_transcript":
                said = str(timer_evt.get("transcript") or "").strip()
                if said:
                    prev_txt = str(st.session_state.get(ans_key) or "").strip()
                    st.session_state[ans_key] = f"{prev_txt} {said}".strip() if prev_txt else said
                    st.session_state[mode_key] = "voice"
                    st.rerun()

    # Session Pause / End controls
    ctrl1, ctrl2, _ = st.columns([1.1, 1.3, 2], gap="small")
    with ctrl1:
        is_paused = session_row["status"] == "paused"
        if st.button(
            "Resume Session" if is_paused else "Pause Session",
            key=f"cl_sess_toggle_{sid}",
            use_container_width=True,
        ):
            snap = _freeze_or_resume_timer(timer_state, pause=(not is_paused))
            update_interview_session_state(
                get_db_target(settings),
                actor=user,
                session_id=sid,
                status="active" if is_paused else "paused",
                elapsed_seconds=snap["sess_sec"],
            )
            st.rerun()
    with ctrl2:
        if st.button(
            "End & View Report",
            key=f"cl_sess_end_{sid}",
            use_container_width=True,
        ):
            snap = _freeze_or_resume_timer(timer_state, pause=True)
            final_rep = build_session_final_report(
                session=session_row, turns=turns, candidate_ctx=cand_ctx
            )
            update_interview_session_state(
                get_db_target(settings),
                actor=user,
                session_id=sid,
                status="ended",
                elapsed_seconds=snap["sess_sec"],
                final_report=final_rep,
            )
            st.session_state.pop("cl_mock_last_eval_turn_id", None)
            st.rerun()

    if showing_feedback:
        latest_turn = turns[-1]
        _render_score_card(latest_turn)
        if len(turns) >= total_q:
            if st.button(
                "View Final Interview Report", type="primary", key=f"cl_finish_{sid}"
            ):
                snap = _freeze_or_resume_timer(timer_state, pause=True)
                final_rep = build_session_final_report(
                    session=session_row, turns=turns, candidate_ctx=cand_ctx
                )
                update_interview_session_state(
                    get_db_target(settings),
                    actor=user,
                    session_id=sid,
                    status="completed",
                    elapsed_seconds=snap["sess_sec"],
                    final_report=final_rep,
                )
                st.session_state.pop("cl_mock_last_eval_turn_id", None)
                st.rerun()
        else:
            if st.button("Next Question →", type="primary", key=f"cl_next_q_{sid}_{len(turns)}"):
                now = _now_ms()
                timer_state["turn_index"] = next_turn_idx
                timer_state["q_accumulated_ms"] = 0
                timer_state["q_started_epoch_ms"] = now
                timer_state["sess_started_epoch_ms"] = now
                timer_state["paused"] = False
                update_interview_session_state(
                    get_db_target(settings),
                    actor=user,
                    session_id=sid,
                    status="active",
                )
                prev_qs = [t["question_text"] for t in turns]
                weak_pts = list(latest_turn.get("missing_points") or [])
                next_draft = generate_mock_interview_question(
                    settings=settings,
                    consent_external_ai=consent_external_ai,
                    candidate_ctx=cand_ctx,
                    category=str(session_row["category"]),
                    turn_index=next_turn_idx,
                    previous_questions=prev_qs,
                    last_weak_points=weak_pts,
                    db_path=get_db_target(settings),
                )
                st.session_state["cl_mock_current_draft"] = next_draft.model_dump()
                st.session_state.pop("cl_mock_last_eval_turn_id", None)
                st.rerun()
        return

    # Ensure active draft question exists for this turn
    draft_dict = st.session_state.get("cl_mock_current_draft")
    if not isinstance(draft_dict, dict) or not draft_dict.get("question_text"):
        prev_qs = [t["question_text"] for t in turns]
        last_weak = list(turns[-1].get("missing_points") or []) if turns else []
        gen = generate_mock_interview_question(
            settings=settings,
            consent_external_ai=consent_external_ai,
            candidate_ctx=cand_ctx,
            category=str(session_row["category"]),
            turn_index=next_turn_idx,
            previous_questions=prev_qs,
            last_weak_points=last_weak,
            db_path=get_db_target(settings),
        )
        draft_dict = gen.model_dump()
        st.session_state["cl_mock_current_draft"] = draft_dict

    st.markdown(
        '<div class="cl-int-q-card">'
        '<div class="cl-card-header">'
        f'<span class="cl-badge cl-badge-cyan">Question {next_turn_idx} of {total_q}</span>'
        f'<div><span class="cl-badge cl-badge-ref">{esc(str(draft_dict.get("focus_topic") or ""))}</span> '
        f'<span class="cl-badge cl-badge-emerald">{esc(str(draft_dict.get("difficulty") or "medium").upper())}</span></div>'
        "</div>"
        f'<div class="cl-int-q-text">{esc(str(draft_dict["question_text"]))}</div>'
        f'<div class="cl-disclaimer">Source: {esc(str(draft_dict.get("source_label") or ""))}</div>'
        "</div>",
        unsafe_allow_html=True,
    )
    if draft_dict.get("ai_note"):
        st.caption(str(draft_dict["ai_note"]))

    answer_text = st.text_area(
        "Your Interview Answer (type directly or dictate using Voice Answer above)",
        height=160,
        placeholder=(
            "Explain your approach clearly: state the core idea, concrete example or architecture, "
            "edge cases / trade-offs, and verified outcome..."
        ),
        key=ans_key,
    )

    if st.button(
        "Submit Answer & Evaluate", type="primary", key=f"cl_submit_ans_{sid}_{next_turn_idx}"
    ):
        clean_ans = str(answer_text or "").strip()
        if not clean_ans:
            st.warning("Please type or dictate your answer before submitting for evaluation.")
        else:
            snap = _freeze_or_resume_timer(timer_state, pause=True)
            timed_out = snap["q_sec"] > int(session_row["question_limit_seconds"])
            ev = evaluate_interview_answer(
                settings=settings,
                consent_external_ai=consent_external_ai,
                role_title=str(session_row["role_title"]),
                experience_level=str(session_row["experience_level"]),
                category=str(session_row["category"]),
                question_text=str(draft_dict["question_text"]),
                answer_text=clean_ans,
                expected_concepts=tuple(draft_dict.get("expected_concepts") or ()),
                db_path=get_db_target(settings),
            )
            saved_turn = record_interview_turn(
                get_db_target(settings),
                actor=user,
                session_id=sid,
                turn_index=next_turn_idx,
                category=str(session_row["category"]),
                focus_topic=str(draft_dict.get("focus_topic") or "Core"),
                difficulty=str(draft_dict.get("difficulty") or "medium"),
                question_text=str(draft_dict["question_text"]),
                answer_text=clean_ans,
                input_mode=str(st.session_state.get(mode_key) or "text"),
                time_spent_seconds=snap["q_sec"],
                timed_out=timed_out,
                score=ev.score,
                technical_accuracy=ev.technical_accuracy,
                relevance_score=ev.relevance_score,
                clarity_score=ev.clarity_score,
                strengths=list(ev.strengths),
                missing_points=list(ev.missing_points),
                suggested_answer=ev.suggested_answer,
                improvement_tips=list(ev.improvement_tips),
                evaluation_source=ev.evaluation_source,
                evaluation_note=ev.evaluation_note,
            )
            if next_turn_idx >= total_q:
                all_turns = list_interview_turns(get_db_target(settings), actor=user, session_id=sid)
                final_rep = build_session_final_report(
                    session=session_row, turns=all_turns, candidate_ctx=cand_ctx
                )
                update_interview_session_state(
                    get_db_target(settings),
                    actor=user,
                    session_id=sid,
                    status="completed",
                    elapsed_seconds=snap["sess_sec"],
                    final_report=final_rep,
                )
            else:
                update_interview_session_state(
                    get_db_target(settings),
                    actor=user,
                    session_id=sid,
                    status="active",
                    elapsed_seconds=snap["sess_sec"],
                )
            st.session_state["cl_mock_last_eval_turn_id"] = int(saved_turn["id"])
            st.session_state.pop("cl_mock_current_draft", None)
            st.rerun()


def _render_coding_practice_tab(*, settings: Any, user: Any) -> None:
    """Feature 3: Interactive Coding Practice with Python, Java, SQL & DSA + secure sandbox."""
    sandbox_note = (
        "SQL runs inside an isolated read-only in-memory SQLite sandbox. Python, Java, and DSA run "
        "remotely on the configured isolated code sandbox service (`CODE_SANDBOX_URL`) — untrusted "
        "code is never executed directly on the application server."
        if settings.has_code_sandbox
        else (
            "SQL runs inside an isolated read-only in-memory SQLite sandbox. Untrusted Python/Java/DSA "
            "code is never executed directly on the application server — when no remote sandbox is "
            "configured, safe AST/syntax checks run and runtime results are marked unavailable."
        )
    )
    st.markdown(
        f'<div class="cl-int-ctx-strip"><strong>Secure Execution Policy:</strong> {sandbox_note}</div>',
        unsafe_allow_html=True,
    )

    f1, f2, f3 = st.columns([1.2, 1, 2], gap="small")
    lang_opts = [k for k, _ in CODING_LANGUAGES]
    lang_labels = dict(CODING_LANGUAGES)
    with f1:
        sel_lang = st.selectbox(
            "Language / Track",
            options=lang_opts,
            format_func=lambda k: lang_labels[k],
            key="cl_code_lang",
        )
    with f2:
        sel_diff = st.selectbox(
            "Difficulty",
            options=["all", *CODING_DIFFICULTIES],
            format_func=lambda d: "All Difficulties" if d == "all" else d.title(),
            key="cl_code_diff",
        )

    problems = list_coding_problems(language=sel_lang, difficulty=sel_diff)
    if not problems:
        st.info("No coding problems match this filter combination.")
        return

    with f3:
        prob_ids = [p.problem_id for p in problems]
        prob_titles = {p.problem_id: f"[{p.difficulty.upper()}] {p.title}" for p in problems}
        sel_pid = st.selectbox(
            "Select Coding Challenge",
            options=prob_ids,
            format_func=lambda pid: prob_titles[pid],
            key="cl_code_problem_sel",
        )

    problem: CodingProblem = get_coding_problem(sel_pid) or problems[0]

    tags_html = " ".join(
        f'<span class="cl-badge cl-badge-ref">{esc(t)}</span>' for t in problem.topic_tags
    )
    cons_html = "".join(f"<li>{esc(c)}</li>" for c in problem.constraints)
    st.markdown(
        '<div class="cl-int-q-card">'
        '<div class="cl-card-header">'
        f'<strong style="color:#17143D;">{esc(problem.title)}</strong>'
        f'<div><span class="cl-badge cl-badge-cyan">{esc(problem.language.upper())}</span> '
        f'<span class="cl-badge cl-badge-emerald">{esc(problem.difficulty.upper())}</span></div>'
        "</div>"
        f'<p style="margin:0.4rem 0;color:#334155;">{esc(problem.description)}</p>'
        f'<div style="margin:0.35rem 0;">{tags_html}</div>'
        f'<ul style="margin:0.3rem 0 0.4rem;padding-left:1.2rem;color:#475569;font-size:0.86rem;">{cons_html}</ul>'
        f'<pre style="background:#f5f2ff;border:1px solid #e4dcfe;border-radius:10px;padding:0.55rem 0.75rem;margin:0;font-size:0.82rem;white-space:pre-wrap;">{esc(problem.example_text)}</pre>'
        "</div>",
        unsafe_allow_html=True,
    )

    code_state_key = f"cl_code_buf_{problem.problem_id}"
    if code_state_key not in st.session_state:
        st.session_state[code_state_key] = problem.starter_code

    ed_evt = _careerlens_code_editor(
        problem_id=problem.problem_id,
        language=problem.language,
        difficulty=problem.difficulty,
        code=str(st.session_state[code_state_key]),
        starter_code=problem.starter_code,
        key=f"cl_code_editor_{problem.problem_id}",
        default=None,
    )
    if isinstance(ed_evt, dict) and ed_evt.get("problem_id") == problem.problem_id:
        nonce_key = f"cl_ed_nonce_{problem.problem_id}"
        ed_nonce = str(ed_evt.get("nonce") or "")
        if ed_nonce and ed_nonce != st.session_state.get(nonce_key):
            st.session_state[nonce_key] = ed_nonce
            st.session_state[code_state_key] = str(ed_evt.get("code") or "")

    with st.expander("Plain Text Code Input (Accessibility & Fallback)", expanded=False):
        raw_mirror = st.text_area(
            "Source Code",
            value=str(st.session_state[code_state_key]),
            height=190,
            key=f"cl_code_raw_{problem.problem_id}",
        )
        if raw_mirror != st.session_state[code_state_key]:
            st.session_state[code_state_key] = raw_mirror

    b1, b2, _ = st.columns([1.2, 1.3, 2], gap="small")
    trigger_action: str | None = None
    with b1:
        if st.button("Run Code", key=f"cl_run_code_{problem.problem_id}", use_container_width=True):
            trigger_action = "run"
    with b2:
        if st.button(
            "Submit Code",
            type="primary",
            key=f"cl_sub_code_{problem.problem_id}",
            use_container_width=True,
        ):
            trigger_action = "submit"

    report_key = f"cl_code_report_{problem.problem_id}"
    if trigger_action:
        current_code = str(st.session_state.get(code_state_key) or "")
        rep = evaluate_coding_submission(
            settings=settings,
            problem=problem,
            submitted_code=current_code,
            action_type=trigger_action,
        )
        log_coding_submission(
            get_db_target(settings),
            actor=user,
            target_user_id=user.id,
            problem_id=problem.problem_id,
            language=problem.language,
            difficulty=problem.difficulty,
            title=problem.title,
            action_type=trigger_action,
            submitted_code=current_code,
            execution_status=rep.execution_status,
            passed_tests=rep.passed_tests,
            total_tests=rep.total_tests,
            error_message=rep.error_message,
            results=[c.model_dump() for c in rep.case_results],
        )
        st.session_state[report_key] = rep.model_dump()
        st.rerun()

    saved_rep = st.session_state.get(report_key)
    if isinstance(saved_rep, dict):
        st_val = str(saved_rep.get("execution_status") or "unavailable")
        if st_val == "passed":
            st.success(str(saved_rep.get("summary_message") or "All tests passed."))
        elif st_val == "unavailable":
            st.warning(str(saved_rep.get("summary_message") or "Execution sandbox unavailable."))
            if saved_rep.get("error_message"):
                st.info(str(saved_rep["error_message"]))
        else:
            st.error(str(saved_rep.get("error_message") or saved_rep.get("summary_message")))

        for case in saved_rep.get("case_results") or []:
            c_st = str(case.get("status") or "unavailable")
            cls = (
                "is-pass"
                if c_st == "passed"
                else ("is-unavail" if c_st == "unavailable" else "is-fail")
            )
            st.markdown(
                f'<div class="cl-int-case-row {cls}">'
                f"<strong>{esc(str(case.get('label') or ''))} — {esc(c_st.upper())}</strong><br/>"
                f'<span style="color:#475569;">Expected: <code>{esc(str(case.get("expected") or ""))}</code> '
                f"&middot; Actual: <code>{esc(str(case.get('actual') or ''))}</code></span><br/>"
                f'<span style="color:#64748b;">{esc(str(case.get("message") or ""))}</span>'
                "</div>",
                unsafe_allow_html=True,
            )

    recent_code = list_coding_submissions(
        get_db_target(settings), actor=user, target_user_id=user.id, limit=8
    )
    if recent_code:
        with st.expander("Recent Coding Practice Runs & Submissions", expanded=False):
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Date": str(c["created_at"])[:16].replace("T", " "),
                            "Challenge": c["title"],
                            "Track": c["language"].upper(),
                            "Difficulty": c["difficulty"].title(),
                            "Action": c["action_type"].title(),
                            "Status": c["execution_status"].upper(),
                            "Passed": f"{c['passed_tests']}/{c['total_tests']}",
                        }
                        for c in recent_code
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )


def _render_question_bank_tab(
    *,
    settings: Any,
    user: Any,
    ordered_occs: list[dict[str, Any]],
    profile: dict[str, Any],
    ext: dict[str, Any] | None,
    recs: list[dict[str, Any]],
    logs: list[dict[str, Any]],
) -> None:
    """Feature 5: 6-Category Role-Grounded Question Bank & backward-compatible Practice Logger."""
    occ_ids = [int(o["id"]) for o in ordered_occs]
    occ_names = {int(o["id"]): f"{o['title']} [{o['category_name']}]" for o in ordered_occs}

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
    role_title = next(o["title"] for o in ordered_occs if int(o["id"]) == chosen_oid)
    projects = [str(s) for s in (ext.get("experience_snippets") or [])[:3]] if ext else []

    pack = generate_interview_prep_pack(
        role_title=role_title,
        matched_skills=matched_skills,
        missing_skills=missing_skills,
        experience_level=str(profile.get("experience_level") or "fresher"),
        opportunity_mode=opp_mode,
        projects=projects,
    )

    practiced_pct = min(100, round((len(logs) / max(1, len(pack))) * 100))
    st.markdown(
        '<div class="cl-card" style="padding:0.85rem 1.1rem;">'
        '<div class="cl-card-header" style="margin-bottom:0.35rem;">'
        '<strong style="color:#17143D;">Question Bank Coverage</strong>'
        f'<span class="cl-badge cl-badge-cyan">{len(logs)} logged / {len(pack)} curated prompts '
        f"({practiced_pct}%)</span></div>"
        '<div class="cl-progress-track">'
        f'<div class="cl-progress-fill" style="width:{practiced_pct}%;"></div></div>'
        "</div>",
        unsafe_allow_html=True,
    )

    cat_options = ["All", *[lbl for _, lbl in INTERVIEW_CATEGORIES]]
    cat_key_by_label = {lbl: k for k, lbl in INTERVIEW_CATEGORIES}
    cat_filter = st.radio(
        "Filter Question Category",
        options=cat_options,
        horizontal=True,
        key="cl_int_cat_filter",
        label_visibility="collapsed",
    )
    selected_slug = cat_key_by_label.get(cat_filter)
    visible_pack = [
        (i, q)
        for i, q in enumerate(pack, start=1)
        if selected_slug is None or q.question_type.lower() == selected_slug
    ]

    for idx, q in visible_pack:
        badge_cls = (
            "cl-badge-cyan"
            if q.question_type in {"technical", "company"}
            else ("cl-badge-emerald" if q.question_type == "coding" else "cl-badge-ref")
        )
        cat_lbl = category_display_label(q.question_type)
        st.markdown(
            '<div class="cl-card">'
            '<div class="cl-card-header">'
            f"<strong>Q{idx}. {esc(q.question)}</strong>"
            f'<div><span class="cl-badge {badge_cls}">{esc(cat_lbl)}</span> '
            f'<span class="cl-badge cl-badge-ref">{esc(q.focus_skill)}</span></div>'
            "</div>"
            f'<div class="cl-disclaimer">Source: {esc(q.source_label)}</div>'
            "</div>",
            unsafe_allow_html=True,
        )
        with st.expander(f"Explanation & Answer Guide — Q{idx}", expanded=False):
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
                        get_db_target(settings),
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
        st.subheader("Recent Question Bank Practice Log")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Date": str(item["practiced_at"])[:16].replace("T", " "),
                        "Role": item["role_title"],
                        "Category": category_display_label(str(item["question_type"])),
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


def _render_performance_report_tab(
    *, perf: dict[str, Any], ctx_skills_gaps: tuple[str, ...]
) -> None:
    """Feature 6: Real Database-Driven Performance Dashboard & Progress Analytics."""
    score_tl = perf.get("score_timeline") or []
    conf_tl = perf.get("confidence_timeline") or []
    cat_perf = perf.get("category_performance") or []

    c_left, c_right = st.columns(2, gap="medium")
    with c_left:
        st.markdown("**Mock Score Progression Over Time**")
        if score_tl:
            fig_prog = go.Figure(
                go.Scatter(
                    x=[f"Turn {r['turn']} ({r['date'][5:10]})" for r in score_tl],
                    y=[r["score"] for r in score_tl],
                    mode="lines+markers",
                    line={"color": "#7C3AED", "width": 3},
                    marker={"size": 8, "color": "#5B3CF5"},
                    fill="tozeroy",
                    fillcolor="rgba(124, 58, 237, 0.12)",
                    hovertemplate="%{x}<br>Score: %{y:.1f}/100<extra></extra>",
                )
            )
            fig_prog.update_layout(
                height=265,
                margin={"l": 20, "r": 14, "t": 14, "b": 28},
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="#FFFFFF",
                yaxis={"range": [0, 102], "gridcolor": "#EAE5F8", "title": "Score"},
                xaxis={"showgrid": False},
            )
            st.plotly_chart(fig_prog, use_container_width=True, config=_PLOTLY_CONFIG)
        else:
            st.info(
                "No evaluated mock interview answers recorded yet. Complete turns in AI Mock Interview "
                "to plot real score progression."
            )

    with c_right:
        st.markdown("**Category-Wise Average Score**")
        scored_cats = [c for c in cat_perf if c.get("avg_score") is not None]
        if scored_cats:
            fig_cat = go.Figure(
                go.Bar(
                    x=[c["avg_score"] for c in scored_cats],
                    y=[c["label"] for c in scored_cats],
                    orientation="h",
                    marker={"color": "#7C3AED"},
                    text=[f"{c['avg_score']:.0f}%" for c in scored_cats],
                    textposition="outside",
                    hovertemplate="%{y}: %{x:.1f}/100<extra></extra>",
                )
            )
            fig_cat.update_layout(
                height=265,
                margin={"l": 20, "r": 26, "t": 14, "b": 28},
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="#FFFFFF",
                xaxis={"range": [0, 112], "gridcolor": "#EAE5F8", "title": "Avg Score"},
                yaxis={"showgrid": False, "autorange": "reversed"},
            )
            st.plotly_chart(fig_cat, use_container_width=True, config=_PLOTLY_CONFIG)
        else:
            st.info("Category scores appear automatically once mock answers are evaluated.")

    st.markdown("**Confidence Tracking Over Practice History**")
    if conf_tl:
        fig_conf = go.Figure(
            go.Scatter(
                x=[f"#{r['entry']} ({r['type'].title()})" for r in conf_tl],
                y=[r["confidence"] for r in conf_tl],
                mode="lines+markers",
                line={"color": "#AC8AEB", "width": 2.5},
                marker={"size": 7, "color": "#7C3AED"},
                hovertemplate="%{x}<br>Confidence: %{y}/5<extra></extra>",
            )
        )
        fig_conf.update_layout(
            height=220,
            margin={"l": 20, "r": 14, "t": 12, "b": 28},
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="#FFFFFF",
            yaxis={
                "range": [0.5, 5.4],
                "dtick": 1,
                "gridcolor": "#EAE5F8",
                "title": "Confidence (1-5)",
            },
            xaxis={"showgrid": False},
        )
        st.plotly_chart(fig_conf, use_container_width=True, config=_PLOTLY_CONFIG)
    else:
        st.caption("Log confidence ratings in Question Bank to chart self-confidence over time.")

    t_strong, t_weak = st.columns(2, gap="medium")
    with t_strong:
        st.markdown("**Strongest Topics (Real Scores)**")
        strongest = perf.get("strongest_topics") or []
        if strongest:
            for item in strongest:
                st.markdown(
                    f"- **{item['topic']}** — {item['avg_score']:.1f}/100 ({item['attempts']} turn(s))"
                )
        else:
            st.caption("Complete evaluated mock answers to identify your strongest areas.")
    with t_weak:
        st.markdown("**Weakest Topics to Focus Next**")
        weakest = perf.get("weakest_topics") or []
        if weakest:
            for item in weakest:
                st.markdown(
                    f"- **{item['topic']}** — {item['avg_score']:.1f}/100 ({item['attempts']} turn(s))"
                )
        elif ctx_skills_gaps:
            st.markdown("Priority role gaps to practice first:")
            for g in ctx_skills_gaps[:4]:
                st.markdown(f"- {g}")
        else:
            st.caption("No weak topics flagged yet.")

    st.markdown("**Previous Mock Interview Attempts**")
    recent_sessions = perf.get("recent_sessions") or []
    if recent_sessions:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Session": f"#{s.get('session_number') or s['id']}",
                        "Date": str(s["started_at"])[:16].replace("T", " "),
                        "Target Role": s["role_title"],
                        "Category": category_display_label(str(s["category"])),
                        "Level": str(s["experience_level"]).title(),
                        "Answered": f"{s['answered_count']}/{s['total_questions']}",
                        "Avg Score": f"{float(s['avg_score']):.1f}/100"
                        if s["answered_count"]
                        else "—",
                        "Status": str(s["status"]).title(),
                    }
                    for s in recent_sessions
                ]
            ),
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("No previous mock interview attempts yet.")


def render_interview_page() -> None:
    """Render comprehensive CareerLens IT Interview Preparation Studio."""
    settings = get_runtime_settings()
    user = require_page_access(
        get_db_target(settings),
        allowed_roles=("user", "admin"),
        resource="ui:interview",
    )
    if user is None:
        return

    render_hero(
        title="Personalized IT Interview Preparation",
        subtitle=(
            "Practice timed AI mock interviews with live feedback, solve coding & SQL challenges, "
            "explore 6 targeted interview categories, and track genuine performance growth."
        ),
        badge_text="Module 7 · AI Mock Interview & Practice Studio",
    )
    flash_msg = st.session_state.pop("careerlens_interview_flash", None)
    if flash_msg:
        st.success(str(flash_msg))

    int_slot = st.empty()
    int_slot.markdown(build_skeleton_cards_html(4), unsafe_allow_html=True)
    workspace = load_user_workspace_bundle(
        get_db_target(settings),
        actor=user,
        target_user_id=user.id,
        include_profile=True,
        include_privacy_prefs=True,
        include_resumes=True,
        include_resume_bundle=True,
        only_successful_resume=True,
        include_resume_text=False,
        include_resume_extraction=True,
        include_resume_recommendations=True,
        include_roadmap_items=True,
        include_interview_logs=True,
        include_interview_summary=True,
        include_notifications=(user.role != "admin"),
    )
    if user.role != "admin":
        set_request_scoped_notifications(get_db_target(settings), user, workspace["notifications"])
    int_slot.empty()
    profile = workspace["profile"]
    prefs = workspace["privacy_prefs"]
    consent_external_ai = bool(prefs.get("consent_external_ai", False))
    resumes = [r for r in workspace["resumes"] if r["extraction_status"] == "success"]
    resume_bundle = workspace["resume_bundle"]
    ext = resume_bundle["extraction"]
    recs = resume_bundle["recommendations"]
    roadmap_items = workspace["roadmap_items"]
    logs = workspace["interview_logs"]
    perf = workspace["interview_summary"]
    db_str = db_target_cache_key(settings)
    version_key = active_dataset_version_tag(load_active_dataset_cached(db_str))
    all_occs = load_occupations_by_category_cached(db_str, None, version_key)

    render_kpi_grid(
        [
            KpiCardSpec(
                label="Interviews Completed",
                value=str(perf["completed_sessions"]),
                note=f"{perf['total_sessions']} total · {perf['ended_early_sessions']} ended early",
                tone="cyan",
            ),
            KpiCardSpec(
                label="Questions Practiced",
                value=str(perf["total_questions_practiced"]),
                note=f"{perf['total_mock_answers']} mock · {perf['total_bank_practiced']} bank",
                tone="default",
            ),
            KpiCardSpec(
                label="Average Answer Score",
                value=f"{perf['avg_mock_score']:.1f} / 100" if perf["total_mock_answers"] else "--",
                note="Real evaluated mock score",
                tone="emerald" if perf["avg_mock_score"] >= 60 else "default",
            ),
            KpiCardSpec(
                label="Avg Self-Confidence",
                value=f"{perf['avg_confidence']:.1f} / 5" if logs else "0 / 5",
                note=f"SQL & Coding runs: {perf['coding_attempts']}",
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

    active_int_tab = render_lazy_tabs(
        [
            "AI Mock Interview",
            "Coding Practice",
            "Question Bank (6 Categories)",
            "Performance Report",
        ],
        key="cl_interview_active_tab",
        label="Interview sections",
    )

    if active_int_tab == "AI Mock Interview":
        _render_mock_interview_tab(
            settings=settings,
            user=user,
            ordered_occs=ordered,
            profile=profile,
            ext=ext,
            recs=recs,
            roadmap_items=roadmap_items,
            consent_external_ai=consent_external_ai,
            recent_sessions=perf["recent_sessions"][:5],
        )

    elif active_int_tab == "Coding Practice":
        _render_coding_practice_tab(settings=settings, user=user)

    elif active_int_tab == "Question Bank (6 Categories)":
        _render_question_bank_tab(
            settings=settings,
            user=user,
            ordered_occs=ordered,
            profile=profile,
            ext=ext,
            recs=recs,
            logs=logs,
        )

    elif active_int_tab == "Performance Report":
        gap_list = tuple(recs[0].get("missing_essential_skills") or ()) if recs else ()
        _render_performance_report_tab(perf=perf, ctx_skills_gaps=gap_list)


if __name__ == "__main__":
    render_interview_page()
