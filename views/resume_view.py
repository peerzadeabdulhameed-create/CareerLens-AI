"""Resume & Skills Intelligence Workspace (Upload, Understand, Improve, Career Matches)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
import re
from typing import Any

import streamlit as st

from careerlens.db.repositories import (
    delete_user_resume,
    download_user_resume,
    load_user_workspace_bundle,
    update_resume_extracted_skills,
    upsert_user_career_profile,
)
from careerlens.nlp.intelligence import (
    analyze_resume_improvements,
    compare_resume_against_job_description,
    compute_career_readiness,
    generate_ai_resume_rewrite,
)
from careerlens.nlp.pipeline import (
    process_and_store_resume,
    recalculate_recommendations_for_resume,
)
from careerlens.nlp.resume_parser import count_words
from careerlens.nlp.skill_extractor import (
    RESUME_SKILL_CATEGORIES,
    ResumeExtractionResult,
    SkillMatchRule,
    classify_resume_skill_category,
)
from careerlens.ui.components import (
    build_resume_completeness_svg,
    build_skeleton_cards_html,
    esc,
    load_asset_data_uri,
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
    require_page_access,
    set_flash_message,
    set_request_scoped_notifications,
)
from views.recommendations_view import _rebuild_extraction_model

_ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
_RESUME_3D_CARD_PATH = _ASSETS_DIR / "resume_3d_card.webp"
_ICON_DOC_SVG = (
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>'
    '<polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/>'
    '<line x1="16" y1="17" x2="8" y2="17"/></svg>'
)


def _navigate_to(route_key: str) -> None:
    """Safely switch Streamlit multipage route when registered in app.py."""
    pages = st.session_state.get("_cl_nav_pages")
    if isinstance(pages, dict) and route_key in pages:
        st.switch_page(pages[route_key])
    else:
        st.info("Use the left navigation sidebar to open that section.")


def _format_experience_label(
    ext: dict[str, Any] | None,
    ext_model: ResumeExtractionResult | None = None,
) -> str:
    """Format work experience honestly, separating internships from full-time employment."""
    if ext_model is not None:
        ft = ext_model.experience.full_time_months
        intern = ext_model.experience.internship_months
        fl = ext_model.experience.freelance_months
        parts: list[str] = []
        if ft:
            yrs = round(ft / 12.0, 1)
            parts.append(f"{ft} mo(s) ({yrs} yrs) full-time" if ft < 12 else f"{yrs} yrs full-time")
        if intern:
            parts.append(f"{intern} mo(s) internship")
        if fl:
            parts.append(f"{fl} mo(s) freelance")
        if parts:
            return " · ".join(parts)
        return "Fresher / Not specified"

    if not ext:
        return "Not specified"
    ymin = ext.get("experience_years_min")
    ymax = ext.get("experience_years_max")
    if ymin is None:
        snippets = " ".join(str(s) for s in ext.get("experience_snippets", [])).lower()
        return "Fresher / Intern" if ("fresher" in snippets or "intern" in snippets) else "Unstated"
    if ymax is not None and ymax != ymin:
        return f"{ymin:.1f}–{ymax:.1f} yrs"
    return f"{ymin:.1f} yrs"


def _format_file_size(size_bytes: int | None) -> str:
    """Render concise human-readable file size."""
    val = max(0, int(size_bytes or 0))
    if val >= 1024 * 1024:
        return f"{val / (1024 * 1024):.1f} MB"
    return f"{max(1, round(val / 1024))} KB"


def _coerce_uploaded_date(value: Any) -> date | datetime | None:
    """Safely normalize datetime, date, or ISO-8601 timestamp strings preserving timezone."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            return datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _format_uploaded_date(ts: Any, *, fallback: str = "Unknown date") -> str:
    """Format uploaded_at safely as YYYY-MM-DD for resume history selectors."""
    parsed = _coerce_uploaded_date(ts)
    if parsed is None:
        return fallback
    return parsed.strftime("%Y-%m-%d")


def _format_uploaded_label(iso_ts: Any) -> str:
    """Format timestamp neatly for display inside the file status bar."""
    parsed = _coerce_uploaded_date(iso_ts)
    if parsed is None:
        return "Analyzed"
    return f"Analyzed {parsed.strftime('%d %b %Y')}"


def _build_journey_html(*, has_resume: bool, has_confirmed: bool, has_recs: bool) -> str:
    """Render clean 4-stage Resume Intelligence guide bar."""
    s2_cls = "is-done" if has_confirmed else ("is-active" if has_resume else "")
    stages = [
        ("1. Upload", "is-done" if has_resume else "is-active"),
        ("2. Understand", s2_cls),
        ("3. Improve", "is-active" if has_confirmed else ""),
        ("4. Explore Careers", "is-done" if has_recs else ""),
    ]
    pills = "".join(
        f'<span class="cl-res-step-pill {cls}">{esc(label)}</span>' for label, cls in stages
    )
    return f'<div class="cl-res-journey">{pills}</div>'


def _build_resume_preview_card_html(
    resume_text: str,
    ext_model: ResumeExtractionResult,
) -> str:
    """Render styled document preview mirror showing real parsed resume sections."""
    edu_lines = [
        f"{ed.degree} ({ed.field_of_study})"
        if ed.field_of_study
        else ed.degree
        for ed in ext_model.education[:3]
    ]
    if not edu_lines and resume_text.strip():
        edu_lines = ["Not detected cleanly — check preview text below."]

    skill_names = ", ".join(s.display_name for s in ext_model.skills[:10]) or "None confirmed yet"

    proj_lines = [p.title for p in ext_model.structured_projects[:3]]
    if not proj_lines and ext_model.projects:
        proj_lines = [p[:85] for p in ext_model.projects[:3]]

    cert_lines = list(ext_model.certifications[:3])

    def _sec_block(title: str, lines: list[str], empty_note: str) -> str:
        items_html = (
            "".join(f'<div class="cl-preview-line">&bull; {esc(ln)}</div>' for ln in lines)
            if lines
            else f'<div class="cl-preview-line" style="color:#9ca3af;">{esc(empty_note)}</div>'
        )
        return f'<div class="cl-preview-sec-title">{esc(title)}</div>{items_html}'

    head_line = next(
        (ln.strip()[:48] for ln in resume_text.splitlines() if ln.strip()),
        "Student Resume",
    )
    return (
        '<div class="cl-preview-doc">'
        '<div style="display:flex;align-items:center;gap:0.75rem;margin-bottom:0.6rem;">'
        '<div style="width:40px;height:40px;border-radius:50%;background:#ede9fe;color:#5b21b6;'
        'display:flex;align-items:center;justify-content:center;font-weight:800;">'
        f"{esc(head_line[:2].upper())}</div>"
        f'<div><div style="font-weight:800;color:#17143d;font-size:0.9rem;">{esc(head_line)}</div>'
        '<div style="font-size:0.76rem;color:#6b7280;">Structured Document Preview</div></div>'
        "</div>"
        + _sec_block("Education", edu_lines, "No degree details parsed yet.")
        + _sec_block("Skills", [skill_names], "No technical skills extracted yet.")
        + _sec_block("Projects", proj_lines, "No project titles detected yet.")
        + _sec_block("Certifications", cert_lines, "Optional — none detected.")
        + "</div>"
    )


def _render_overview_tab(
    *,
    resume_text: str,
    ext: dict[str, Any],
    ext_model: ResumeExtractionResult,
    report: Any,
    recs: list[dict[str, Any]],
    career_profile: dict[str, Any],
    settings: Any,
    user: Any,
) -> None:
    """Tab 1: Completeness score card, skill strip, top improvements, and profile summary cards."""
    card_illu_uri = load_asset_data_uri(str(_RESUME_3D_CARD_PATH))
    illu_html = (
        f'<img class="cl-res-card-illu" src="{card_illu_uri}" alt="" />'
        if card_illu_uri
        else ""
    )
    rating_cls = {
        "Strong": "cl-rating-strong",
        "Good": "cl-rating-good",
        "Fair": "cl-rating-fair",
    }.get(report.rating_label, "cl-rating-fair")
    imp_count = len(report.items)

    st.markdown(
        '<div class="cl-res-score-card">'
        + build_resume_completeness_svg(report.completeness_score)
        + "<div>"
        '<div style="font-size:1.05rem;font-weight:800;color:#17143d;">Resume Completeness</div>'
        f'<span class="cl-rating-pill {rating_cls}">{esc(report.rating_label)}</span>'
        f'<div style="font-size:0.88rem;color:#4b5563;line-height:1.45;">'
        f"{esc(report.rating_summary)}</div>"
        '<div class="cl-res-count-chip">'
        f"{imp_count} improvement(s) to review &middot; See Improve Resume tab</div>"
        "</div>"
        + illu_html
        + "</div>",
        unsafe_allow_html=True,
    )
    st.caption(report.disclaimer)

    # Compact 3-stat connection strip (distinct from Dashboard overall Readiness)
    top_rec = recs[0] if recs else None
    readiness = compute_career_readiness(
        extraction=ext_model,
        resume_text=resume_text,
        target_rec=top_rec,
        experience_level=str(career_profile.get("experience_level") or "fresher"),
        self_assessed_skills=career_profile.get("self_assessed_skills") or (),
    )
    confirmed_n = sum(1 for s in ext_model.skills if s.match_type == "user_confirmed")
    best_title = str(top_rec["occupation_title"]) if top_rec else "Run skill confirmation"
    best_pct = f"{float(top_rec['overall_match_score']):.0f}% match" if top_rec else "Pending"

    m1, m2, m3 = st.columns(3)
    with m1:
        st.markdown(
            '<div class="cl-profile-card">'
            '<div class="cl-kpi-label">Detected Skills</div>'
            f'<div style="font-size:1.35rem;font-weight:800;color:#17143d;">'
            f"{len(ext_model.skills)}</div>"
            f'<div class="cl-kpi-note">{confirmed_n} confirmed by you</div>'
            "</div>",
            unsafe_allow_html=True,
        )
    with m2:
        st.markdown(
            '<div class="cl-profile-card">'
            '<div class="cl-kpi-label">Target Role Readiness</div>'
            f'<div style="font-size:1.35rem;font-weight:800;color:#4f25cd;">'
            f"{readiness.score:.0f} / 100</div>"
            f'<div class="cl-kpi-note">For {esc(readiness.target_role_title)}</div>'
            "</div>",
            unsafe_allow_html=True,
        )
    with m3:
        st.markdown(
            '<div class="cl-profile-card">'
            '<div class="cl-kpi-label">Best Matching Career</div>'
            f'<div style="font-size:0.98rem;font-weight:800;color:#17143d;">'
            f"{esc(best_title)}</div>"
            f'<div class="cl-kpi-note">{esc(best_pct)}</div>'
            "</div>",
            unsafe_allow_html=True,
        )

    # Your Skills preview card (matches reference layout)
    badges_html = (
        "".join(
            '<span class="cl-skill-pill '
            f'{"is-confirmed" if s.match_type == "user_confirmed" else ""}">'
            f"{esc(s.display_name)}</span>"
            for s in ext_model.skills[:12]
        )
        if ext_model.skills
        else '<span class="cl-kpi-note">'
        "No standardized skills detected yet — add them in My Skills.</span>"
    )
    extra_badge = (
        f'<span class="cl-skill-pill">+{len(ext_model.skills) - 12} more</span>'
        if len(ext_model.skills) > 12
        else ""
    )
    st.markdown(
        '<div class="cl-res-section-card">'
        '<div class="cl-res-section-head">'
        '<div class="cl-res-section-title">Your Skills</div>'
        '<span style="font-size:0.82rem;font-weight:700;color:#6d28d9;">'
        'Manage all in "My Skills" tab &rarr;</span>'
        "</div>"
        f'<div class="cl-skill-cloud">{badges_html}{extra_badge}</div>'
        "</div>",
        unsafe_allow_html=True,
    )

    # Top Improvements card (matches reference layout)
    if report.items:
        rows_html: list[str] = []
        for idx, it in enumerate(report.items[:3], start=1):
            prio_cls = {
                "High": "cl-prio-high",
                "Medium": "cl-prio-medium",
                "Optional": "cl-prio-optional",
            }.get(it.priority, "cl-prio-optional")
            rows_html.append(
                '<div class="cl-imp-row">'
                f'<div class="cl-imp-icon-box">{idx}</div>'
                '<div style="flex:1;min-width:0;">'
                f'<div style="font-weight:800;color:#17143d;font-size:0.9rem;">{esc(it.title)} '
                f'<span class="cl-prio-tag {prio_cls}">{esc(it.priority)}</span></div>'
                f'<div style="font-size:0.8rem;color:#6b7280;margin-top:0.1rem;">'
                f"{esc(it.how_to_improve)}</div>"
                "</div>"
                f'<div style="font-size:0.8rem;font-weight:700;color:#6d28d9;white-space:nowrap;">'
                f"{esc(it.target_section)} &rarr;</div>"
                "</div>"
            )
        st.markdown(
            '<div class="cl-res-section-card">'
            '<div class="cl-res-section-head">'
            '<div class="cl-res-section-title">Top Improvements for Your Resume</div>'
            "</div>"
            + "".join(rows_html)
            + "</div>",
            unsafe_allow_html=True,
        )

    # Clear Student Profile Summary Cards
    st.markdown("### Resume Sections Summary")
    c1, c2 = st.columns(2)
    with c1:
        edu_items = (
            "".join(
                f"<li><strong>{esc(ed.degree)}</strong>"
                + (f" &mdash; {esc(ed.field_of_study)}" if ed.field_of_study else "")
                + f"<br/><span class='cl-kpi-note'>{esc(ed.snippet[:90])}</span></li>"
                for ed in ext_model.education[:4]
            )
            if ext_model.education
            else "<li>Not detected yet — add degree & graduation year to your resume.</li>"
        )
        st.markdown(
            '<div class="cl-profile-card">'
            '<div class="cl-res-section-title" style="margin-bottom:0.4rem;">Education</div>'
            '<ul style="margin:0;padding-left:1.1rem;font-size:0.86rem;color:#374151;">'
            f"{edu_items}</ul></div>",
            unsafe_allow_html=True,
        )

        # Work Experience vs Internships cleanly separated
        ft_entries = [e for e in ext_model.experience.entries if e.kind != "internship"]
        ft_line = (
            f"{round((ext_model.experience.full_time_months or 0) / 12.0, 1)} year(s) verified"
            if (ext_model.experience.full_time_months or 0) > 0
            else "No full-time work history listed (expected for students/freshers)"
        )
        ft_bullets = "".join(
            f"<li>{esc(e.title)} ({esc(e.period_text)}, {e.months} mo)</li>"
            for e in ft_entries[:3]
        )
        st.markdown(
            '<div class="cl-profile-card">'
            '<div class="cl-res-section-title" style="margin-bottom:0.35rem;">Work Experience</div>'
            f'<div style="font-size:0.86rem;font-weight:700;color:#4f25cd;">{esc(ft_line)}</div>'
            + (
                '<ul style="margin:0.3rem 0 0 0;padding-left:1.1rem;font-size:0.82rem;">'
                f"{ft_bullets}</ul>"
                if ft_bullets
                else ""
            )
            + "</div>",
            unsafe_allow_html=True,
        )

    with c2:
        intern_entries = [e for e in ext_model.experience.entries if e.kind == "internship"]
        if ext_model.experience.internship_months:
            intern_head = f"{ext_model.experience.internship_months} month(s) detected"
        elif intern_entries:
            intern_head = f"{len(intern_entries)} internship entry(s) found"
        else:
            intern_head = "None detected yet"
        intern_bullets = "".join(
            f"<li>{esc(e.title)} ({esc(e.period_text)}, {e.months} mo)</li>"
            for e in intern_entries[:3]
        )
        st.markdown(
            '<div class="cl-profile-card">'
            '<div class="cl-res-section-title" style="margin-bottom:0.35rem;">Internships</div>'
            '<div style="font-size:0.86rem;font-weight:700;color:#17143d;">'
            f"{esc(intern_head)}</div>"
            + (
                '<ul style="margin:0.3rem 0 0 0;padding-left:1.1rem;font-size:0.82rem;">'
                f"{intern_bullets}</ul>"
                if intern_bullets
                else ""
            )
            + "</div>",
            unsafe_allow_html=True,
        )

        cert_html = (
            "".join(f"<li>{esc(c)}</li>" for c in ext_model.certifications[:6])
            if ext_model.certifications
            else "<li>None detected yet (optional).</li>"
        )
        st.markdown(
            '<div class="cl-profile-card">'
            '<div class="cl-res-section-title" style="margin-bottom:0.35rem;">Certifications</div>'
            '<ul style="margin:0;padding-left:1.1rem;font-size:0.84rem;color:#374151;">'
            f"{cert_html}</ul></div>",
            unsafe_allow_html=True,
        )

    # Structured Projects Cards
    st.markdown("#### Your Projects")
    if ext_model.structured_projects:
        p_cols = st.columns(2)
        for idx, sp in enumerate(ext_model.structured_projects[:4]):
            tags = "".join(
                f'<span class="cl-badge cl-badge-ref">{esc(t)}</span> '
                for t in sp.technologies[:5]
            )
            with p_cols[idx % 2]:
                st.markdown(
                    '<div class="cl-profile-card">'
                    '<div style="font-weight:800;color:#17143d;font-size:0.9rem;">'
                    f"{esc(sp.title)}</div>"
                    + (
                        f'<div style="font-size:0.75rem;color:#6d28d9;font-weight:700;">'
                        f"{esc(sp.period_text)}</div>"
                        if sp.period_text
                        else ""
                    )
                    + (f'<div style="margin:0.35rem 0;">{tags}</div>' if tags else "")
                    + (
                        f'<div style="font-size:0.82rem;color:#4b5563;">{esc(sp.summary)}</div>'
                        if sp.summary
                        else ""
                    )
                    + "</div>",
                    unsafe_allow_html=True,
                )
    else:
        st.info("No separate project titles detected — check Improve Resume tab for project tips.")

    # Quick profile correction control
    with st.expander("Profile accuracy check: Set your experience level or fix target settings"):
        lvl_opts = ["student", "fresher", "experienced"]
        cur_lvl = str(career_profile.get("experience_level") or "fresher")
        if cur_lvl not in lvl_opts:
            cur_lvl = "fresher"
        new_lvl = st.selectbox(
            "Current stage",
            options=lvl_opts,
            index=lvl_opts.index(cur_lvl),
            format_func=lambda x: {
                "student": "College Student (currently studying)",
                "fresher": "Fresher / Recent Graduate (0–1 yr)",
                "experienced": "Experienced Professional",
            }[x],
            key="cl_res_stage_select",
        )
        if st.button("Save Stage Setting", key="cl_res_save_stage_btn"):
            upsert_user_career_profile(
                get_db_target(settings),
                actor=user,
                target_user_id=user.id,
                target_category_name=career_profile.get("target_category_name"),
                preferred_city=str(career_profile.get("preferred_city") or "Bengaluru"),
                remote_preference=str(career_profile.get("remote_preference") or "hybrid"),
                experience_level=new_lvl,
                weekly_study_hours=int(career_profile.get("weekly_study_hours") or 10),
                self_assessed_skills=list(career_profile.get("self_assessed_skills") or []),
                career_goal_note=career_profile.get("career_goal_note"),
            )
            st.success("Updated your experience stage so fairness rules fit your profile.")
            st.rerun()


def _render_skills_tab(
    *,
    settings: Any,
    user: Any,
    resume_id: int,
    ext: dict[str, Any],
    ext_model: ResumeExtractionResult,
    vocabulary_loader: Callable[[], tuple[SkillMatchRule, ...]],
    skill_option_labels: Sequence[str],
) -> None:
    """Tab 2: Searchable categorized skills manager with evidence & skill confirmation."""
    st.markdown("### Manage & Confirm Your Skills")
    st.caption(
        "Automatically detected skills appear in lavender; user-confirmed skills show a "
        "green check. Confirming updates your Career Matches and Skill Gap scores immediately."
    )

    stored_skills: list[dict[str, Any]] = list(ext.get("extracted_skills") or [])
    c_search, c_cat = st.columns([1.4, 1.0])
    with c_search:
        query = st.text_input(
            "Search detected skills",
            placeholder="e.g., Python, SQL, React...",
            key="cl_skill_search_input",
        ).strip().casefold()
    with c_cat:
        selected_cat = st.selectbox(
            "Filter by category",
            options=["All Categories", *RESUME_SKILL_CATEGORIES],
            key="cl_skill_category_filter",
        )

    grouped: dict[str, list[dict[str, Any]]] = {cat: [] for cat in RESUME_SKILL_CATEGORIES}
    for item in stored_skills:
        disp = str(item.get("display_name") or item.get("canonical_label") or "").strip()
        canon = str(item.get("canonical_label") or disp).strip()
        stype = str(item.get("skill_type") or "")
        cat = classify_resume_skill_category(disp, canon, stype)
        if selected_cat != "All Categories" and cat != selected_cat:
            continue
        if query and query not in disp.casefold() and query not in canon.casefold():
            continue
        grouped.setdefault(cat, []).append(item)

    shown_any = False
    cols = st.columns(2)
    col_i = 0
    for cat in RESUME_SKILL_CATEGORIES:
        cat_items = grouped.get(cat, [])
        if not cat_items:
            continue
        shown_any = True
        pills_html = "".join(
            f'<span class="cl-skill-pill '
            f'{"is-confirmed" if it.get("match_type") == "user_confirmed" else ""}">'
            + ("&#10003; " if it.get("match_type") == "user_confirmed" else "")
            + f"{esc(it.get('display_name') or it.get('canonical_label'))}</span>"
            for it in cat_items
        )
        with cols[col_i % 2]:
            st.markdown(
                '<div class="cl-res-section-card">'
                f'<div class="cl-res-section-title" style="margin-bottom:0.5rem;">'
                f"{esc(cat)} ({len(cat_items)})</div>"
                f'<div class="cl-skill-cloud">{pills_html}</div>'
                "</div>",
                unsafe_allow_html=True,
            )
        col_i += 1

    if not shown_any:
        st.info("No detected skills match your current search/category filter.")

    with st.expander("See where these skills came from (Original Resume Evidence)"):
        if not ext_model.skills:
            st.caption("No automatic matches recorded yet.")
        else:
            for sk in ext_model.skills:
                status = (
                    "User Confirmed"
                    if sk.match_type == "user_confirmed"
                    else f"Auto ({sk.confidence} confidence)"
                )
                terms = ", ".join(sk.matched_terms) if sk.matched_terms else sk.display_name
                st.markdown(
                    f"- **{sk.display_name}** ({status} · Section: `{sk.section}` · "
                    f"Matched: `{terms}`)\n  > {sk.evidence_snippet}"
                )

    st.divider()
    st.markdown("#### Edit, Add, or Confirm Your Skill List")
    cur_labels = [
        str(item.get("display_name") or item.get("canonical_label"))
        for item in stored_skills
    ]
    all_options = sorted(set(cur_labels) | set(skill_option_labels))
    selected_labels = st.multiselect(
        "Keep or add standard skills (uncheck any false positive to remove it)",
        options=all_options,
        default=cur_labels,
        key=f"cl_resume_skill_edit_{resume_id}",
    )
    custom_raw = st.text_input(
        "Add any additional skills missing from the list (comma-separated)",
        placeholder="e.g., FastAPI, Redis, Tailwind CSS",
        key=f"cl_resume_custom_skill_{resume_id}",
    )

    if st.button(
        "Confirm Skills & Update Career Matches",
        type="primary",
        key="cl_confirm_skills_btn",
    ):
        vocabulary = vocabulary_loader()
        vocab_by_low: dict[str, SkillMatchRule] = {}
        for r in vocabulary:
            vocab_by_low.setdefault(r.display_name.casefold(), r)
            vocab_by_low.setdefault(r.canonical_label.casefold(), r)
        existing_by_disp = {
            str(item.get("display_name") or item.get("canonical_label")).casefold(): item
            for item in stored_skills
        }
        final_names = list(selected_labels)
        if custom_raw.strip():
            for tok in custom_raw.split(","):
                clean = " ".join(tok.strip().split())
                if clean and clean.casefold() not in {x.casefold() for x in final_names}:
                    final_names.append(clean)

        updated_payload: list[dict[str, Any]] = []
        for label in final_names:
            low = label.casefold()
            if low in existing_by_disp:
                entry = dict(existing_by_disp[low])
                entry["match_type"] = "user_confirmed"
                entry["confidence"] = "high"
                if low in vocab_by_low and not entry.get("skill_code"):
                    entry["skill_code"] = vocab_by_low[low].skill_code
                    entry["canonical_label"] = vocab_by_low[low].canonical_label
                    entry["skill_type"] = vocab_by_low[low].skill_type
                updated_payload.append(entry)
            elif low in vocab_by_low:
                rule = vocab_by_low[low]
                updated_payload.append(
                    {
                        "skill_code": rule.skill_code,
                        "canonical_label": rule.canonical_label,
                        "display_name": rule.display_name,
                        "skill_type": rule.skill_type,
                        "match_type": "user_confirmed",
                        "confidence": "high",
                        "section": "user_review",
                        "matched_terms": [rule.display_name],
                        "evidence_snippet": "Confirmed by user on My Skills",
                    }
                )
            else:
                updated_payload.append(
                    {
                        "canonical_label": label,
                        "display_name": label,
                        "skill_type": "skill",
                        "match_type": "user_confirmed",
                        "confidence": "high",
                        "section": "user_review",
                        "matched_terms": [label],
                        "evidence_snippet": "Added & confirmed by user",
                    }
                )

        update_resume_extracted_skills(
            get_db_target(settings),
            actor=user,
            resume_id=resume_id,
            confirmed_skills=updated_payload,
        )
        matcher = get_career_matcher_cached(db_target_cache_key(settings), "active")
        recalculate_recommendations_for_resume(
            get_db_target(settings),
            actor=user,
            resume_id=resume_id,
            matcher=matcher,
            vocabulary=vocabulary,
        )
        set_flash_message(
            f"Saved {len(updated_payload)} confirmed skill(s) and updated your career matches!"
        )
        st.rerun()


def _render_improve_tab(
    *,
    settings: Any,
    user: Any,
    resume_id: int,
    resume_text: str,
    ext_model: ResumeExtractionResult,
    report: Any,
    recs: list[dict[str, Any]],
    vocabulary_loader: Callable[[], tuple[SkillMatchRule, ...]],
) -> None:
    """Tab 3: Checklist, prioritized improvement cards, optional AI rewrite, and JD checker."""
    st.markdown("### Resume Verification Checklist")
    st.caption(
        "Students and freshers are evaluated fairly — lacking full-time employment is marked "
        "Optional when you showcase projects or coursework."
    )
    for chk in report.checklist:
        badge_cls = {
            "Complete": "cl-chk-complete",
            "Needs improvement": "cl-chk-needs",
            "Could not verify": "cl-chk-verify",
            "Optional": "cl-chk-optional",
        }.get(chk.status, "cl-chk-optional")
        st.markdown(
            '<div class="cl-chk-row">'
            "<div>"
            f'<div style="font-weight:800;color:#17143d;font-size:0.9rem;">{esc(chk.label)}</div>'
            f'<div style="font-size:0.8rem;color:#6b7280;">{esc(chk.detail)}</div>'
            "</div>"
            f'<span class="cl-chk-badge {badge_cls}">{esc(chk.status)}</span>'
            "</div>",
            unsafe_allow_html=True,
        )

    st.markdown("### Suggested Improvements")
    prio_filter = st.radio(
        "Filter improvements by priority",
        options=["All", "High", "Medium", "Optional"],
        horizontal=True,
        key="cl_imp_prio_filter",
    )
    filtered_items = [
        it for it in report.items if prio_filter == "All" or it.priority == prio_filter
    ]
    if not filtered_items:
        st.success("No improvements needed for this filter — great structure!")
    else:
        for it in filtered_items:
            with st.expander(f"[{it.priority}] {it.title}", expanded=(it.priority == "High")):
                st.markdown(f"**What is missing:** {it.what_is_missing}")
                st.markdown(f"**Why it matters:** {it.why_it_matters}")
                st.markdown(f"**How to improve:** {it.how_to_improve}")
                b_col, a_col = st.columns(2)
                with b_col:
                    st.caption("Before (Weak / Vague)")
                    st.info(it.example_before)
                with a_col:
                    st.caption("After (Clear & Structured)")
                    st.success(it.example_after)

    # Optional Consented AI Bullet / Summary Rewriter
    st.divider()
    st.markdown("### Optional AI Writing Helper")
    st.caption(
        "Polish an existing summary or project bullet clearly without adding unverified claims. "
        "External Gemini AI is only called if you enable consent below."
    )
    default_snip = (
        ext_model.structured_projects[0].summary
        if (ext_model.structured_projects and ext_model.structured_projects[0].summary)
        else "Built a Python web project with database storage and user authentication."
    )
    draft_box_key = f"cl_ai_rewrite_draft_{resume_id}"
    if draft_box_key not in st.session_state:
        st.session_state[draft_box_key] = default_snip

    snippet_in = st.text_area(
        "Paste a summary or project bullet from your resume",
        key=draft_box_key,
        height=90,
    )
    consent_ai = st.checkbox(
        "Allow CareerLens AI to send ONLY this bullet & skill list to Gemini AI (no name/email)",
        value=False,
        key="cl_res_ai_consent",
    )
    target_role_name = str(recs[0]["occupation_title"]) if recs else None
    skill_list = [s.display_name for s in ext_model.skills[:10]]
    res_key = f"cl_ai_rewrite_result_{resume_id}"

    if st.button("Polish This Statement", key="cl_res_rewrite_btn"):
        if not snippet_in.strip():
            st.warning("Enter a short bullet or summary sentence first.")
        else:
            reply = generate_ai_resume_rewrite(
                settings=settings,
                consent_external_ai=consent_ai,
                snippet=snippet_in,
                target_role=target_role_name,
                skills=skill_list,
                db_path=get_db_target(settings),
            )
            st.session_state[res_key] = {
                "provider": reply.provider_label,
                "text": reply.reply_text,
            }

    if rewrite_out := st.session_state.get(res_key):
        st.caption(f"Source: {rewrite_out['provider']}")
        st.code(rewrite_out["text"], language=None)
        acc_c, dis_c = st.columns(2)
        with acc_c:
            if st.button("Accept into Editor", key="cl_ai_accept_btn", use_container_width=True):
                st.session_state[draft_box_key] = rewrite_out["text"]
                st.session_state.pop(res_key, None)
                st.rerun()
        with dis_c:
            if st.button("Dismiss", key="cl_ai_dismiss_btn", use_container_width=True):
                st.session_state.pop(res_key, None)
                st.rerun()

    # Optional Secondary Job Description Check
    st.divider()
    with st.expander("Check Against a Job Description (Optional)", expanded=False):
        st.info(
            "This optional tool directly compares your resume against one job description you "
            "paste. It stays separate from CareerLens ESCO career matching. Never fabricate "
            "skills you do not know."
        )
        jd_text = st.text_area(
            "Paste target job description here",
            placeholder="Paste required skills, responsibilities, or qualifications...",
            height=130,
            key=f"cl_jd_check_input_{resume_id}",
        )
        if st.button("Compare Against Job Description", key="cl_jd_compare_btn"):
            if count_words(jd_text) < 5:
                st.warning("Please paste at least a short job description (5+ words).")
            else:
                jd_rep = compare_resume_against_job_description(
                    resume_text=resume_text,
                    extraction=ext_model,
                    job_description=jd_text,
                    vocabulary=vocabulary_loader(),
                )
                k1, k2 = st.columns(2)
                k1.metric("JD Skill Overlap", f"{jd_rep.keyword_match_pct:.0f}%")
                k2.metric("JD Skills Detected", len(jd_rep.extracted_jd_skills))
                if jd_rep.matched_skills:
                    st.success(f"Matched in your resume: {', '.join(jd_rep.matched_skills)}")
                if jd_rep.missing_skills:
                    miss_str = ", ".join(jd_rep.missing_skills)
                    st.warning(f"Listed in JD but missing from your resume: {miss_str}")
                for tip in jd_rep.suggestions:
                    st.markdown(f"- {tip}")
                st.caption(jd_rep.disclaimer)


def _render_career_matches_tab(
    *,
    recs: list[dict[str, Any]],
    career_profile: dict[str, Any],
    settings: Any,
    user: Any,
) -> None:
    """Tab 4: Top 3 matched careers with one-click cross-module workflow actions."""
    st.markdown("### Top Career Matches From Your Resume")
    st.caption(
        "Calculated transparently from your confirmed skills, essential ESCO overlap, "
        "and resume text — never a hiring guarantee."
    )
    if not recs:
        st.info("Confirm your skills in 'My Skills' or upload a resume to view ranked careers.")
        return

    for idx, rec in enumerate(recs[:3], start=1):
        occ_id = int(rec["occupation_id"])
        title = str(rec["occupation_title"])
        cat = str(rec.get("category_name") or "Software & IT")
        score = float(rec.get("overall_match_score") or 0.0)
        matched = list(rec.get("matched_skills") or [])
        missing = list(rec.get("missing_essential_skills") or [])

        st.markdown(
            '<div class="cl-res-section-card">'
            '<div class="cl-res-section-head">'
            f'<div class="cl-res-section-title">#{idx} &middot; {esc(title)}</div>'
            f'<span class="cl-score-pill">{score:.0f}% Alignment</span>'
            "</div>"
            f'<div style="font-size:0.84rem;color:#4b5563;margin-bottom:0.45rem;">'
            f"Track: <strong>{esc(cat)}</strong> &middot; "
            f"{len(matched)} matched skill(s) &middot; {len(missing)} key gap(s)</div>"
            + (
                f'<div style="font-size:0.8rem;color:#6d28d9;">Next skills to strengthen: '
                f"{esc(', '.join(missing[:4]))}</div>"
                if missing
                else '<div style="font-size:0.8rem;color:#047857;">'
                "Strong coverage of essential role skills!</div>"
            )
            + "</div>",
            unsafe_allow_html=True,
        )
        b1, b2, b3, b4 = st.columns(4)
        with b1:
            if st.button(
                "Explore",
                key=f"cl_cm_exp_{occ_id}_{idx}",
                use_container_width=True,
            ):
                _navigate_to("recommendations")
        with b2:
            if st.button(
                "Skill Gap",
                key=f"cl_cm_gap_{occ_id}_{idx}",
                use_container_width=True,
            ):
                st.session_state["cl_gap_target_occ"] = occ_id
                _navigate_to("recommendations")
        with b3:
            if st.button(
                "Roadmap",
                key=f"cl_cm_rm_{occ_id}_{idx}",
                use_container_width=True,
            ):
                upsert_user_career_profile(
                    get_db_target(settings),
                    actor=user,
                    target_user_id=user.id,
                    target_category_name=cat,
                    preferred_city=str(career_profile.get("preferred_city") or "Bengaluru"),
                    remote_preference=str(career_profile.get("remote_preference") or "hybrid"),
                    experience_level=str(career_profile.get("experience_level") or "fresher"),
                    weekly_study_hours=int(career_profile.get("weekly_study_hours") or 10),
                    self_assessed_skills=list(career_profile.get("self_assessed_skills") or []),
                    career_goal_note=f"Target role: {title}",
                )
                _navigate_to("roadmap")
        with b4:
            if st.button(
                "Ask Coach",
                key=f"cl_cm_ai_{occ_id}_{idx}",
                use_container_width=True,
            ):
                _navigate_to("coach")


def _render_advanced_analysis_expander(
    *,
    detail: dict[str, Any] | None,
    resume_text: str,
    ext: dict[str, Any],
    ext_model: ResumeExtractionResult,
) -> None:
    """Collapsed Advanced Analysis drawer preserving full taxonomy & NLP research data."""
    with st.expander("Advanced Analysis (Detailed View)", expanded=False):
        canonical_words = (
            int(detail.get("word_count") or 0)
            if detail and detail.get("word_count") is not None
            else count_words(resume_text)
        )
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Extracted Words", canonical_words)
        m2.metric("Skills Matched", len(ext_model.skills))
        m3.metric("Confidence", str(ext.get("overall_confidence") or "none").title())
        m4.metric("Experience Signal", _format_experience_label(ext, ext_model))

        st.caption(
            f"Extractor Version: `{ext_model.extractor_version}` · "
            f"Sections Detected: `{', '.join(ext_model.sections_detected) or 'body'}` · "
            "Data Source: ESCO v1.2.1 India IT Taxonomy + Local SQLite Persistence"
        )
        if ext_model.skills:
            rows = [
                {
                    "Skill Display": sk.display_name,
                    "ESCO Canonical Label": sk.canonical_label,
                    "Skill Code": sk.skill_code,
                    "Match Basis": sk.match_type,
                    "Confidence": sk.confidence,
                    "Section": sk.section,
                    "Matched Text": ", ".join(sk.matched_terms) or sk.display_name,
                }
                for sk in ext_model.skills
            ]
            st.dataframe(rows, use_container_width=True, hide_index=True)

        if ext_model.experience.uncertain_snippets:
            st.caption("Ignored ambiguous or non-job date lines:")
            for snip in ext_model.experience.uncertain_snippets:
                st.markdown(f"- `{snip}`")


def _on_resume_history_change() -> None:
    """Sync active resume ID immediately before rerender when history selector changes."""
    chosen = st.session_state.get("cl_resume_history_select")
    if chosen is not None:
        st.session_state[SESSION_SELECTED_RESUME_ID] = int(chosen)
        st.session_state["cl_resume_replace_mode"] = False


def render_resume_page() -> None:
    """Render the simplified, student-friendly Resume & Skills Intelligence workspace."""
    settings = get_runtime_settings()
    user = require_page_access(get_db_target(settings), resource="resume_view")
    if user is None:
        return

    # Paint static heading & skeleton immediately before DB reads.
    st.markdown(
        '<div style="display:flex;align-items:flex-start;gap:0.85rem;margin-bottom:0.25rem;">'
        '<div style="width:42px;height:42px;border-radius:12px;background:#efeaff;color:#6d28d9;'
        f'display:flex;align-items:center;justify-content:center;flex-shrink:0;">{_ICON_DOC_SVG}</div>'
        '<div><h1 class="cl-hero-title" style="margin:0;padding:0;font-size:1.75rem;'
        'line-height:1.18;">Resume & Skills</h1>'
        '<div style="font-size:0.95rem;color:#5b5978;margin-top:0.15rem;">'
        "Upload your resume, understand your skills, and improve it for better career "
        "opportunities.</div></div></div>",
        unsafe_allow_html=True,
    )
    resume_loading_slot = st.empty()
    resume_loading_slot.markdown(build_skeleton_cards_html(3), unsafe_allow_html=True)

    raw_pref = st.session_state.get(SESSION_SELECTED_RESUME_ID)
    preferred_rid = (
        raw_pref
        if (not isinstance(raw_pref, bool) and isinstance(raw_pref, int) and raw_pref > 0)
        else None
    )
    workspace = load_user_workspace_bundle(
        get_db_target(settings),
        actor=user,
        target_user_id=user.id,
        include_profile=True,
        include_resumes=True,
        include_resume_bundle=True,
        preferred_resume_id=preferred_rid,
        only_successful_resume=False,
        include_resume_text=True,
        include_resume_extraction=True,
        include_resume_recommendations=True,
        include_notifications=(user.role != "admin"),
    )
    if user.role != "admin":
        set_request_scoped_notifications(get_db_target(settings), user, workspace["notifications"])
    resumes = workspace["resumes"]
    career_profile = workspace["profile"]
    db_str = db_target_cache_key(settings)
    version_key = active_dataset_version_tag(load_active_dataset_cached(db_str))
    _vocab_memo: dict[str, tuple[SkillMatchRule, ...]] = {}

    def _load_vocabulary() -> tuple[SkillMatchRule, ...]:
        if "rules" not in _vocab_memo:
            _vocab_memo["rules"] = get_skill_vocabulary_cached(db_str, version_key)
        return _vocab_memo["rules"]

    selected_id = workspace["selected_resume_id"]
    if selected_id is not None:
        st.session_state[SESSION_SELECTED_RESUME_ID] = selected_id
    elif SESSION_SELECTED_RESUME_ID in st.session_state:
        st.session_state.pop(SESSION_SELECTED_RESUME_ID, None)

    selected_meta = next((r for r in resumes if int(r["id"]) == selected_id), None)
    selected_ok = (
        selected_meta is not None and selected_meta.get("extraction_status") == "success"
    )
    if selected_id is not None:
        resume_bundle = workspace["resume_bundle"]
        recs_preview = resume_bundle["recommendations"]
        ext_preview = resume_bundle["extraction"] if selected_ok else None
        text_preview = (resume_bundle["resume_text"] or "") if selected_ok else ""
    else:
        recs_preview = []
        ext_preview = None
        text_preview = ""
    has_confirmed_skill = bool(
        ext_preview
        and any(
            s.get("match_type") == "user_confirmed"
            for s in ext_preview.get("extracted_skills", [])
        )
    )

    resume_loading_slot.empty()
    if flash := consume_flash_message():
        st.success(flash)
    st.markdown(
        _build_journey_html(
            has_resume=bool(selected_ok),
            has_confirmed=has_confirmed_skill,
            has_recs=bool(recs_preview),
        ),
        unsafe_allow_html=True,
    )

    replace_open = bool(st.session_state.get("cl_resume_replace_mode", False))
    show_upload_box = (not resumes) or replace_open or (not selected_ok)

    def _render_file_strip_and_history() -> None:
        """Render active file bar and compact history management."""
        if selected_meta is not None and not replace_open:
            f_col, b_col = st.columns([3.3, 1.15], vertical_alignment="center")
            ext_badge = str(selected_meta.get("file_ext") or "pdf").upper().lstrip(".")
            size_txt = _format_file_size(selected_meta.get("file_size_bytes"))
            date_txt = _format_uploaded_label(selected_meta.get("uploaded_at"))
            with f_col:
                st.markdown(
                    '<div class="cl-res-file-strip">'
                    f'<div class="cl-res-pdf-badge">{esc(ext_badge)}</div>'
                    '<div class="cl-res-file-meta">'
                    f'<div class="cl-res-file-name">{esc(selected_meta["original_filename"])}</div>'
                    f'<div class="cl-res-file-sub">{esc(ext_badge)} &middot; {esc(size_txt)} '
                    f'&middot; {esc(date_txt)} <span class="cl-res-ok-dot">&#10003;</span></div>'
                    "</div></div>",
                    unsafe_allow_html=True,
                )
            with b_col:
                if st.button(
                    "Replace Resume", key="cl_replace_resume_btn", use_container_width=True
                ):
                    st.session_state["cl_resume_replace_mode"] = True
                    st.rerun()

        if show_upload_box:
            card_uri = load_asset_data_uri(str(_RESUME_3D_CARD_PATH))
            illu_img = (
                f'<img class="cl-res-card-illu" src="{card_uri}" alt="" />' if card_uri else ""
            )
            st.markdown(
                '<div class="cl-res-upload-hero">'
                "<div>"
                '<div style="font-size:1.1rem;font-weight:800;color:#17143d;">'
                "Upload Your Resume</div>"
                '<div style="font-size:0.88rem;color:#4b5563;margin-top:0.25rem;">'
                "Drag and drop your PDF or TXT resume below (max 5 MB). Scanned image-only PDFs "
                "are flagged honestly without guessing."
                "</div></div>"
                + illu_img
                + "</div>",
                unsafe_allow_html=True,
            )
            uploaded_file = st.file_uploader(
                "Choose a PDF or TXT resume file",
                type=["pdf", "txt"],
                accept_multiple_files=False,
                key="cl_resume_uploader",
            )
            u_col1, u_col2 = st.columns([1.4, 3.0])
            with u_col1:
                analyze_clicked = st.button(
                    "Analyze Resume",
                    type="primary",
                    key="cl_analyze_resume_btn",
                    use_container_width=True,
                )
            with u_col2:
                if replace_open and st.button("Cancel Replace", key="cl_cancel_replace_btn"):
                    st.session_state["cl_resume_replace_mode"] = False
                    st.rerun()

            if analyze_clicked:
                if uploaded_file is None:
                    st.warning("Please select a `.pdf` or `.txt` file first.")
                else:
                    try:
                        with wifi_loading_overlay():
                            matcher = get_career_matcher_cached(db_target_cache_key(settings), "active")
                            result = process_and_store_resume(
                                get_db_target(settings),
                                settings.uploads_dir,
                                actor=user,
                                filename=uploaded_file.name,
                                content=uploaded_file.getvalue(),
                                matcher=matcher,
                                vocabulary=_load_vocabulary(),
                            )
                        st.session_state[SESSION_SELECTED_RESUME_ID] = result.resume_id
                        st.session_state["cl_resume_replace_mode"] = False
                        if result.extraction_status == "success":
                            sk_n = len(result.extraction.skills) if result.extraction else 0
                            set_flash_message(
                                f"Analyzed {result.original_filename} · {result.word_count} "
                                f"words · {sk_n} skills detected."
                            )
                            st.rerun()
                        else:
                            st.warning(
                                result.error_message or "Resume could not be parsed cleanly."
                            )
                    except Exception as exc:
                        st.error(f"Upload failed safely: {exc}")

        if resumes:
            with st.expander("Uploaded Resume History & File Management", expanded=not selected_ok):
                labels = {
                    int(r["id"]): (
                        f"{r['original_filename']} ({str(r.get('extraction_status') or 'unknown').upper()} · "
                        f"{_format_uploaded_date(r.get('uploaded_at'))})"
                    )
                    for r in resumes
                }
                h_col, dl_col, d_col = st.columns([3.0, 1.1, 1.0])
                with h_col:
                    chosen_id = st.selectbox(
                        "Active Resume",
                        options=list(labels.keys()),
                        index=list(labels.keys()).index(int(selected_id)),
                        format_func=lambda rid: labels[rid],
                        key="cl_resume_history_select",
                        on_change=_on_resume_history_change,
                    )
                with dl_col:
                    st.write("")
                    if st.button(
                        "Prepare Download",
                        key="cl_prepare_resume_dl_btn",
                        use_container_width=True,
                    ):
                        try:
                            dl_payload = download_user_resume(
                                get_db_target(settings),
                                actor=user,
                                resume_id=int(chosen_id),
                                uploads_dir=settings.uploads_dir,
                            )
                            st.session_state["cl_resume_dl_cache"] = {
                                "owner_id": int(user.id),
                                "resume_id": int(chosen_id),
                                **dl_payload,
                            }
                        except Exception as exc:
                            st.session_state.pop("cl_resume_dl_cache", None)
                            st.error(f"Download unavailable: {exc}")
                with d_col:
                    st.write("")
                    if st.button(
                        "Delete Resume", key="cl_delete_resume_btn", use_container_width=True
                    ):
                        delete_user_resume(
                            get_db_target(settings),
                            actor=user,
                            resume_id=int(chosen_id),
                            uploads_dir=settings.uploads_dir,
                        )
                        st.session_state.pop(SESSION_SELECTED_RESUME_ID, None)
                        st.session_state.pop("cl_resume_dl_cache", None)
                        set_flash_message("Deleted resume record and uploaded file.")
                        st.rerun()

                cached_dl = st.session_state.get("cl_resume_dl_cache")
                if (
                    isinstance(cached_dl, dict)
                    and cached_dl.get("owner_id") == int(user.id)
                    and cached_dl.get("resume_id") == int(chosen_id)
                ):
                    st.download_button(
                        f"Download {cached_dl['filename']}",
                        data=cached_dl["content"],
                        file_name=str(cached_dl["filename"]),
                        mime=str(cached_dl["mime_type"]),
                        key=f"cl_resume_dl_file_{chosen_id}",
                    )

    if selected_meta is None:
        _render_file_strip_and_history()
        st.info("Upload a resume above to unlock your personalized Resume Intelligence workspace.")
        return

    # Scanned / Failed PDF Warning Path (preserved verbatim)
    if selected_meta.get("extraction_status") != "success":
        _render_file_strip_and_history()
        warnings = selected_meta.get("extraction_warnings") or []
        msg = " ".join(warnings) if warnings else "No extractable text found."
        st.warning(
            f"{selected_meta['original_filename']} appears to be an image-only / scanned resume "
            f"without selectable text (OCR is disabled): {msg}"
        )
        return

    resume_text = text_preview
    ext = ext_preview
    if ext is None:
        _render_file_strip_and_history()
        st.warning("No structured analysis record found for this resume.")
        return

    ext_model = _rebuild_extraction_model(ext, resume_text=resume_text)
    top_rec = recs_preview[0] if recs_preview else None
    report = analyze_resume_improvements(
        resume_text=resume_text,
        extraction=ext_model,
        target_rec=top_rec,
        experience_level=str(career_profile.get("experience_level") or "fresher"),
    )

    # Asymmetric Reference Split (Left: File bar + 4 Tabs + Advanced | Right: Preview + Explore CTA)
    left_col, right_col = st.columns([1.68, 1.0], gap="large")

    with left_col:
        _render_file_strip_and_history()
        active_res_tab = render_lazy_tabs(
            ["Resume Overview", "My Skills", "Improve Resume", "Career Matches"],
            key="cl_resume_active_tab",
            label="Resume sections",
        )
        if active_res_tab == "Resume Overview":
            _render_overview_tab(
                resume_text=resume_text,
                ext=ext,
                ext_model=ext_model,
                report=report,
                recs=recs_preview,
                career_profile=career_profile,
                settings=settings,
                user=user,
            )
        elif active_res_tab == "My Skills":
            from careerlens.nlp.skill_extractor import _SAFE_STEM_LABELS

            ref_skill_rows = load_active_skills_cached(db_str, version_key, limit=1500)
            option_labels: list[str] = []
            for s_row in ref_skill_rows:
                pref = " ".join(str(s_row.get("preferred_label") or "").split())
                if not pref:
                    continue
                if pref.casefold() in _SAFE_STEM_LABELS:
                    pref = re.sub(r"\s*\([^)]*\)$", "", pref).strip()
                option_labels.append(pref)
            _render_skills_tab(
                settings=settings,
                user=user,
                resume_id=int(selected_meta["id"]),
                ext=ext,
                ext_model=ext_model,
                vocabulary_loader=_load_vocabulary,
                skill_option_labels=option_labels,
            )
        elif active_res_tab == "Improve Resume":
            _render_improve_tab(
                settings=settings,
                user=user,
                resume_id=int(selected_meta["id"]),
                resume_text=resume_text,
                ext_model=ext_model,
                report=report,
                recs=recs_preview,
                vocabulary_loader=_load_vocabulary,
            )
        elif active_res_tab == "Career Matches":
            _render_career_matches_tab(
                recs=recs_preview,
                career_profile=career_profile,
                settings=settings,
                user=user,
            )

        _render_advanced_analysis_expander(
            detail=selected_meta,
            resume_text=resume_text,
            ext=ext,
            ext_model=ext_model,
        )

    with right_col:
        st.markdown(
            '<div class="cl-preview-shell">'
            '<div style="display:flex;align-items:center;justify-content:space-between;">'
            '<div style="font-size:1.05rem;font-weight:800;color:#17143d;">Resume Preview</div>'
            f'<span style="font-size:0.78rem;color:#6d28d9;font-weight:700;">'
            f"{report.word_count} words</span></div>"
            + _build_resume_preview_card_html(resume_text, ext_model)
            + "</div>",
            unsafe_allow_html=True,
        )
        with st.expander("View Extracted Raw Text"):
            st.text_area(
                "Parsed Document Text",
                value=resume_text,
                height=260,
                disabled=True,
                key="cl_preview_raw_text_box",
            )
        st.write("")
        if st.button(
            "Explore Career Matches →",
            type="primary",
            key="cl_preview_explore_btn",
            use_container_width=True,
        ):
            _navigate_to("recommendations")
