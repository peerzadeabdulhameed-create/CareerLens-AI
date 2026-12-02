"""Module 4: Reference-Aligned AI Career Coach with Google Gen AI SDK & Multi-Chat History."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from careerlens.db.repositories import (
    append_ai_coach_message,
    clear_ai_coach_messages,
    delete_ai_coach_messages_after,
    get_privacy_preferences,
    get_resume_extraction,
    get_user_career_profile,
    list_ai_coach_conversations,
    list_ai_coach_messages,
    list_interview_practice_logs,
    list_learning_roadmap_items,
    list_readiness_history,
    list_user_recommendations,
    list_user_resumes,
    rename_ai_coach_conversation,
    update_privacy_preferences,
)
from careerlens.nlp.ai_coach import (
    SUGGESTED_COACH_CARDS,
    get_cached_gemini_status,
    stream_coach_reply,
)
from careerlens.ui.components import esc, load_asset_data_uri
from careerlens.ui.runtime import get_runtime_settings, require_page_access

_COACH_STAGE_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "careerlens" / "ui" / "coach_stage"
)
_careerlens_coach_stage = components.declare_component(
    "careerlens_coach_stage",
    path=str(_COACH_STAGE_DIR),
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


def _build_workspace_context(db_path: Any, user: Any) -> dict[str, Any]:
    """Assemble strictly non-PII career intelligence context from SQLite repositories."""
    profile = get_user_career_profile(db_path, actor=user, target_user_id=user.id)
    resumes = [
        r
        for r in list_user_resumes(db_path, actor=user, target_user_id=user.id)
        if r["extraction_status"] == "success"
    ]
    latest_rid = int(resumes[0]["id"]) if resumes else None
    ext = get_resume_extraction(db_path, actor=user, resume_id=latest_rid) if latest_rid else None
    recs = (
        list_user_recommendations(db_path, actor=user, resume_id=latest_rid) if latest_rid else []
    )
    roadmap = list_learning_roadmap_items(db_path, actor=user, target_user_id=user.id)
    readiness = list_readiness_history(db_path, actor=user, target_user_id=user.id, limit=1)
    interview_logs = list_interview_practice_logs(
        db_path, actor=user, target_user_id=user.id, limit=10
    )

    extracted_names: list[str] = (
        [
            str(s.get("display_name") or s.get("canonical_label"))
            for s in (ext.get("extracted_skills") or [])
        ]
        if ext
        else []
    )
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
    }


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


def _auto_scroll_bottom_script() -> None:
    components.html(
        """
        <script>
        (function() {
          try {
            const p = window.parent;
            if (p && p.document) {
              const main = (
                p.document.querySelector('[data-testid="stMain"]') ||
                p.document.documentElement
              );
              setTimeout(function() {
                main.scrollTo({ top: main.scrollHeight, behavior: 'smooth' });
              }, 80);
            }
          } catch (e) {}
        })();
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
        settings.db_path,
        allowed_roles=("user", "admin"),
        resource="ui:coach",
    )
    if user is None:
        return

    prefs = get_privacy_preferences(settings.db_path, actor=user, target_user_id=user.id)
    consent_ai = bool(prefs.get("consent_external_ai", False))
    gemini_state = get_cached_gemini_status(settings.db_path, settings)
    gemini_verified = bool(gemini_state["connected"])
    coach_live_ready = bool(gemini_verified and consent_ai)

    if coach_live_ready:
        status_label = "Gemini Connected"
    elif settings.has_gemini_credentials and not consent_ai:
        status_label = "Consent Paused"
    elif settings.has_gemini_credentials and not gemini_verified:
        status_label = f"Gemini ({settings.gemini_model})"
    else:
        status_label = "Offline Summary Mode"

    ctx = _build_workspace_context(settings.db_path, user)
    char_uri = load_asset_data_uri(
        str(settings.project_root / "assets" / "coach_robot_mascot.webp")
    )
    user_initials = _initials_for_name(user.full_name or user.username)

    c_main, c_ctx = st.columns([2.35, 0.95], gap="large")

    # ------------------------------------------------------------------
    # Right Column: Compact Status, Consent Popover & Collapsible Context
    # ------------------------------------------------------------------
    with c_ctx:
        dot_cls = "cl-status-dot-ok" if gemini_verified else "cl-status-dot-off"
        if gemini_verified and consent_ai:
            pill_txt = "Gemini Connected"
        elif gemini_verified:
            pill_txt = "Gemini Ready (Consent Off)"
        elif settings.has_gemini_credentials:
            err_hint = gemini_state.get("last_error")
            pill_txt = (
                f"Gemini: {err_hint}" if err_hint else f"Gemini ({settings.gemini_model})"
            )
        else:
            pill_txt = "Offline Summary Mode"

        st.markdown(
            '<div class="cl-status-card">'
            f'<span style="display:inline-flex;align-items:center;gap:0.45rem;">'
            f'<span class="{dot_cls}"></span>'
            f"<span>{esc(pill_txt)}</span>"
            "</span>"
            f'<span class="cl-badge cl-badge-cyan">'
            f"{esc('AI' if coach_live_ready else 'Safe')}</span>"
            "</div>",
            unsafe_allow_html=True,
        )

        with st.popover("Privacy & AI Consent", use_container_width=True):
            st.markdown(
                "**External AI Sharing Control**\n\n"
                "When enabled, non-PII career metrics (target career, skill labels, readiness "
                "score, missing skills, roadmap & interview progress) are sent to "
                "**Google Gemini**. Raw resumes, passwords, and emails are **never sent**."
            )
            new_consent = st.checkbox(
                "Enable Gemini AI responses",
                value=consent_ai,
                key="cl_coach_ai_consent",
            )
            if new_consent != consent_ai:
                update_privacy_preferences(
                    settings.db_path,
                    actor=user,
                    target_user_id=user.id,
                    consent_resume_storage=bool(prefs["consent_resume_storage"]),
                    consent_analytics_aggregation=bool(prefs["consent_analytics_aggregation"]),
                    retention_days=int(prefs["retention_days"]),
                    consent_external_ai=new_consent,
                )
                st.session_state["cl_coach_consent_notice"] = (
                    "External Gemini coaching enabled."
                    if new_consent
                    else "External AI sharing revoked. Switched cleanly to Local Summary Mode."
                )
                st.rerun()

        if notice := st.session_state.pop("cl_coach_consent_notice", None):
            st.success(str(notice))

        show_ctx = st.checkbox("User Context Panel", value=True, key="cl_coach_show_ctx")
        if show_ctx:
            target_role = ctx.get("top_role") or ctx.get("target_category") or "Not selected yet"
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
            rm_note = f"{ctx.get('roadmap_completed', 0)}/{ctx.get('roadmap_total', 0)} completed"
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

    # ------------------------------------------------------------------
    # Left/Main Column: Hero Stage, 4 Cards, History Bar & Chat Area
    # ------------------------------------------------------------------
    with c_main:
        role_hint = ctx.get("top_role") or ctx.get("target_category") or "India IT Career Guidance"
        skill_hint = f"{len(ctx.get('extracted_skills') or [])} tracked skill(s)"
        is_thinking = bool(st.session_state.get("cl_coach_thinking", False))

        _careerlens_coach_stage(
            gemini_connected=bool(gemini_verified and consent_ai),
            is_thinking=is_thinking,
            status_label=status_label,
            context_hint=f"{role_hint} · {skill_hint}",
            key="cl_coach_hero_stage",
        )

        # 4 Interactive Suggested Question Cards directly below the hero banner
        picked_question: str | None = None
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

        # Compact Multi-Conversation Toolbar (no secondary sidebar)
        conversations = list_ai_coach_conversations(
            settings.db_path, actor=user, target_user_id=user.id
        )
        if "cl_coach_conv_id" not in st.session_state:
            st.session_state["cl_coach_conv_id"] = (
                conversations[0]["conversation_id"] if conversations else "default"
            )
        active_conv_id = str(st.session_state["cl_coach_conv_id"])

        tb1, tb2, tb3 = st.columns([0.24, 0.50, 0.26], gap="small")
        with tb1:
            if st.button("+ New Chat", key="cl_coach_new_chat", use_container_width=True):
                new_id = f"chat-{uuid.uuid4().hex[:10]}"
                st.session_state["cl_coach_conv_id"] = new_id
                st.session_state.pop("cl_coach_copied_id", None)
                st.rerun()

        with tb2:
            if conversations:
                conv_ids = [c["conversation_id"] for c in conversations]
                if active_conv_id not in conv_ids:
                    conv_ids = [active_conv_id, *conv_ids]
                conv_labels = {
                    c["conversation_id"]: (
                        f"{c['title']} ({c['message_count']} msgs · "
                        f"{_format_msg_time(str(c['last_updated_at']))})"
                    )
                    for c in conversations
                }
                conv_labels.setdefault(active_conv_id, "New Conversation")
                chosen_conv = st.selectbox(
                    "Conversation History",
                    options=conv_ids,
                    index=conv_ids.index(active_conv_id),
                    format_func=lambda cid: conv_labels.get(cid, cid),
                    label_visibility="collapsed",
                    key="cl_coach_conv_picker",
                )
                if chosen_conv != active_conv_id:
                    st.session_state["cl_coach_conv_id"] = chosen_conv
                    st.rerun()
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
                        key="cl_coach_rename_input",
                    )
                    if st.button("Save Name", key="cl_coach_rename_btn", use_container_width=True):
                        try:
                            rename_ai_coach_conversation(
                                settings.db_path,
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
                            settings.db_path,
                            actor=user,
                            target_user_id=user.id,
                            conversation_id=active_conv_id,
                        )
                        remaining = list_ai_coach_conversations(
                            settings.db_path, actor=user, target_user_id=user.id
                        )
                        st.session_state["cl_coach_conv_id"] = (
                            remaining[0]["conversation_id"] if remaining else "default"
                        )
                        st.rerun()
                else:
                    st.caption("Send a message first to save, rename, or delete this thread.")

        history = list_ai_coach_messages(
            settings.db_path,
            actor=user,
            target_user_id=user.id,
            conversation_id=active_conv_id,
        )

        # Render existing conversation turns
        regenerate_target: dict[str, Any] | None = None
        if not history and not picked_question:
            st.markdown(
                '<div class="cl-empty-box" style="margin-top:0.65rem;">'
                + (f'<img class="cl-empty-box-img" src="{char_uri}" alt="" />' if char_uri else "")
                + "<div>"
                '<div class="cl-card-title" style="margin-bottom:0.2rem;">'
                "Ready when you are</div>"
                '<div class="cl-kpi-note">'
                "Pick one of the four quick cards above or ask in English, Hindi, or Hinglish "
                "below to start personalized career coaching."
                "</div></div></div>",
                unsafe_allow_html=True,
            )
        else:
            for i, msg in enumerate(history):
                mid = int(msg["id"])
                ts_lbl = _format_msg_time(str(msg.get("created_at") or ""))
                if msg["role"] == "user":
                    st.markdown(
                        '<div class="cl-msg-row cl-msg-user">'
                        '<div class="cl-bubble-user">'
                        f'<div class="cl-bubble-text">{esc(msg["message_text"])}</div>'
                        f'<div class="cl-msg-meta" style="text-align:right;">{esc(ts_lbl)}</div>'
                        "</div>"
                        f'<div class="cl-user-avatar">{esc(user_initials)}</div>'
                        "</div>",
                        unsafe_allow_html=True,
                    )
                else:
                    with st.container(key=f"cl_bot_msg_{mid}"):
                        prov = str(msg.get("provider_name") or "CareerLens AI")
                        is_live_src = (
                            "Gemini" in prov and "Summary" not in prov and "Fallback" not in prov
                        )
                        badge_cls = "cl-badge-emerald" if is_live_src else "cl-badge-cyan"
                        avatar_html = (
                            f'<img class="cl-bot-avatar" src="{char_uri}" alt="" />'
                            if char_uri
                            else ""
                        )
                        st.markdown(
                            '<div class="cl-bot-head">'
                            f'<span class="cl-bot-id">{avatar_html}'
                            "<span>CareerLens AI Coach</span></span>"
                            f'<span><span class="cl-badge {badge_cls}">{esc(prov)}</span> '
                            f'<span class="cl-msg-meta">{esc(ts_lbl)}</span></span>'
                            "</div>",
                            unsafe_allow_html=True,
                        )
                        st.markdown(msg["message_text"])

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

        # Bottom Rounded Message Composer (Enter submits, Shift+Enter newline)
        typed_q = st.chat_input(
            "Ask me anything about your career...",
            key="cl_coach_chat_input",
        )

        # Dispatch Regeneration OR New Prompt (with streaming & thinking animation)
        active_prompt: str | None = None
        prompt_history: list[dict[str, Any]] = history
        is_regen = False

        if regenerate_target is not None:
            delete_ai_coach_messages_after(
                settings.db_path,
                actor=user,
                target_user_id=user.id,
                conversation_id=active_conv_id,
                min_message_id_inclusive=int(regenerate_target["assistant_id"]),
            )
            active_prompt = str(regenerate_target["question"])
            prompt_history = list(regenerate_target["history_before"])
            is_regen = True
        else:
            raw_typed = typed_q.strip() if isinstance(typed_q, str) and typed_q.strip() else None
            active_prompt = picked_question or raw_typed

        if active_prompt:
            if not is_regen:
                append_ai_coach_message(
                    settings.db_path,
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

            st.markdown(
                '<div class="cl-thinking-pill">'
                "CareerLens Robot is preparing your guidance...</div>",
                unsafe_allow_html=True,
            )
            chunk_iter, outcome = stream_coach_reply(
                settings=settings,
                question=active_prompt,
                consent_external_ai=consent_ai,
                workspace_context=ctx,
                history=prompt_history,
                db_path=settings.db_path,
            )
            streamed_out = st.write_stream(chunk_iter)
            final_text = str(outcome.get("full_text") or streamed_out or "").strip()
            append_ai_coach_message(
                settings.db_path,
                actor=user,
                target_user_id=user.id,
                role="assistant",
                provider_name=str(outcome.get("provider_label") or "CareerLens AI"),
                message_text=final_text,
                used_context=dict(outcome.get("used_context_summary") or {}),
                conversation_id=active_conv_id,
            )
            st.session_state["cl_coach_should_scroll"] = True
            st.rerun()

        if st.session_state.pop("cl_coach_should_scroll", False):
            _auto_scroll_bottom_script()


if __name__ == "__main__":
    render_coach_page()
