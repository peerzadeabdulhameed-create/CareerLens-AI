"""Interactive, XSS-safe visual renderers for AI Career Coach responses."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

import plotly.graph_objects as go
import streamlit as st

from careerlens.analytics.charts import (
    build_career_knowledge_graph_figure,
    build_career_readiness_gauge_figure,
    build_skill_gap_comparison_figure,
)
from careerlens.db.repositories import (
    get_occupation_detail,
    list_active_occupations,
    list_learning_roadmap_items,
    list_user_recommendations,
    save_learning_roadmap_items,
    update_ai_coach_message_visual_payload,
    update_roadmap_item_progress,
)
from careerlens.nlp.coach_visuals import (
    CoachVisualPayload,
    DiagramSpec,
    JobQueryFilterSpec,
    RoadmapVisualSpec,
    build_diagram_mermaid_export,
    build_diagram_svg,
    build_roadmap_overview_svg,
    filter_ranked_vacancies_for_query,
    roadmap_to_db_items,
    roadmap_to_markdown_export,
    svg_to_data_uri,
)
from careerlens.providers.base import is_valid_http_url
from careerlens.providers.companies import match_employer_from_text
from careerlens.providers.job_matcher import VacancyMatchInput, rank_vacancies_for_candidate
from careerlens.providers.manager import list_cached_vacancies
from careerlens.ui.components import esc, format_internship_compensation_badge

_PHASE_ICONS: dict[str, str] = {
    "compass": (
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><circle cx="12" cy="12" r="9"/>'
        '<polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/></svg>'
    ),
    "code": (
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>'
    ),
    "layers": (
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><path d="M12 2L2 7l10 5 10-5-10-5z"/>'
        '<path d="M2 12l10 5 10-5"/><path d="M2 17l10 5 10-5"/></svg>'
    ),
    "database": (
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><ellipse cx="12" cy="5" rx="9" ry="3"/>'
        '<path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/></svg>'
    ),
    "shield": (
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>'
    ),
    "rocket": (
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"/>'
        '<path d="M12 15l-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"/></svg>'
    ),
    "briefcase": (
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><rect x="3" y="7" width="18" height="13" rx="2"/>'
        '<path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>'
    ),
    "target": (
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/></svg>'
    ),
}

_FORMAT_BADGE_LABELS: dict[str, str] = {
    "roadmap": "Visual Learning Roadmap",
    "flowchart": "Process Flowchart",
    "architecture": "Architecture Diagram",
    "decision_tree": "Decision Tree",
    "er_diagram": "Entity-Relationship Diagram",
    "sequence": "Sequence Diagram",
    "comparison_table": "Comparison Matrix",
    "timeline": "Learning Timeline",
    "checklist": "Interactive Checklist",
    "skill_gap_chart": "Verified Skill-Gap Chart",
    "career_comparison_chart": "Verified Career Comparison",
    "knowledge_graph": "Skill Knowledge Graph",
    "job_cards": "Live India IT Vacancies",
}


@st.dialog("Expanded Diagram View", width="large")
def _open_diagram_modal(
    *,
    title: str,
    svg_markup: str,
    mermaid_source: str,
    file_stem: str,
) -> None:
    st.subheader(title)
    uri = svg_to_data_uri(svg_markup)
    st.markdown(
        f'<div class="cl-viz-modal-frame"><img src="{uri}" alt="{esc(title)}" '
        'class="cl-coach-diagram-img" /></div>',
        unsafe_allow_html=True,
    )
    dl_col, src_col = st.columns([0.4, 0.6], gap="small")
    with dl_col:
        st.download_button(
            "Download SVG",
            data=svg_markup.encode("utf-8"),
            file_name=f"{file_stem}.svg",
            mime="image/svg+xml",
            use_container_width=True,
        )
    with src_col:
        if mermaid_source:
            with st.expander("Diagram Source (Mermaid)"):
                st.code(mermaid_source, language="mermaid")


def _switch_page(page_key: str) -> None:
    nav_pages = st.session_state.get("_cl_nav_pages") or {}
    target = nav_pages.get(page_key)
    if target is not None:
        st.switch_page(target)


def _match_best_occupation_index(
    roadmap: RoadmapVisualSpec,
    occupations: list[dict[str, Any]],
) -> int:
    if not occupations:
        return 0
    hint = f"{roadmap.target_occupation_hint} {roadmap.career_objective}".lower()
    hint_tokens = {tok for tok in hint.replace("-", " ").split() if len(tok) >= 3}
    best_idx = 0
    best_score = -1
    for i, occ in enumerate(occupations):
        title_low = str(occ.get("title") or "").lower()
        cat_low = str(occ.get("category_name") or "").lower()
        score = 0
        if title_low and title_low in hint:
            score += 10
        for tok in hint_tokens:
            if tok in title_low:
                score += 3
            elif tok in cat_low:
                score += 1
        if score > best_score:
            best_score = score
            best_idx = i
    return best_idx


def _render_diagram_card(
    msg_id: int,
    spec: DiagramSpec,
    vtype: str,
) -> None:
    svg_markup = build_diagram_svg(spec)
    mermaid_src = build_diagram_mermaid_export(spec)
    uri = svg_to_data_uri(svg_markup)
    badge = _FORMAT_BADGE_LABELS.get(vtype, "Visual Diagram")

    st.markdown(
        '<div class="cl-viz-card">'
        '<div class="cl-viz-head">'
        f'<span class="cl-viz-badge">{esc(badge)}</span>'
        f'<span class="cl-viz-title">{esc(spec.title)}</span>'
        "</div>"
        f'<div class="cl-viz-diagram-wrap"><img src="{uri}" alt="{esc(spec.title)}" '
        'class="cl-coach-diagram-img" /></div>'
        "</div>",
        unsafe_allow_html=True,
    )
    b1, b2, b3, _ = st.columns([0.22, 0.22, 0.24, 0.32], gap="small")
    with b1:
        if st.button("Expand Diagram", key=f"cl_viz_exp_{msg_id}", use_container_width=True):
            _open_diagram_modal(
                title=spec.title,
                svg_markup=svg_markup,
                mermaid_source=mermaid_src,
                file_stem=f"careerlens_{vtype}_{msg_id}",
            )
    with b2:
        st.download_button(
            "Download SVG",
            data=svg_markup.encode("utf-8"),
            file_name=f"careerlens_{vtype}_{msg_id}.svg",
            mime="image/svg+xml",
            key=f"cl_viz_dl_{msg_id}",
            use_container_width=True,
        )
    with b3:
        with st.popover("Diagram Source", use_container_width=True):
            st.code(mermaid_src, language="mermaid")


def _render_roadmap_card(
    msg_id: int,
    payload: CoachVisualPayload,
    roadmap: RoadmapVisualSpec,
    *,
    db_path: Path,
    user: Any,
    selected_resume_id: int | None,
) -> None:
    phase_blocks: list[str] = []
    for idx, ph in enumerate(roadmap.phases):
        icon_svg = _PHASE_ICONS.get(ph.icon, _PHASE_ICONS["layers"])
        chips_html = "".join(
            f'<span class="cl-rm-chip">{esc(s)}</span>'
            for s in (ph.skills[:4] + ph.technologies[:3])[:6]
        )
        details_parts: list[str] = []
        if ph.prerequisites:
            details_parts.append(
                f"<div><strong>Prereqs:</strong> {esc(', '.join(ph.prerequisites[:3]))}</div>"
            )
        if ph.exercises:
            details_parts.append(
                f"<div><strong>Exercises:</strong> {esc(ph.exercises[0])}</div>"
            )
        if ph.projects:
            details_parts.append(
                f"<div><strong>Project:</strong> {esc(ph.projects[0])}</div>"
            )
        if ph.milestones:
            details_parts.append(
                f"<div><strong>Milestone:</strong> {esc(ph.milestones[0])}</div>"
            )
        arrow_html = (
            '<div class="cl-rm-arrow" aria-hidden="true">'
            '<span class="cl-rm-arrow-lr">&rarr;</span>'
            '<span class="cl-rm-arrow-td">&darr;</span>'
            "</div>"
            if idx < len(roadmap.phases) - 1
            else ""
        )
        phase_blocks.append(
            '<div class="cl-rm-step-wrap">'
            '<div class="cl-rm-phase-card">'
            '<div class="cl-rm-phase-top">'
            f'<span class="cl-rm-phase-num">Phase {ph.phase_number}</span>'
            f'<span class="cl-rm-phase-icon">{icon_svg}</span>'
            "</div>"
            f'<div class="cl-rm-phase-title">{esc(ph.title)}</div>'
            f'<div class="cl-rm-phase-dur">{esc(ph.duration_label)}</div>'
            + (
                f'<div class="cl-rm-phase-sum">{esc(ph.summary)}</div>'
                if ph.summary
                else ""
            )
            + (f'<div class="cl-rm-chips">{chips_html}</div>' if chips_html else "")
            + (f'<div class="cl-rm-details">{"".join(details_parts)}</div>' if details_parts else "")
            + "</div>"
            + arrow_html
            + "</div>"
        )

    prep_html = "".join(f"<li>{esc(x)}</li>" for x in roadmap.interview_prep[:4])
    next_html = "".join(f"<li>{esc(x)}</li>" for x in roadmap.next_steps[:4])
    extras_html = ""
    if prep_html or next_html:
        extras_html = '<div class="cl-rm-extras">'
        if prep_html:
            extras_html += (
                '<div class="cl-rm-extra-box">'
                '<div class="cl-rm-extra-title">Interview Preparation</div>'
                f"<ul>{prep_html}</ul></div>"
            )
        if next_html:
            extras_html += (
                '<div class="cl-rm-extra-box">'
                '<div class="cl-rm-extra-title">Suggested Next Steps</div>'
                f"<ul>{next_html}</ul></div>"
            )
        extras_html += "</div>"

    st.markdown(
        '<div class="cl-viz-card">'
        '<div class="cl-viz-head">'
        '<span class="cl-viz-badge">Visual Learning Roadmap</span>'
        f'<span class="cl-viz-title">{esc(roadmap.career_objective)}</span>'
        "</div>"
        '<div class="cl-rm-meta-strip">'
        f'<span class="cl-rm-meta-pill">Level: {esc(roadmap.current_level)}</span>'
        f'<span class="cl-rm-meta-pill is-suggested">{esc(roadmap.suggested_duration)} · Suggested guidance</span>'
        "</div>"
        f'<div class="cl-rm-track">{"".join(phase_blocks)}</div>'
        f"{extras_html}"
        "</div>",
        unsafe_allow_html=True,
    )

    rm_svg = build_roadmap_overview_svg(roadmap)
    rm_md = roadmap_to_markdown_export(roadmap)

    c1, c2, c3, _ = st.columns([0.28, 0.22, 0.24, 0.26], gap="small")
    confirm_key = f"cl_rm_save_confirm_{msg_id}"
    with c1:
        save_lbl = (
            "Saved in Roadmap"
            if payload.saved_roadmap_occ_id
            else "Save Roadmap"
        )
        if st.button(
            save_lbl,
            key=f"cl_rm_save_btn_{msg_id}",
            type="primary" if not payload.saved_roadmap_occ_id else "secondary",
            use_container_width=True,
        ):
            st.session_state[confirm_key] = not bool(st.session_state.get(confirm_key))
    with c2:
        if st.button("Expand Diagram", key=f"cl_rm_exp_{msg_id}", use_container_width=True):
            _open_diagram_modal(
                title=roadmap.career_objective,
                svg_markup=rm_svg,
                mermaid_source="",
                file_stem=f"careerlens_roadmap_{msg_id}",
            )
    with c3:
        st.download_button(
            "Download Plan",
            data=rm_md.encode("utf-8"),
            file_name=f"careerlens_roadmap_{msg_id}.md",
            mime="text/markdown",
            key=f"cl_rm_dl_{msg_id}",
            use_container_width=True,
        )

    if st.session_state.get(confirm_key):
        all_occs = list_active_occupations(db_path)
        if not all_occs:
            st.info("No active career catalog rows available to attach this roadmap.")
        else:
            occ_ids = [int(o["id"]) for o in all_occs]
            occ_labels = {int(o["id"]): f"{o['title']} [{o['category_name']}]" for o in all_occs}
            def_idx = _match_best_occupation_index(roadmap, all_occs)
            with st.container(key=f"cl_rm_confirm_box_{msg_id}"):
                st.caption(
                    "Confirm target occupation before saving. All new milestones start as "
                    "Not Started and preserve your existing completion progress."
                )
                chosen_occ = st.selectbox(
                    "Save under CareerLens Occupation",
                    options=occ_ids,
                    index=def_idx,
                    format_func=lambda oid: occ_labels.get(oid, str(oid)),
                    key=f"cl_rm_occ_sel_{msg_id}",
                )
                sc1, sc2 = st.columns(2, gap="small")
                with sc1:
                    if st.button(
                        "Confirm & Save Roadmap",
                        type="primary",
                        key=f"cl_rm_confirm_go_{msg_id}",
                        use_container_width=True,
                    ):
                        db_items = roadmap_to_db_items(roadmap)
                        save_learning_roadmap_items(
                            db_path,
                            actor=user,
                            target_user_id=user.id,
                            occupation_id=int(chosen_occ),
                            resume_id=selected_resume_id,
                            items=db_items,
                        )
                        updated_payload = payload.model_copy(
                            update={
                                "saved_roadmap_occ_id": int(chosen_occ),
                                "saved_roadmap_occ_title": occ_labels.get(int(chosen_occ), ""),
                            }
                        )
                        update_ai_coach_message_visual_payload(
                            db_path,
                            actor=user,
                            message_id=msg_id,
                            visual_payload=updated_payload.model_dump(),
                        )
                        st.session_state[confirm_key] = False
                        st.session_state["cl_coach_flash_msg"] = (
                            "Saved milestones cleanly to Learning Roadmap!"
                        )
                        st.rerun()
                with sc2:
                    if st.button(
                        "Cancel",
                        key=f"cl_rm_confirm_cancel_{msg_id}",
                        use_container_width=True,
                    ):
                        st.session_state[confirm_key] = False
                        st.rerun()

    if payload.saved_roadmap_occ_id:
        saved_items = list_learning_roadmap_items(
            db_path,
            actor=user,
            target_user_id=user.id,
            occupation_id=int(payload.saved_roadmap_occ_id),
        )
        if saved_items:
            done_cnt = sum(1 for r in saved_items if r["status"] == "completed")
            occ_lbl = payload.saved_roadmap_occ_title or "Saved Occupation"
            with st.expander(
                f"Track Milestones · {occ_lbl} ({done_cnt}/{len(saved_items)} completed)",
                expanded=False,
            ):
                options = ["not_started", "in_progress", "completed"]
                lbl_map = {
                    "not_started": "Not Started",
                    "in_progress": "In Progress",
                    "completed": "Completed",
                }
                for item in saved_items[:8]:
                    iid = int(item["id"])
                    cur_status = str(item["status"])
                    mc1, mc2 = st.columns([0.65, 0.35], gap="small")
                    with mc1:
                        st.markdown(
                            f"**Phase {item['phase_order']} · {item['skill_name']}**  \n"
                            f"<span style='color:#64748b;font-size:0.82rem;'>"
                            f"{esc(item['guidance_text'])}</span>",
                            unsafe_allow_html=True,
                        )
                    with mc2:
                        nxt_status = st.selectbox(
                            "Status",
                            options=options,
                            index=options.index(cur_status) if cur_status in options else 0,
                            format_func=lambda s, m=lbl_map: m.get(s, s),
                            label_visibility="collapsed",
                            key=f"cl_rm_track_{msg_id}_{iid}",
                        )
                        if nxt_status != cur_status:
                            update_roadmap_item_progress(
                                db_path,
                                actor=user,
                                item_id=iid,
                                status=nxt_status,
                            )
                            st.rerun()


def _render_table_card(msg_id: int, payload: CoachVisualPayload) -> None:
    tbl = payload.table
    if tbl is None:
        return
    headers = "".join(f"<th>{esc(col)}</th>" for col in tbl.columns)
    body_rows = "".join(
        "<tr>" + "".join(f"<td>{esc(cell)}</td>" for cell in row) + "</tr>"
        for row in tbl.rows
    )
    footnote_html = (
        f'<div class="cl-viz-foot">{esc(tbl.footnote)}</div>' if tbl.footnote else ""
    )
    st.markdown(
        '<div class="cl-viz-card">'
        '<div class="cl-viz-head">'
        '<span class="cl-viz-badge">Comparison Matrix</span>'
        f'<span class="cl-viz-title">{esc(payload.title or "Structured Comparison")}</span>'
        "</div>"
        '<div class="cl-viz-table-wrap"><table class="cl-viz-table">'
        f"<thead><tr>{headers}</tr></thead><tbody>{body_rows}</tbody></table></div>"
        f"{footnote_html}</div>",
        unsafe_allow_html=True,
    )
    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf)
    writer.writerow(tbl.columns)
    writer.writerows(tbl.rows)
    st.download_button(
        "Download Table (CSV)",
        data=csv_buf.getvalue().encode("utf-8"),
        file_name=f"careerlens_comparison_{msg_id}.csv",
        mime="text/csv",
        key=f"cl_tbl_dl_{msg_id}",
    )


def _render_timeline_card(msg_id: int, payload: CoachVisualPayload) -> None:
    tl = payload.timeline
    if tl is None:
        return
    items_html: list[str] = []
    md_lines = [f"# {payload.title or tl.total_duration}", ""]
    for idx, step in enumerate(tl.steps, start=1):
        deliv_html = "".join(
            f'<span class="cl-rm-chip">{esc(d)}</span>' for d in step.deliverables[:4]
        )
        items_html.append(
            '<div class="cl-tl-row">'
            f'<div class="cl-tl-marker">{idx}</div>'
            '<div class="cl-tl-body">'
            f'<div class="cl-tl-period">{esc(step.period)}</div>'
            f'<div class="cl-tl-title">{esc(step.title)}</div>'
            + (f'<div class="cl-tl-focus">{esc(step.focus)}</div>' if step.focus else "")
            + (f'<div class="cl-rm-chips">{deliv_html}</div>' if deliv_html else "")
            + "</div></div>"
        )
        md_lines.append(f"## {idx}. {step.period}: {step.title}")
        if step.focus:
            md_lines.append(step.focus)
        if step.deliverables:
            md_lines.extend(f"- {d}" for d in step.deliverables)
        md_lines.append("")

    dur_note = (
        f"{tl.total_duration} · Suggested pace" if tl.is_suggested_duration else tl.total_duration
    )
    st.markdown(
        '<div class="cl-viz-card">'
        '<div class="cl-viz-head">'
        '<span class="cl-viz-badge">Learning Timeline</span>'
        f'<span class="cl-viz-title">{esc(payload.title or "Milestone Timeline")}</span>'
        "</div>"
        '<div class="cl-rm-meta-strip">'
        f'<span class="cl-rm-meta-pill is-suggested">{esc(dur_note)}</span></div>'
        f'<div class="cl-tl-list">{"".join(items_html)}</div>'
        "</div>",
        unsafe_allow_html=True,
    )
    st.download_button(
        "Download Timeline",
        data="\n".join(md_lines).encode("utf-8"),
        file_name=f"careerlens_timeline_{msg_id}.md",
        mime="text/markdown",
        key=f"cl_tl_dl_{msg_id}",
    )


def _render_checklist_card(
    msg_id: int,
    payload: CoachVisualPayload,
    *,
    db_path: Path,
    user: Any,
) -> None:
    ck = payload.checklist
    if ck is None:
        return
    checked_set = set(payload.checklist_checked_ids or [])
    done_count = sum(1 for item in ck.items if item.id in checked_set)
    total_count = len(ck.items)

    st.markdown(
        '<div class="cl-viz-card cl-viz-card-compact">'
        '<div class="cl-viz-head">'
        '<span class="cl-viz-badge">Interactive Checklist</span>'
        f'<span class="cl-viz-title">{esc(ck.category)}</span>'
        f'<span class="cl-rm-meta-pill">{done_count} / {total_count} checked</span>'
        "</div></div>",
        unsafe_allow_html=True,
    )

    updated_checked = set(checked_set)
    changed = False
    with st.container(key=f"cl_ck_box_{msg_id}"):
        for item in ck.items:
            was_checked = item.id in checked_set
            label_txt = f"[{item.priority}] {item.label}"
            now_checked = st.checkbox(
                label_txt,
                value=was_checked,
                help=item.detail or None,
                key=f"cl_ck_item_{msg_id}_{item.id}",
            )
            if now_checked != was_checked:
                changed = True
                if now_checked:
                    updated_checked.add(item.id)
                else:
                    updated_checked.discard(item.id)

    if changed:
        new_payload = payload.model_copy(
            update={"checklist_checked_ids": sorted(updated_checked)}
        )
        update_ai_coach_message_visual_payload(
            db_path,
            actor=user,
            message_id=msg_id,
            visual_payload=new_payload.model_dump(),
        )
        st.rerun()


def _render_workspace_analytics_visual(
    msg_id: int,
    vtype: str,
    *,
    db_path: Path,
    user: Any,
    ctx: dict[str, Any],
    share_workspace_ai: bool,
    selected_resume_id: int | None,
) -> None:
    if not share_workspace_ai:
        st.info(
            "Personalized workspace charts stay private until you enable workspace context sharing "
            "in **Settings & Privacy**. Your actual scores and skills remain safely in your "
            "local workspace."
        )
        if st.button("Open Settings & Privacy", key=f"cl_viz_priv_{msg_id}"):
            _switch_page("settings")
        return

    recs = (
        list_user_recommendations(db_path, actor=user, resume_id=selected_resume_id)
        if selected_resume_id
        else []
    )
    if not recs:
        st.info(
            "Upload and analyze a resume in **Resume & Skills** first to generate verified "
            "skill-gap and career comparison charts."
        )
        if st.button("Open Resume & Skills", key=f"cl_viz_res_{msg_id}"):
            _switch_page("resume")
        return

    if vtype == "skill_gap_chart":
        fig = build_skill_gap_comparison_figure(recs, top_k=6)
        if fig is not None:
            st.plotly_chart(fig, use_container_width=True, key=f"cl_chart_gap_{msg_id}")
        readiness = ctx.get("readiness_score")
        if readiness is not None:
            gauge = build_career_readiness_gauge_figure(
                float(readiness), str(recs[0].get("occupation_title") or "Target Role")
            )
            st.plotly_chart(gauge, use_container_width=True, key=f"cl_chart_gauge_{msg_id}")
    elif vtype == "career_comparison_chart":
        titles = [str(r.get("occupation_title") or "Role")[:28] for r in recs[:6]]
        scores = [round(float(r.get("alignment_score") or 0.0) * 100.0, 1) for r in recs[:6]]
        fig = go.Figure(
            data=[
                go.Bar(
                    x=scores[::-1],
                    y=titles[::-1],
                    orientation="h",
                    marker_color="#7C3AED",
                    text=[f"{s:.1f}%" for s in scores[::-1]],
                    textposition="outside",
                )
            ]
        )
        fig.update_layout(
            title="Verified Career Alignment Comparison (%)",
            xaxis_title="TF-IDF + Skill Match Alignment (%)",
            xaxis=dict(range=[0, 108], gridcolor="#E5E0F3"),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="#FAF8FF",
            font=dict(color="#17143D", size=12),
            height=340,
            margin=dict(l=16, r=28, t=46, b=42),
        )
        st.plotly_chart(fig, use_container_width=True, key=f"cl_chart_cmp_{msg_id}")
    elif vtype == "knowledge_graph":
        top_occ_id = int(recs[0].get("occupation_id") or 0)
        occ_detail = get_occupation_detail(db_path, top_occ_id) if top_occ_id else None
        if occ_detail is not None:
            kg_fig = build_career_knowledge_graph_figure(
                occupation_title=str(occ_detail.get("title") or "Target Career"),
                category_name=str(occ_detail.get("category_name") or "India IT"),
                matched_skills=list(recs[0].get("explanation", {}).get("matched_essential") or [])
                + list(recs[0].get("explanation", {}).get("matched_optional") or []),
                missing_essential=list(recs[0].get("missing_essential_skills") or []),
                missing_optional=list(recs[0].get("missing_optional_skills") or []),
            )
            st.plotly_chart(kg_fig, use_container_width=True, key=f"cl_chart_kg_{msg_id}")


def _filter_cached_vacancies_for_query(
    db_path: Path,
    *,
    job_filter: JobQueryFilterSpec | None,
    ctx: dict[str, Any],
    share_workspace_ai: bool,
) -> tuple[list[Any], dict[str, list[Any]]]:
    comp_name = str(getattr(job_filter, "company_filter", "") or "").strip()
    is_intern_q = bool(getattr(job_filter, "internship_only", False))
    cached = list_cached_vacancies(
        db_path,
        company_name=comp_name or None,
        employment_type="internship" if is_intern_q else None,
        limit=120,
    )
    if not cached:
        return [], {}

    skills = tuple(ctx.get("extracted_skills") or []) if share_workspace_ai else ()
    exp_lvl = str(ctx.get("experience_level") or "fresher") if share_workspace_ai else "fresher"
    pref_city = (
        str(job_filter.city_filter or ctx.get("preferred_city") or "")
        if job_filter
        else str(ctx.get("preferred_city") or "")
    )
    cand = VacancyMatchInput(
        confirmed_skills=skills,
        resume_text="",
        professional_experience_years=0.0,
        is_student=(exp_lvl == "student"),
        experience_level=exp_lvl,
        preferred_categories=(),
        preferred_cities=(pref_city,) if pref_city else (),
        target_employment_type="internship" if is_intern_q else "any",
    )
    ranked = rank_vacancies_for_candidate(cached, cand, reference_skills=skills)
    filtered = filter_ranked_vacancies_for_query(ranked, job_filter, exp_lvl=exp_lvl)

    city_buckets: dict[str, list[Any]] = {}
    if job_filter and len(job_filter.compare_cities) >= 2:
        for city_name in job_filter.compare_cities:
            clow = city_name.lower()
            city_buckets[city_name] = [
                r
                for r in ranked
                if clow in f"{r.vacancy.city} {r.vacancy.location_raw}".lower()
            ]
    return filtered[:6], city_buckets


def _render_job_cards_block(
    msg_id: int,
    payload: CoachVisualPayload,
    *,
    db_path: Path,
    ctx: dict[str, Any],
    share_workspace_ai: bool,
) -> None:
    matched, city_buckets = _filter_cached_vacancies_for_query(
        db_path,
        job_filter=payload.job_filter,
        ctx=ctx,
        share_workspace_ai=share_workspace_ai,
    )
    if not matched:
        jf = payload.job_filter
        comp_lbl = str(getattr(jf, "company_filter", "") or "").strip()
        portal_url = str(getattr(jf, "company_portal_url", "") or "").strip()
        mentioned = list(getattr(jf, "mentioned_companies", ()) or ())
        if mentioned:
            portal_cards: list[str] = []
            for cname in mentioned[:6]:
                emp_m = match_employer_from_text(cname)
                if emp_m is not None and is_valid_http_url(emp_m.career_portal_url):
                    portal_cards.append(
                        '<div class="cl-coach-job-card">'
                        '<div class="cl-coach-job-top">'
                        f'<div><div class="cl-coach-job-title">{esc(emp_m.company_name)} — Official Careers</div>'
                        f'<div class="cl-coach-job-sub">{esc(emp_m.integration_note[:140])}</div></div>'
                        '<span class="cl-viz-badge">Official Portal</span></div>'
                        f'<div class="cl-coach-job-foot"><a class="cl-job-apply-link" '
                        f'href="{esc(emp_m.career_portal_url)}" target="_blank" '
                        'rel="noopener noreferrer">Open Official Portal &rarr;</a></div></div>'
                    )
            if portal_cards:
                st.markdown(
                    '<div class="cl-coach-jobs-grid">' + "".join(portal_cards) + "</div>",
                    unsafe_allow_html=True,
                )
                return
        if comp_lbl and is_valid_http_url(portal_url):
            st.markdown(
                '<div class="cl-coach-job-card">'
                '<div class="cl-coach-job-top">'
                f'<div><div class="cl-coach-job-title">{esc(comp_lbl)} — Official Careers Portal</div>'
                '<div class="cl-coach-job-sub">Automated individual vacancy retrieval is unavailable '
                'for this employer portal (respecting portal rate limits / robots policy).</div></div>'
                '<span class="cl-viz-badge">Official Portal Only</span>'
                "</div>"
                f'<div class="cl-coach-job-foot"><a class="cl-job-apply-link" href="{esc(portal_url)}" '
                'target="_blank" rel="noopener noreferrer">Open Official Careers &rarr;</a></div>'
                "</div>",
                unsafe_allow_html=True,
            )
            return
        st.info(
            "No live matching vacancies are currently cached in your local database. Open **Jobs** or **Internships** "
            "to fetch verified openings from Top Technology Companies and India IT feeds."
        )
        if st.button("Open Jobs", key=f"cl_jobs_empty_nav_{msg_id}"):
            _switch_page("jobs")
        return

    if city_buckets:
        rows_html = ""
        for city_name, items in city_buckets.items():
            cnt = len(items)
            intern_cnt = sum(
                1
                for r in items
                if "intern" in f"{r.vacancy.employment_type} {r.vacancy.title}".lower()
            )
            avg_m = f"{sum(r.match_score for r in items) / cnt:.0f}%" if cnt else "--"
            rows_html += (
                f"<tr><td><strong>{esc(city_name)}</strong></td>"
                f"<td>{cnt}</td><td>{intern_cnt}</td><td>{esc(avg_m)}</td></tr>"
            )
        st.markdown(
            '<div class="cl-viz-card cl-viz-card-compact">'
            '<div class="cl-viz-head">'
            '<span class="cl-viz-badge">Verified City Comparison</span>'
            '<span class="cl-viz-title">Cached Live Vacancy Snapshot</span>'
            "</div>"
            '<div class="cl-viz-table-wrap"><table class="cl-viz-table">'
            "<thead><tr><th>City</th><th>Cached Openings</th><th>Internships</th>"
            "<th>Avg Resume Match</th></tr></thead>"
            f"<tbody>{rows_html}</tbody></table></div></div>",
            unsafe_allow_html=True,
        )

    cards_html: list[str] = []
    for item in matched[:4]:
        v = item.vacancy
        raw_url = v.apply_url if is_valid_http_url(v.apply_url) else v.redirect_url
        link_html = (
            f'<a class="cl-job-apply-link" href="{esc(raw_url)}" target="_blank" '
            'rel="noopener noreferrer">Apply &rarr;</a>'
            if is_valid_http_url(raw_url)
            else ""
        )
        missing_pills = "".join(
            f'<span class="cl-rm-chip is-warn">{esc(s)}</span>'
            for s in item.missing_required_skills[:3]
        )
        stipend_badge = ""
        if v.employment_type == "internship" or v.compensation_status != "not_disclosed":
            st_lbl, _ = format_internship_compensation_badge(v)
            stipend_badge = f'<span class="cl-rm-chip">{esc(st_lbl)}</span>'
        cards_html.append(
            '<div class="cl-coach-job-card">'
            '<div class="cl-coach-job-top">'
            f'<div><div class="cl-coach-job-title">{esc(v.title)}</div>'
            f'<div class="cl-coach-job-sub">{esc(v.company_name)} · '
            f'{esc(v.city or v.location_raw)} · {esc(v.work_mode)}</div></div>'
            f'<span class="cl-viz-badge">{item.match_score:.0f}% match</span>'
            "</div>"
            + (f'<div class="cl-rm-chips" style="margin-top:0.35rem;">{stipend_badge}</div>' if stipend_badge else "")
            + (
                f'<div class="cl-rm-chips" style="margin-top:0.35rem;">'
                f'<span class="cl-kpi-note" style="margin-right:4px;">Missing skills:</span>'
                f"{missing_pills}</div>"
                if missing_pills
                else ""
            )
            + '<div class="cl-coach-job-foot">'
            f'<span class="cl-kpi-note">Source: {esc(v.provider_name)} · {esc(v.employment_type)}</span>'
            f"{link_html}"
            "</div></div>"
        )

    st.markdown(
        '<div class="cl-coach-jobs-grid">' + "".join(cards_html) + "</div>",
        unsafe_allow_html=True,
    )
    if payload.job_filter and getattr(payload.job_filter, "mentioned_companies", None):
        shown_cos = {r.vacancy.company_name.casefold() for r in matched[:4]}
        extra_portals: list[str] = []
        for cname in payload.job_filter.mentioned_companies[:6]:
            if any(cname.casefold() in sc for sc in shown_cos):
                continue
            emp_m = match_employer_from_text(cname)
            if emp_m is not None and is_valid_http_url(emp_m.career_portal_url):
                extra_portals.append(
                    f'<a href="{esc(emp_m.career_portal_url)}" target="_blank" '
                    f'rel="noopener noreferrer">{esc(emp_m.company_name)} Careers &nearr;</a>'
                )
        if extra_portals:
            st.markdown(
                '<div class="cl-kpi-note" style="margin-top:0.35rem;">'
                "Official employer portals without public anonymous APIs: "
                + " &middot; ".join(extra_portals)
                + "</div>",
                unsafe_allow_html=True,
            )
    is_intern_nav = bool(getattr(payload.job_filter, "internship_only", False))
    nav_lbl = "Open Internships" if is_intern_nav else "View All Matching Jobs"
    nav_target = "internships" if is_intern_nav else "jobs"
    if st.button(nav_lbl, key=f"cl_jobs_nav_{msg_id}"):
        _switch_page(nav_target)


def render_coach_visual_block(
    *,
    msg_id: int,
    raw_visual_payload: dict[str, Any] | None,
    settings: Any,
    user: Any,
    ctx: dict[str, Any],
    share_workspace_ai: bool,
    selected_resume_id: int | None,
) -> str | None:
    """Render any validated visual component attached to a persisted Coach response.

    Returns a follow-up question string if the user clicked a follow-up chip.
    """
    if not raw_visual_payload or not isinstance(raw_visual_payload, dict):
        return None
    vtype_raw = str(raw_visual_payload.get("visualization_type") or "none")
    if vtype_raw in {"none", "code"} and not raw_visual_payload.get("follow_up_questions"):
        return None

    try:
        payload = CoachVisualPayload.model_validate(raw_visual_payload)
    except Exception:
        return None

    if payload.visualization_type in {
        "flowchart",
        "architecture",
        "decision_tree",
        "er_diagram",
        "sequence",
    } and payload.diagram is not None:
        _render_diagram_card(msg_id, payload.diagram, payload.visualization_type)
    elif payload.visualization_type == "roadmap" and payload.roadmap is not None:
        _render_roadmap_card(
            msg_id,
            payload,
            payload.roadmap,
            db_path=settings.db_path,
            user=user,
            selected_resume_id=selected_resume_id,
        )
    elif payload.visualization_type == "comparison_table" and payload.table is not None:
        _render_table_card(msg_id, payload)
    elif payload.visualization_type == "timeline" and payload.timeline is not None:
        _render_timeline_card(msg_id, payload)
    elif payload.visualization_type == "checklist" and payload.checklist is not None:
        _render_checklist_card(msg_id, payload, db_path=settings.db_path, user=user)
    elif payload.visualization_type in {
        "skill_gap_chart",
        "career_comparison_chart",
        "knowledge_graph",
    }:
        _render_workspace_analytics_visual(
            msg_id,
            payload.visualization_type,
            db_path=settings.db_path,
            user=user,
            ctx=ctx,
            share_workspace_ai=share_workspace_ai,
            selected_resume_id=selected_resume_id,
        )
    elif payload.visualization_type == "job_cards":
        _render_job_cards_block(
            msg_id,
            payload,
            db_path=settings.db_path,
            ctx=ctx,
            share_workspace_ai=share_workspace_ai,
        )

    # Related module quick shortcuts
    rel_map = {
        "recommendations": ("View Skill Gap", "recommendations"),
        "roadmap": ("Open Roadmap", "roadmap"),
        "jobs": ("Explore Jobs", "jobs"),
        "interview": ("Interview Prep", "interview"),
    }
    valid_rels = [r for r in payload.related_actions if r in rel_map]
    if valid_rels:
        cols = st.columns(len(valid_rels) + 1, gap="small")
        for idx, rkey in enumerate(valid_rels):
            lbl, page_target = rel_map[rkey]
            with cols[idx]:
                if st.button(lbl, key=f"cl_rel_{msg_id}_{rkey}", use_container_width=True):
                    _switch_page(page_target)

    # Follow-up question chips
    clicked_followup: str | None = None
    if payload.follow_up_questions:
        f_cols = st.columns(len(payload.follow_up_questions), gap="small")
        for idx, fq in enumerate(payload.follow_up_questions[:3]):
            with f_cols[idx]:
                if st.button(
                    fq,
                    key=f"cl_fu_{msg_id}_{idx}",
                    use_container_width=True,
                ):
                    clicked_followup = fq
    return clicked_followup
