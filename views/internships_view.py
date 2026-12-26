"""Dedicated Stipend-First Paid IT Internship Finder for Indian CS/IT Students."""

from __future__ import annotations

import math
from collections.abc import Sequence
from html import escape as esc
from typing import Any

import pandas as pd
import streamlit as st

from careerlens.constants import INDIAN_IT_HUBS
from careerlens.db.repositories import (
    list_job_applications,
    list_saved_jobs,
    remove_saved_job,
    update_job_application_status,
)
from careerlens.providers.base import JobSearchQuery, NormalizedVacancy, is_valid_http_url
from careerlens.providers.companies import (
    ALL_EMPLOYERS_COMBINED,
    GOVERNMENT_INTERNSHIP_PORTALS,
    STUDENT_PLATFORM_PORTALS,
    build_company_logo_badge,
)
from careerlens.providers.internship_intelligence import (
    IT_INTERNSHIP_DOMAINS,
    check_student_eligibility,
    matches_internship_domain,
)
from careerlens.providers.job_matcher import (
    VacancyMatchInput,
    VacancyRecommendation,
    rank_vacancies_for_candidate,
)
from careerlens.providers.manager import (
    JobSearchManager,
    JobSearchOutcome,
    load_internship_pool_and_metrics,
    prune_expired_vacancies,
)
from careerlens.security.auth import AuthenticatedUser
from careerlens.ui.components import (
    build_skeleton_cards_html,
    render_hero,
    render_lazy_tabs,
    wifi_loading_overlay,
)
from careerlens.ui.runtime import get_db_target, get_runtime_settings, require_page_access
from views.jobs_view import (
    _build_candidate_match_context,
    _render_vacancy_action_card,
)

_SESSION_LAST_INTERN_OUTCOME = "_cl_last_internship_search_outcome"
_SESSION_INTERN_AUTO_BOOTED = "_cl_intern_auto_hydrated"

_DEGREE_OPTIONS: tuple[str, ...] = (
    "All Degrees",
    "B.Tech",
    "B.E.",
    "M.Tech",
    "BCA",
    "MCA",
    "B.Sc IT",
    "M.Sc IT",
)

_BATCH_OPTIONS: tuple[str, ...] = (
    "All Batches",
    "2026",
    "2027",
    "2028",
    "2029",
    "2030",
)

_MIN_STIPEND_LABELS: dict[str, int] = {
    "Any Paid Stipend": 0,
    "INR 10,000+ / month": 10_000,
    "INR 15,000+ / month": 15_000,
    "INR 25,000+ / month": 25_000,
    "INR 50,000+ / month": 50_000,
}

_PRIORITY_COMPANY_SLUGS: frozenset[str] = frozenset(
    {
        "google",
        "microsoft",
        "amazon",
        "aws",
        "meta",
        "nvidia",
        "apple",
        "intuit",
        "atlassian",
        "sap",
        "adobe",
        "ibm",
        "cisco",
        "oracle",
        "arm",
        "intel",
        "amd",
        "salesforce",
        "tcs",
        "infosys",
        "wipro",
        "hcltech",
        "zoho",
        "flipkart",
        "razorpay",
        "phonepe",
        "freshworks",
    }
)


def _is_true_internship_vacancy(vac: NormalizedVacancy) -> bool:
    """Strictly include only genuine entry/internship roles (excluding senior/internal titles)."""
    if vac.experience_tier == "senior" or (
        vac.experience_min_years is not None and vac.experience_min_years >= 2.0
    ):
        return False
    if vac.safety_status in {"blocked_fee_required", "pending_admin_review"}:
        return False
    return vac.employment_type == "internship" or vac.experience_tier == "internship"


def _is_paid_stipend_vacancy(vac: NormalizedVacancy, min_stipend_inr: int = 0) -> bool:
    status = getattr(vac, "compensation_status", "not_disclosed")
    if status not in {"confirmed_paid", "paid_undisclosed"}:
        return False
    if min_stipend_inr > 0:
        monthly = getattr(vac, "stipend_monthly_inr", None)
        return monthly is not None and monthly >= float(min_stipend_inr)
    return True


def _passes_student_filters(
    vac: NormalizedVacancy,
    *,
    domain: str,
    keyword_text: str,
    city_filter: str,
    grad_year: int | None,
    degree: str,
) -> tuple[bool, tuple[str, ...]]:
    if not _is_true_internship_vacancy(vac):
        return False, ()
    if domain != "All" and not matches_internship_domain(vac, domain):
        return False, ()

    if keyword_text.strip():
        kw_tokens = [tok for tok in keyword_text.lower().split() if len(tok) >= 2]
        hay = (
            f"{vac.title} {vac.company_name} {vac.description_snippet} "
            f"{' '.join(vac.required_skills)} {vac.location_raw}"
        ).lower()
        if kw_tokens and not all(tok in hay for tok in kw_tokens):
            return False, ()

    if city_filter == "Remote (India-Eligible)":
        if not (vac.is_remote or vac.work_mode == "remote"):
            return False, ()
    elif city_filter not in {"All India", ""}:
        c_low = city_filter.lower()
        city_hay = f"{vac.city} {vac.location_raw} {' '.join(vac.city_aliases)}".lower()
        if c_low not in city_hay and not (vac.is_remote and "india" in vac.location_raw.lower()):
            return False, ()

    eligible, reasons = check_student_eligibility(
        vac,
        grad_year=grad_year,
        degree="" if degree == "All Degrees" else degree,
    )
    return eligible, reasons


def _run_live_internship_search(
    *,
    settings: Any,
    domain: str,
    keyword_text: str,
    city_filter: str,
    remote_only: bool,
    bypass_cache: bool,
    skills: Sequence[str],
) -> JobSearchOutcome:
    """Query authorized live internship sources cleanly and report provider outcomes."""
    mgr = JobSearchManager(settings)
    base_kw = keyword_text.strip()
    if not base_kw and domain != "All":
        base_kw = domain.split("/")[0].strip()
    if not base_kw:
        base_kw = "intern"
    elif "intern" not in base_kw.lower():
        base_kw = f"{base_kw} intern"

    loc = "" if city_filter in {"All India", "Remote (India-Eligible)", ""} else city_filter
    primary_query = JobSearchQuery(
        keywords=base_kw,
        location=loc,
        page=1,
        results_per_page=25,
        remote_only=remote_only,
        employment_type="internship",
    )
    outcome = mgr.search_jobs(
        get_db_target(settings),
        primary_query,
        provider_mode="internships_india",
        include_remote_supplement=True,
        bypass_cache=bypass_cache,
    )

    # Secondary skill-driven internship pass when primary search returned sparse valid results
    if (
        skills
        and outcome.status not in {"unconfigured_fallback", "provider_error_fallback"}
        and len(outcome.vacancies) < 12
    ):
        top_skill = str(skills[0]).strip()
        skill_kw = f"{top_skill} intern"
        if (
            top_skill
            and top_skill.lower() not in {"intern", "internship"}
            and skill_kw.lower() != base_kw.lower()
        ):
            mgr.search_jobs(
                get_db_target(settings),
                primary_query.model_copy(update={"keywords": skill_kw}),
                provider_mode="internships_india",
                include_remote_supplement=True,
                bypass_cache=False,
            )
    return outcome


def _render_paginated_internship_list(
    ranked_items: Sequence[VacancyRecommendation],
    *,
    section_key: str,
    db_path: Any,
    user: AuthenticatedUser,
    candidate_skills: Sequence[str],
    page_size: int = 10,
) -> None:
    total = len(ranked_items)
    if total == 0:
        return
    total_pages = max(1, math.ceil(total / page_size))
    state_key = f"_cl_intern_page_{section_key}"
    current_page = int(st.session_state.get(state_key, 1))
    current_page = max(1, min(current_page, total_pages))

    start = (current_page - 1) * page_size
    end = min(total, start + page_size)
    st.caption(
        f"Showing {start + 1}-{end} of {total} verified internship(s) · "
        f"Page {current_page} of {total_pages}"
    )

    for idx, rec in enumerate(ranked_items[start:end], start=start):
        _render_vacancy_action_card(
            rec.vacancy,
            matched_skills=rec.matched_skills,
            missing_skills=rec.missing_required_skills or rec.missing_preferred_skills,
            freshness_label="ACTIVE INTERNSHIP",
            match_score=rec.match_score,
            eligibility_status=rec.eligibility_status,
            eligibility_reasons=rec.eligibility_reasons,
            score_breakdown=rec.score_breakdown,
            explanation_summary=rec.explanation_summary,
            db_path=db_path,
            user=user,
            candidate_skills=candidate_skills,
            key_prefix=f"intern_{section_key}",
            idx=idx,
        )

    if total_pages > 1:
        p1, p2, p3 = st.columns([1, 2, 1])
        with p1:
            if st.button("Previous Page", key=f"{section_key}_prev", disabled=(current_page <= 1)):
                st.session_state[state_key] = current_page - 1
                st.rerun()
        with p3:
            if st.button("Next Page", key=f"{section_key}_next", disabled=(current_page >= total_pages)):
                st.session_state[state_key] = current_page + 1
                st.rerun()


def _render_top_companies_internships_section(
    *,
    all_internships: Sequence[NormalizedVacancy],
    cand_input: VacancyMatchInput,
    reference_skills: Sequence[str],
    db_path: Any,
    user: AuthenticatedUser,
) -> None:
    """Render live internship vacancies from priority tech companies + official portal cards."""
    priority_emps = [
        e for e in ALL_EMPLOYERS_COMBINED if e.slug in _PRIORITY_COMPANY_SLUGS
    ]
    company_ranked = rank_vacancies_for_candidate(
        [
            v
            for v in all_internships
            if any(
                e.company_name.casefold() in v.company_name.casefold()
                or any(a.casefold() in v.company_name.casefold() for a in e.aliases)
                for e in priority_emps
            )
        ],
        cand_input,
        reference_skills=reference_skills,
    )
    if company_ranked:
        st.markdown("#### Retrieved Live Internships from Top Technology Employers")
        _render_paginated_internship_list(
            company_ranked,
            section_key="top_comp",
            db_path=db_path,
            user=user,
            candidate_skills=cand_input.confirmed_skills,
        )
    else:
        st.info(
            "No live internships from the 27 tracked priority employers matched the active filters yet. "
            "Use their official careers portals below or run **Search Paid IT Internships**."
        )

    st.markdown("#### Official Top Technology Company Career Portals")
    st.caption(
        "Direct official student/internship career links for major technology employers. "
        "Where automated retrieval is blocked by portal policies or rate limits, individual "
        "vacancies are not scraped — open the verified portal link directly."
    )
    cols = st.columns(3)
    for idx, emp in enumerate(priority_emps):
        logo_html = build_company_logo_badge(
            emp.company_name, emp.brand_color, slug=emp.slug, size_px=48
        )
        feed_badge = (
            '<span class="cl-badge cl-badge-emerald">Authorized Live Feed</span>'
            if emp.feed_provider
            else '<span class="cl-badge cl-badge-indigo">Official Careers Link Only</span>'
        )
        with cols[idx % 3]:
            st.markdown(
                '<div class="cl-card" style="padding:0.85rem;margin-bottom:0.75rem;">'
                '<div style="display:flex;align-items:center;gap:0.7rem;">'
                f"{logo_html}"
                '<div style="min-width:0;">'
                f'<div style="font-weight:700;font-size:0.96rem;">{esc(emp.company_name)}</div>'
                f'<div style="margin-top:0.2rem;">{feed_badge}</div>'
                "</div></div>"
                f'<div class="cl-kpi-note" style="margin-top:0.5rem;">{esc(emp.integration_note[:140])}</div>'
                f'<div style="margin-top:0.5rem;"><a class="cl-vacancy-link" href="{esc(emp.career_portal_url)}" '
                'target="_blank" rel="noopener noreferrer"><strong>Open Official Internships &nearr;</strong></a></div>'
                "</div>",
                unsafe_allow_html=True,
            )


def _render_government_portals_section() -> None:
    """Display official Indian Government internship portals with honest access limitations."""
    st.info(
        "Official Government & Public Sector Internship Portals: CareerLens AI strictly respects "
        "portal authentication, CAPTCHAs, and `robots.txt` policies. Where automated feeds are "
        "disallowed or scheme cohorts open seasonally, direct verified portal links are shown below."
    )
    cols = st.columns(2)
    for idx, portal in enumerate(GOVERNMENT_INTERNSHIP_PORTALS):
        logo_html = build_company_logo_badge(
            portal.source_name,
            "#5B21B6",
            slug=portal.source_id,
            size_px=48,
        )
        with cols[idx % 2]:
            st.markdown(
                '<div class="cl-card" style="padding:0.95rem;margin-bottom:0.75rem;">'
                '<div style="display:flex;align-items:center;gap:0.7rem;margin-bottom:0.35rem;">'
                f"{logo_html}"
                '<div style="min-width:0;">'
                f'<h4 style="margin:0 0 0.2rem 0;">{esc(portal.source_name)}</h4>'
                f'<span class="cl-badge cl-badge-indigo">{esc(portal.api_access_status)}</span>'
                "</div></div>"
                f'<div class="cl-kpi-note" style="margin-top:0.35rem;"><strong>Coverage:</strong> '
                f"{esc(portal.internship_coverage)} &middot; {esc(portal.india_coverage)}</div>"
                f'<div class="cl-kpi-note"><strong>Stipend Policy:</strong> {esc(portal.compensation_available)}</div>'
                f'<div class="cl-disclaimer" style="margin-top:0.3rem;">{esc(portal.integration_limitation)}</div>'
                f'<div style="margin-top:0.55rem;"><a class="cl-vacancy-link" href="{esc(portal.portal_url)}" '
                'target="_blank" rel="noopener noreferrer"><strong>Visit Official Portal &nearr;</strong></a></div>'
                "</div>",
                unsafe_allow_html=True,
            )


def _render_saved_internships_section(
    *,
    db_path: Any,
    user: AuthenticatedUser,
) -> None:
    """Display user's saved internship items with application status tracker."""
    saved_rows = list_saved_jobs(db_path, actor=user, target_user_id=user.id)
    apps = {
        int(a["saved_job_id"]): a
        for a in list_job_applications(db_path, actor=user, target_user_id=user.id)
        if a.get("saved_job_id")
    }
    intern_rows = [
        r
        for r in saved_rows
        if "intern" in str(r.get("title") or "").lower()
        or "stipend" in str(r.get("salary_text") or "").lower()
        or "/mo" in str(r.get("salary_text") or "").lower()
    ]
    if not intern_rows:
        st.info(
            "No saved internships yet. Click **Save Job** on any paid internship card to bookmark "
            "it and track your application progress here."
        )
        return

    statuses = ["Saved", "Applied", "Shortlisted", "Interviewing", "Offer Received", "Closed"]
    for row in intern_rows:
        sid = int(row["id"])
        app_row = apps.get(sid) or {}
        cur_status = str(app_row.get("application_status") or "Saved")
        if cur_status not in statuses:
            statuses.append(cur_status)
        with st.container(border=True):
            c1, c2, c3 = st.columns([3, 1.3, 0.8], vertical_alignment="center")
            with c1:
                st.markdown(f"**{row.get('title')}** — {row.get('company_name')}")
                st.caption(
                    f"{row.get('location_raw')} · {row.get('salary_text') or 'Stipend info saved'} · "
                    f"Resume Skill Match: {float(row.get('skill_match_pct') or 0):.1f}%"
                )
                rurl = str(row.get("redirect_url") or "")
                if is_valid_http_url(rurl):
                    st.markdown(f"[Open Application Link]({rurl})")
            with c2:
                new_status = st.selectbox(
                    "Status",
                    options=statuses,
                    index=statuses.index(cur_status),
                    key=f"intern_app_st_{sid}",
                    label_visibility="collapsed",
                )
                if new_status != cur_status:
                    update_job_application_status(
                        db_path,
                        actor=user,
                        target_user_id=user.id,
                        saved_job_id=sid,
                        application_status=new_status,
                    )
                    st.rerun()
            with c3:
                if st.button("Remove", key=f"intern_rem_{sid}", use_container_width=True):
                    remove_saved_job(db_path, actor=user, target_user_id=user.id, saved_job_id=sid)
                    st.rerun()


def render_internships_page() -> None:
    """Render the dedicated Stipend-First Paid IT Internship Finder page."""
    settings = get_runtime_settings()
    user = require_page_access(
        get_db_target(settings),
        allowed_roles=("user", "admin"),
        resource="ui:internships",
    )
    if user is None:
        return

    render_hero(
        title="Paid IT Internship Finder",
        subtitle=(
            "Stipend-first, resume-driven discovery of genuine India IT & remote internships "
            "across Unstop, Ashby, Greenhouse, Lever, and official company & government portals — "
            "with zero tolerance for registration or training fee listings."
        ),
        badge_text="Student-Safe · Paid Stipend First",
    )

    intern_slot = st.empty()
    intern_slot.markdown(build_skeleton_cards_html(3), unsafe_allow_html=True)

    # Housekeeping: ensure expired internships never appear as active opportunities
    prune_expired_vacancies(get_db_target(settings))

    cand_input, cand_meta = _build_candidate_match_context(get_db_target(settings), user)
    intern_slot.empty()
    skills = list(cand_meta.get("skills") or [])
    if not skills:
        st.warning(
            "Upload your resume in **Resume & Skills** or confirm skills in your profile so "
            "Internship Finder can rank opportunities accurately against your background."
        )
    else:
        st.caption(
            f"Resume & Profile Context Active: **{len(skills)} confirmed skills** "
            f"({', '.join(skills[:8])}{'...' if len(skills) > 8 else ''}) · "
            f"Projects count toward skill fit; eligibility checks verify batch, degree & CGPA gates."
        )

    # Load cached/database internships + full-table source metrics in one read-only system tx;
    # external provider calls only run on explicit user action.
    raw_pool, src_metrics = load_internship_pool_and_metrics(
        get_db_target(settings),
        employment_type="internship",
        limit=250,
    )
    if not raw_pool and not isinstance(st.session_state.get(_SESSION_LAST_INTERN_OUTCOME), dict):
        st.info(
            "No cached paid IT internships are loaded yet. Click **Search Paid IT Internships** "
            "or **Refresh Live Feeds** below to query live student-safe providers."
        )

    with st.container(border=True):
        f1, f2, f3, f4 = st.columns([1.4, 1.3, 1.1, 1.1])
        with f1:
            sel_domain = st.selectbox(
                "IT Domain Specialization",
                options=["All", *IT_INTERNSHIP_DOMAINS],
                index=0,
                key="cl_if_domain",
            )
        with f2:
            sel_kw = st.text_input(
                "Role / Skill Keywords",
                value="",
                placeholder="e.g., Python, Backend, Data Analyst",
                key="cl_if_kw",
            )
        with f3:
            sel_city = st.selectbox(
                "Location / Work Mode",
                options=["All India", "Remote (India-Eligible)", *INDIAN_IT_HUBS],
                index=0,
                key="cl_if_city",
            )
        with f4:
            sel_stipend_lbl = st.selectbox(
                "Minimum Monthly Stipend",
                options=list(_MIN_STIPEND_LABELS.keys()),
                index=0,
                key="cl_if_stipend",
            )

        is_searching = bool(st.session_state.get("_cl_if_search_pending", False))
        is_refreshing = bool(st.session_state.get("_cl_if_refresh_pending", False))
        is_busy = is_searching or is_refreshing

        b1, b2, b3, b4 = st.columns([1.0, 1.0, 1.1, 1.1], vertical_alignment="bottom")
        with b1:
            sel_batch = st.selectbox(
                "Graduating Batch",
                options=list(_BATCH_OPTIONS),
                index=0,
                key="cl_if_batch",
            )
        with b2:
            sel_degree = st.selectbox(
                "Degree",
                options=list(_DEGREE_OPTIONS),
                index=0,
                key="cl_if_degree",
            )
        with b3:
            st.button(
                "Searching..." if is_searching else "Search Paid IT Internships",
                type="primary",
                use_container_width=True,
                disabled=is_busy,
                on_click=lambda: st.session_state.__setitem__("_cl_if_search_pending", True),
                key="cl_if_search_btn",
            )
        with b4:
            st.button(
                "Refreshing..." if is_refreshing else "Refresh Live Feeds",
                use_container_width=True,
                disabled=is_busy,
                on_click=lambda: st.session_state.__setitem__("_cl_if_refresh_pending", True),
                key="cl_if_refresh_btn",
            )

    if is_searching or is_refreshing:
        with wifi_loading_overlay():
            try:
                if is_refreshing:
                    prune_expired_vacancies(get_db_target(settings), force=True)
                outcome = _run_live_internship_search(
                    settings=settings,
                    domain=sel_domain,
                    keyword_text=sel_kw,
                    city_filter=sel_city,
                    remote_only=(sel_city == "Remote (India-Eligible)"),
                    bypass_cache=is_refreshing,
                    skills=skills,
                )
                st.session_state[_SESSION_LAST_INTERN_OUTCOME] = outcome.model_dump()
            finally:
                st.session_state["_cl_if_search_pending"] = False
                st.session_state["_cl_if_refresh_pending"] = False
        st.rerun()

    last_out_raw = st.session_state.get(_SESSION_LAST_INTERN_OUTCOME)
    if isinstance(last_out_raw, dict):
        last_out = JobSearchOutcome.model_validate(last_out_raw)
        if last_out.status_message:
            st.caption(
                f"Feed Sync: {last_out.status_message} · Providers queried: "
                f"{', '.join(last_out.providers_queried) or 'local SQLite cache'}"
            )

    grad_year_val = None if sel_batch == "All Batches" else int(sel_batch)
    min_stipend_inr = _MIN_STIPEND_LABELS.get(sel_stipend_lbl, 0)
    filtered_pool: list[NormalizedVacancy] = []
    ineligible_skipped = 0
    for vac in raw_pool:
        if not _is_true_internship_vacancy(vac):
            continue
        ok, _reasons = _passes_student_filters(
            vac,
            domain=sel_domain,
            keyword_text=sel_kw,
            city_filter=sel_city,
            grad_year=grad_year_val,
            degree=sel_degree,
        )
        if not ok:
            # Check if only eligibility gate excluded an otherwise matching vacancy
            base_ok, _ = _passes_student_filters(
                vac,
                domain=sel_domain,
                keyword_text=sel_kw,
                city_filter=sel_city,
                grad_year=None,
                degree="All Degrees",
            )
            if base_ok:
                ineligible_skipped += 1
            continue
        filtered_pool.append(vac)

    if ineligible_skipped > 0:
        st.caption(
            f"Eligibility Filter Active: Excluded {ineligible_skipped} internship(s) whose "
            "published batch/degree requirement does not match your selection."
        )

    eff_cand = cand_input.model_copy(
        update={
            "target_employment_type": "internship",
            "preferred_cities": ()
            if sel_city in {"All India", "Remote (India-Eligible)", ""}
            else (sel_city,),
            "preferred_work_mode": "remote"
            if sel_city == "Remote (India-Eligible)"
            else cand_input.preferred_work_mode,
        }
    )

    paid_pool = [v for v in filtered_pool if _is_paid_stipend_vacancy(v, min_stipend_inr)]
    # Sort paid internships by confirmed monthly stipend desc after skill relevance ranking
    paid_ranked = sorted(
        rank_vacancies_for_candidate(paid_pool, eff_cand, reference_skills=skills),
        key=lambda r: (
            1 if r.vacancy.compensation_status == "confirmed_paid" else 0,
            float(r.vacancy.stipend_monthly_inr or 0.0),
            r.match_score,
        ),
        reverse=True,
    )

    remote_paid_pool = [
        v for v in paid_pool if v.is_remote or v.work_mode == "remote"
    ]
    remote_paid_ranked = rank_vacancies_for_candidate(
        remote_paid_pool, eff_cand, reference_skills=skills
    )

    other_nofee_pool = [
        v
        for v in filtered_pool
        if getattr(v, "compensation_status", "not_disclosed")
        in {"not_disclosed", "performance_based", "unpaid"}
        and not (min_stipend_inr > 0)
    ]
    other_ranked = rank_vacancies_for_candidate(
        other_nofee_pool, eff_cand, reference_skills=skills
    )

    # Recommended prioritizes paid first, then verified official undisclosed companies matching resume
    recommended_pool = paid_pool if paid_pool else [
        v for v in filtered_pool if getattr(v, "safety_status", "") == "verified_official"
    ]
    recommended_ranked = rank_vacancies_for_candidate(
        recommended_pool, eff_cand, reference_skills=skills
    )

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Confirmed Paid Internships", len(paid_ranked))
    m2.metric("Remote Paid Internships", len(remote_paid_ranked))
    m3.metric("Other No-Fee Opportunities", len(other_ranked))
    m4.metric("Total Active Internships", len(filtered_pool))

    intern_tab_labels = {
        "paid": f"Paid Internships ({len(paid_ranked)})",
        "rec": f"Recommended For You ({len(recommended_ranked)})",
        "top_co": "Top Company Internships",
        "govt": "Government Internships",
        "remote": f"Remote Paid Internships ({len(remote_paid_ranked)})",
        "other": f"Other No-Fee Opportunities ({len(other_ranked)})",
        "saved": "Saved Internships",
    }
    active_intern_tab = render_lazy_tabs(
        list(intern_tab_labels.keys()),
        key="cl_internships_active_tab",
        format_func=lambda k: intern_tab_labels[k],
        label="Internship sections",
    )

    if active_intern_tab == "paid":
        if not paid_ranked:
            st.info(
                "No confirmed paid internships matched the current filters right now. "
                "Try lowering **Minimum Monthly Stipend**, resetting city/batch filters, or checking "
                "**Other No-Fee Opportunities** (some official company boards omit stipend numbers in their public JSON)."
            )
        else:
            _render_paginated_internship_list(
                paid_ranked,
                section_key="paid",
                db_path=get_db_target(settings),
                user=user,
                candidate_skills=skills,
            )

    elif active_intern_tab == "rec":
        if not recommended_ranked:
            st.info(
                "Upload a resume in **Resume & Skills** or broaden filters to see personalized "
                "paid internship matches ranked by your skill profile."
            )
        else:
            _render_paginated_internship_list(
                recommended_ranked,
                section_key="rec",
                db_path=get_db_target(settings),
                user=user,
                candidate_skills=skills,
            )

    elif active_intern_tab == "top_co":
        _render_top_companies_internships_section(
            all_internships=filtered_pool,
            cand_input=eff_cand,
            reference_skills=skills,
            db_path=get_db_target(settings),
            user=user,
        )

    elif active_intern_tab == "govt":
        _render_government_portals_section()

    elif active_intern_tab == "remote":
        if not remote_paid_ranked:
            st.info(
                "No remote paid internships matched the active domain/batch/stipend filters right now."
            )
        else:
            _render_paginated_internship_list(
                remote_paid_ranked,
                section_key="remote_paid",
                db_path=get_db_target(settings),
                user=user,
                candidate_skills=skills,
            )

    elif active_intern_tab == "other":
        st.caption(
            "Verified student-safe internships where stipend is not published in the JSON feed, "
            "performance-based, or unpaid (never fee-charging roles). Also verify Student Platforms:"
        )
        for p in STUDENT_PLATFORM_PORTALS:
            st.markdown(
                f"- **{p.source_name}:** {p.api_access_status} — [{p.portal_url}]({p.portal_url}) "
                f"(*{p.integration_limitation}*)"
            )
        if not other_ranked:
            st.info("No additional undisclosed/no-fee internship listings match current filters.")
        else:
            _render_paginated_internship_list(
                other_ranked,
                section_key="other_nofee",
                db_path=get_db_target(settings),
                user=user,
                candidate_skills=skills,
            )

    elif active_intern_tab == "saved":
        _render_saved_internships_section(db_path=get_db_target(settings), user=user)

    with st.expander("Source Research & Data Transparency Matrix", expanded=False):
        if src_metrics:
            rows = [
                {
                    "Provider": pname.title(),
                    "Total Cached": m["total_count"],
                    "Active Internships": m["intern_count"],
                    "Confirmed Paid / Paid Undisclosed": m["paid_intern_count"],
                    "Stipend Not Disclosed": m["unknown_stipend_count"],
                    "Last Checked (UTC)": str(m["last_fetched_at"] or "")[:19],
                }
                for pname, m in sorted(src_metrics.items())
            ]
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
        else:
            st.caption("Run a live internship search above to populate per-source cache telemetry.")
