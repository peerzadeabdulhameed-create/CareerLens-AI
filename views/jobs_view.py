"""Module 7: Live India IT Job Intelligence, Resume Matching & Application Tracker."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from careerlens.analytics.charts import (
    build_admin_bar_figure,
    build_experience_level_distribution_figure,
    build_india_city_map_figure,
    build_snapshot_timeline_figure,
)
from careerlens.config import AppSettings
from careerlens.constants import INDIAN_IT_HUBS, IT_CATEGORY_NAMES
from careerlens.db.repositories import (
    get_resume_extraction,
    get_user_career_profile,
    list_learning_roadmap_items,
    list_user_resumes,
    load_user_workspace_bundle,
    remove_saved_job,
    save_user_job,
    update_job_application_status,
)
from careerlens.providers.base import JobSearchQuery, NormalizedVacancy, is_valid_http_url
from careerlens.providers.companies import (
    build_company_logo_badge,
    build_employer_directory_rows,
    match_employer_from_text,
)
from careerlens.providers.job_matcher import (
    VacancyMatchInput,
    VacancyRecommendation,
    generate_resume_job_search_queries,
    normalize_job_search_keywords,
    rank_vacancies_for_candidate,
    resolve_effective_search_params,
    strip_internal_role_suffix,
)
from careerlens.providers.manager import (
    JobSearchManager,
    JobSearchOutcome,
    deduplicate_vacancies,
    get_vacancy_analytics_summary_cached,
    list_cached_vacancies,
    prune_expired_vacancies,
    score_vacancy_skill_gaps,
    score_vacancy_skill_overlap,
    verify_vacancy_application_url,
)
from careerlens.security.auth import AuthenticatedUser
from careerlens.ui.components import (
    KpiCardSpec,
    build_skeleton_cards_html,
    build_vacancy_card_html,
    esc,
    format_internship_compensation_badge,
    format_verified_salary,
    render_hero,
    render_kpi_grid,
    render_lazy_tabs,
    wifi_loading_overlay,
)
from careerlens.ui.runtime import (
    SESSION_LAST_JOB_OUTCOME,
    active_dataset_version_tag,
    db_target_cache_key,
    get_db_target,
    get_runtime_settings,
    load_active_dataset_cached,
    load_active_skills_cached,
    require_page_access,
    resolve_cached_db_target,
    set_request_scoped_notifications,
)


def _get_job_search_manager(settings: AppSettings) -> JobSearchManager:
    """Instantiate JobSearchManager (isolated seam for deterministic testing)."""
    return JobSearchManager(settings)


def _gather_candidate_skills(
    db_path: Path,
    user: AuthenticatedUser,
    *,
    profile: dict[str, Any] | None = None,
    resumes: list[dict[str, Any]] | None = None,
    latest_ext: dict[str, Any] | None = None,
    has_loaded_ext: bool = False,
    roadmap_items: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Collect normalized user skills from latest resume, profile, and completed roadmap."""
    collected: list[str] = []
    seen_low: set[str] = set()

    def _add(raw: object) -> None:
        cleaned = " ".join(str(raw or "").strip().split())
        if cleaned and cleaned.casefold() not in seen_low:
            seen_low.add(cleaned.casefold())
            collected.append(cleaned)

    resolved_resumes = (
        resumes
        if resumes is not None
        else list_user_resumes(db_path, actor=user, target_user_id=user.id)
    )
    if has_loaded_ext:
        ext = latest_ext
    else:
        ext = None
        for res in resolved_resumes:
            if res["extraction_status"] == "success":
                ext = get_resume_extraction(db_path, actor=user, resume_id=int(res["id"]))
                break
    if ext:
        for sk in ext.get("extracted_skills") or []:
            _add(sk.get("display_name") or sk.get("canonical_label"))

    resolved_profile = (
        profile
        if profile is not None
        else get_user_career_profile(db_path, actor=user, target_user_id=user.id)
    )
    for sk in resolved_profile.get("self_assessed_skills") or []:
        _add(sk)

    resolved_roadmap = (
        roadmap_items
        if roadmap_items is not None
        else list_learning_roadmap_items(db_path, actor=user, target_user_id=user.id)
    )
    for item in resolved_roadmap:
        if item.get("status") == "completed":
            _add(item.get("skill_name"))

    return collected


def _build_candidate_match_context(
    db_path: Path,
    user: AuthenticatedUser,
) -> tuple[VacancyMatchInput, dict[str, Any]]:
    """Build verified non-PII candidate matching input (projects excluded from work years)."""
    workspace = load_user_workspace_bundle(
        db_path,
        actor=user,
        target_user_id=user.id,
        include_profile=True,
        include_resumes=True,
        include_resume_bundle=True,
        only_successful_resume=True,
        include_resume_text=False,
        include_resume_extraction=True,
        include_resume_recommendations=True,
        include_roadmap_items=True,
        include_notifications=(user.role != "admin"),
    )
    if user.role != "admin":
        set_request_scoped_notifications(db_path, user, workspace["notifications"])
    profile = workspace["profile"]
    resumes = workspace["resumes"]
    bundle = workspace["resume_bundle"]
    ext_data: dict[str, Any] | None = bundle["extraction"] if bundle["exists"] else None
    recs = bundle["recommendations"] if bundle["exists"] else []
    top_roles = [str(r["occupation_title"]) for r in recs[:3]]
    pref_cats = [str(r["category_name"]) for r in recs[:3]]

    skills = _gather_candidate_skills(
        db_path,
        user,
        profile=profile,
        resumes=resumes,
        latest_ext=ext_data,
        has_loaded_ext=True,
        roadmap_items=workspace["roadmap_items"],
    )

    exp_obj = (ext_data or {}).get("extracted_experience") or {}
    # Verified professional employment duration only (never projects)
    prof_years = float(exp_obj.get("total_years") or 0.0)
    exp_lvl = str(profile.get("experience_level") or "").strip().lower()
    if not exp_lvl:
        exp_lvl = "student" if prof_years == 0 else ("junior" if prof_years < 2 else "mid")

    edu_list = (ext_data or {}).get("extracted_education") or []
    highest_edu = ", ".join(
        str(e.get("degree") or e.get("raw_line") or "") for e in edu_list[:2] if e
    )
    pref_city = str(profile.get("preferred_city") or "").strip()
    pref_mode = str(profile.get("remote_preference") or "any").strip().lower()
    if pref_mode not in {"any", "remote", "hybrid", "onsite"}:
        pref_mode = "any"

    if profile.get("target_category_name") and str(profile["target_category_name"]) not in pref_cats:
        pref_cats.insert(0, str(profile["target_category_name"]))

    summary_text = " ".join([*skills, *top_roles, *pref_cats, highest_edu])
    cand = VacancyMatchInput(
        confirmed_skills=tuple(skills),
        resume_text=summary_text,
        professional_experience_years=prof_years,
        is_student=(exp_lvl == "student"),
        experience_level=exp_lvl,
        highest_education=highest_edu,
        preferred_categories=tuple(pref_cats),
        preferred_cities=(pref_city,) if pref_city else (),
        preferred_work_mode=pref_mode,  # type: ignore[arg-type]
    )
    meta = {
        "profile": profile,
        "skills": skills,
        "prof_years": prof_years,
        "exp_level": exp_lvl,
        "highest_edu": highest_edu,
        "top_roles": top_roles,
        "pref_cats": pref_cats,
        "has_resume": bool(ext_data),
    }
    return cand, meta


_JOB_INTERN_WORD_RE = re.compile(
    r"\b(?:intern|internship|internships|trainee|graduate|apprentice|fresher)\b"
)


def _is_internship_or_fresher(vac: NormalizedVacancy) -> bool:
    # Senior positions must never be classified as fresher/internship opportunities
    if vac.experience_tier == "senior" or (
        vac.experience_min_years is not None and vac.experience_min_years >= 3.0
    ):
        return False
    title_low = vac.title.lower()
    if any(tok in title_low for tok in ("senior ", "sr. ", "sr ", "staff ", "principal ", "director ", "manager ")):
        return False
    if vac.experience_tier in {"internship", "fresher"} or vac.employment_type == "internship":
        return True
    hay = f"{vac.title} {vac.contract_type or ''} {vac.description_snippet[:400]}".lower()
    return bool(_JOB_INTERN_WORD_RE.search(hay))


def _render_vacancy_action_card(
    vac: NormalizedVacancy,
    *,
    matched_skills: Sequence[str],
    missing_skills: Sequence[str],
    freshness_label: str | None,
    match_score: float | None = None,
    eligibility_status: str | None = None,
    eligibility_reasons: Sequence[str] = (),
    score_breakdown: dict[str, float] | None = None,
    explanation_summary: str | None = None,
    db_path: Path | None = None,
    user: AuthenticatedUser | None = None,
    candidate_skills: Sequence[str] = (),
    key_prefix: str = "vac",
    idx: int = 0,
) -> None:
    """Shared interactive job card + Details/Eligibility + Save Job + URL Check."""
    st.markdown(
        build_vacancy_card_html(
            vac,
            matched_skills=matched_skills,
            missing_skills=missing_skills,
            freshness_label=freshness_label,
            match_score=match_score,
            eligibility_status=eligibility_status,
        ),
        unsafe_allow_html=True,
    )
    c_det, c_save = st.columns([3, 1], vertical_alignment="center")
    with c_det:
        with st.expander(f"View Details & Match Breakdown — {vac.title[:48]}"):
            st.markdown(f"**Employer:** {vac.company_name} · **Location:** {vac.location_raw}")
            if vac.city_aliases:
                st.caption(f"Normalized Indian Hub(s): {', '.join(vac.city_aliases)}")
            st.caption(
                f"Provider: {vac.provider_name.title()} · Work Mode: {vac.work_mode.title()} · "
                f"Employment: {vac.employment_type.title()} · Experience Tier: {vac.experience_tier.title()}"
            )
            if explanation_summary:
                st.write(explanation_summary)
            if score_breakdown:
                st.caption(
                    f"Breakdown -> Required Skills: {score_breakdown.get('required_skills_pts', 0)}/45 | "
                    f"Preferred: {score_breakdown.get('preferred_skills_pts', 0)}/15 | "
                    f"Text Similarity: {score_breakdown.get('text_similarity_pts', 0)}/20 | "
                    f"Location/Exp Fit: {score_breakdown.get('context_fit_pts', 0)}/20"
                )
            if eligibility_reasons:
                st.markdown("**Eligibility Assessment:**")
                for reason in eligibility_reasons:
                    st.markdown(f"- {reason}")
            if vac.education_req:
                st.caption(f"Explicit Education Signal: {vac.education_req}")
            if vac.valid_through:
                st.caption(f"Published Valid Through: {vac.valid_through}")
            st.write(vac.description_snippet)

            if db_path is not None:
                target_url = vac.apply_url or vac.redirect_url
                if st.button(
                    "Verify Application Link Availability",
                    key=f"{key_prefix}_verify_{idx}_{vac.dedup_hash[:10]}",
                ):
                    res = verify_vacancy_application_url(
                        db_path,
                        provider_name=vac.provider_name,
                        external_job_id=vac.external_job_id,
                        url=target_url,
                    )
                    if res["availability_status"] == "active":
                        st.success(f"HTTP {res['status_code']}: {res['note']}")
                    else:
                        st.warning(f"Status `{res['availability_status']}`: {res['note']}")

    with c_save:
        if db_path is not None and user is not None:
            pct = (
                float(match_score)
                if match_score is not None
                else (
                    round((len(matched_skills) / max(1, len(candidate_skills))) * 100.0, 1)
                    if candidate_skills
                    else 0.0
                )
            )
            if st.button(
                f"Save Job: {vac.title[:28]}",
                key=f"{key_prefix}_save_{idx}_{vac.dedup_hash[:10]}",
                use_container_width=True,
            ):
                saved_salary_lbl = (
                    format_internship_compensation_badge(vac)[0]
                    if (
                        not vac.salary_verified
                        and vac.employment_type == "internship"
                        and vac.compensation_status != "not_disclosed"
                    )
                    else format_verified_salary(vac)
                )
                save_user_job(
                    db_path,
                    actor=user,
                    target_user_id=user.id,
                    provider_name=vac.provider_name,
                    external_job_id=vac.external_job_id,
                    dedup_hash=vac.dedup_hash,
                    title=vac.title,
                    company_name=vac.company_name,
                    location_raw=vac.location_raw,
                    is_remote=vac.is_remote,
                    category_tag=vac.category_tag,
                    redirect_url=vac.apply_url or vac.redirect_url,
                    salary_text=saved_salary_lbl,
                    skill_match_pct=pct,
                )
                st.success(f"Saved '{vac.title}' to Saved Jobs & Application Tracker.")


def _filter_and_sort_vacancies(
    vacancies: Sequence[NormalizedVacancy],
    *,
    exp_filter: str = "All Levels",
    emp_filter: str = "All Types",
    mode_filter: str = "All Modes",
) -> list[NormalizedVacancy]:
    """Filter retrieved vacancies by student-friendly experience, job type, and work mode."""
    out: list[NormalizedVacancy] = []
    exp_low = exp_filter.strip().lower()
    emp_low = emp_filter.strip().lower()
    mode_low = mode_filter.strip().lower()

    for vac in vacancies:
        if exp_low != "all levels":
            if exp_low == "internship":
                if not _is_internship_or_fresher(vac) or (
                    vac.experience_tier not in {"internship", "fresher"}
                    and vac.employment_type != "internship"
                    and "intern" not in vac.title.lower()
                ):
                    continue
            elif exp_low == "fresher":
                if not _is_internship_or_fresher(vac) and vac.experience_tier not in {"fresher", "unspecified"}:
                    continue
            elif vac.experience_tier not in {exp_low, "unspecified"}:
                continue

        if emp_low != "all types":
            if emp_low == "internship" and vac.employment_type != "internship" and "intern" not in vac.title.lower():
                continue
            elif emp_low == "full-time" and vac.employment_type not in {"full-time", "unspecified"}:
                continue
            elif emp_low == "contract" and vac.employment_type != "contract":
                continue

        if mode_low != "all modes":
            norm_mode = "on-site" if vac.work_mode == "onsite" else vac.work_mode
            if mode_low == "remote" and not (vac.is_remote or vac.work_mode == "remote"):
                continue
            elif mode_low == "hybrid" and vac.work_mode != "hybrid":
                continue
            elif mode_low == "on-site" and norm_mode not in {"on-site", "unspecified"}:
                continue

        out.append(vac)
    return out


def _render_outcome_results(
    outcome: JobSearchOutcome,
    *,
    candidate_skills: Sequence[str],
    reference_skills: Sequence[str] = (),
    sort_by: str = "Relevance",
    exp_filter: str = "All Levels",
    emp_filter: str = "All Types",
    mode_filter: str = "All Modes",
    cand_input: VacancyMatchInput | None = None,
    db_path: Path | None = None,
    user: AuthenticatedUser | None = None,
    key_prefix: str = "live",
) -> None:
    """Render student-friendly search results, automatic pagination & genuine job cards."""
    if outcome.status == "provider_error_fallback" and not outcome.vacancies:
        st.info("Live job search is temporarily unavailable. Please try again later.")
        return

    if outcome.status == "unconfigured_fallback" and not outcome.vacancies:
        st.info("Live job search is temporarily unavailable. Please try again later.")
        return

    vacancies = _filter_and_sort_vacancies(
        outcome.vacancies,
        exp_filter=exp_filter,
        emp_filter=emp_filter,
        mode_filter=mode_filter,
    )

    if not vacancies:
        st.info(
            "No matching vacancies found right now. Try broader keywords "
            "(such as 'Software Developer' or 'Python') or select nearby hubs / 'All India'."
        )
        return

    if outcome.attributions:
        links = []
        for attr in outcome.attributions:
            text = esc(attr.get("text") or "Verified Job Feed")
            url = str(attr.get("url") or "")
            if is_valid_http_url(url):
                links.append(
                    f'<a class="cl-vacancy-link" href="{esc(url)}" '
                    f'target="_blank" rel="noopener noreferrer">{text}</a>'
                )
            else:
                links.append(text)
        st.markdown(
            '<div class="cl-disclaimer">Verified Sources: '
            + " &middot; ".join(links)
            + "</div>",
            unsafe_allow_html=True,
        )

    freshness_label = (
        f"Updated {outcome.fetched_at[:10]}" if outcome.fetched_at else "Verified Listing"
    )
    meta_bits = [freshness_label]
    if outcome.fetched_at:
        meta_bits.append(f"Last Checked: {outcome.fetched_at[:16].replace('T', ' ')} UTC")

    sort_latest = sort_by.strip().lower().startswith("latest")
    if cand_input is not None and candidate_skills and not sort_latest:
        ranked_all = rank_vacancies_for_candidate(
            vacancies,
            cand_input,
            reference_skills=reference_skills,
        )
        items_list: list[tuple[NormalizedVacancy, VacancyRecommendation | None]] = [
            (r.vacancy, r) for r in ranked_all
        ]
    else:
        ordered_vacs = (
            sorted(vacancies, key=lambda v: v.posted_at or "", reverse=True)
            if sort_latest
            else list(vacancies)
        )
        items_list = [(v, None) for v in ordered_vacs]

    per_page = 10
    total_items = len(items_list)
    total_pages = max(1, (total_items + per_page - 1) // per_page)
    page_state_key = f"cl_{key_prefix}_result_page"
    cur_page = int(st.session_state.get(page_state_key, 1))
    cur_page = max(1, min(cur_page, total_pages))
    start_idx = (cur_page - 1) * per_page
    page_slice = items_list[start_idx : start_idx + per_page]

    st.caption(
        f"Showing {start_idx + 1}-{start_idx + len(page_slice)} of {total_items} genuine opening(s) · "
        + " · ".join(meta_bits)
    )

    for offset, (vac, rec) in enumerate(page_slice):
        global_idx = start_idx + offset
        if rec is not None:
            _render_vacancy_action_card(
                rec.vacancy,
                matched_skills=rec.matched_skills,
                missing_skills=rec.missing_required_skills or rec.missing_preferred_skills,
                freshness_label=freshness_label,
                match_score=rec.match_score,
                eligibility_status=rec.eligibility_status,
                eligibility_reasons=rec.eligibility_reasons,
                score_breakdown=rec.score_breakdown,
                explanation_summary=rec.explanation_summary,
                db_path=db_path,
                user=user,
                candidate_skills=candidate_skills,
                key_prefix=key_prefix,
                idx=global_idx,
            )
        else:
            matched = score_vacancy_skill_overlap(vac, candidate_skills)
            missing = score_vacancy_skill_gaps(vac, candidate_skills, reference_skills)
            _render_vacancy_action_card(
                vac,
                matched_skills=matched,
                missing_skills=missing,
                freshness_label=freshness_label,
                db_path=db_path,
                user=user,
                candidate_skills=candidate_skills,
                key_prefix=key_prefix,
                idx=global_idx,
            )

    if total_pages > 1:
        p1, p2, p3 = st.columns([1, 2, 1], vertical_alignment="center")
        with p1:
            if st.button("Previous", key=f"cl_{key_prefix}_prev", disabled=(cur_page <= 1), use_container_width=True):
                st.session_state[page_state_key] = cur_page - 1
                st.rerun()
        with p2:
            st.caption(f"Page {cur_page} of {total_pages}")
        with p3:
            if st.button("Next", key=f"cl_{key_prefix}_next", disabled=(cur_page >= total_pages), use_container_width=True):
                st.session_state[page_state_key] = cur_page + 1
                st.rerun()


@st.fragment
def _render_recommended_jobs_tab(
    *,
    settings: AppSettings,
    user: AuthenticatedUser,
    reference_skills: Sequence[str],
    candidate_context: tuple[VacancyMatchInput, dict[str, Any]] | None = None,
    prune_already_done: bool = False,
) -> None:
    """Resume-driven personalized India IT vacancy discovery & hard-eligibility ranking."""
    db_path = get_db_target(settings)
    cand_base, meta = (
        candidate_context
        if candidate_context is not None
        else _build_candidate_match_context(db_path, user)
    )

    if not meta["has_resume"]:
        st.info(
            "Upload your resume in **Resume & Skills** to unlock automatic skill, experience, "
            "and career-aligned live Indian IT job recommendations. You can also configure your "
            "preferences below to explore cached/live openings."
        )

    c_info1, c_info2, c_info3 = st.columns(3)
    with c_info1:
        st.metric("Confirmed Candidate Skills", str(len(meta["skills"])))
    with c_info2:
        st.metric("Verified Work Experience", f"{meta['prof_years']:g} yrs")
        st.caption("Academic projects are excluded from work experience years.")
    with c_info3:
        top_role = meta["top_roles"][0] if meta["top_roles"] else (meta["profile"].get("target_category_name") or "General India IT")
        st.metric("Primary Career Alignment", top_role[:34])

    with st.expander("Confirm Skills, Experience & Location Preferences for Job Matching", expanded=not bool(meta["skills"])):
        confirmed_sel = st.multiselect(
            "Confirmed Technical Skills Used for Job Matching",
            options=list(dict.fromkeys([*meta["skills"], *reference_skills[:120]])),
            default=meta["skills"],
            key="cl_rec_job_confirmed_skills",
        )
        col_e, col_l, col_w, col_t = st.columns(4)
        with col_e:
            exp_opts = ["student", "fresher", "junior", "mid", "senior"]
            def_exp = meta["exp_level"] if meta["exp_level"] in exp_opts else "fresher"
            sel_exp = st.selectbox(
                "Experience Stage",
                options=exp_opts,
                index=exp_opts.index(def_exp),
                key="cl_rec_job_exp",
            )
        with col_l:
            city_opts = ["All India", *INDIAN_IT_HUBS, "Remote (India-Eligible)"]
            pref_city = str(meta["profile"].get("preferred_city") or "All India")
            def_cities = [pref_city] if pref_city in city_opts else ["All India"]
            sel_cities = st.multiselect(
                "Preferred Indian Cities / Remote",
                options=city_opts,
                default=def_cities,
                key="cl_rec_job_cities",
            )
        with col_w:
            sel_mode = st.selectbox(
                "Work Mode Preference",
                options=["any", "remote", "hybrid", "onsite"],
                key="cl_rec_job_mode",
            )
        with col_t:
            sel_emp = st.selectbox(
                "Employment Target",
                options=["any", "internship", "full-time", "contract"],
                index=1 if sel_exp == "student" else 0,
                key="cl_rec_job_emp_type",
            )

    active_skills = tuple(confirmed_sel)
    queries = generate_resume_job_search_queries(
        top_role_title=meta["top_roles"][0] if meta["top_roles"] else None,
        confirmed_skills=active_skills,
        is_student=(sel_exp == "student"),
        experience_level=sel_exp,
    )
    if queries:
        st.caption(f"PII-free search queries generated from your profile: `{'` · `'.join(queries)}`")

    refresh_live = st.button(
        "Discover Live Resume-Matched Jobs",
        type="primary",
        key="cl_rec_fetch_live_jobs",
        use_container_width=True,
    )

    if refresh_live:
        prune_expired_vacancies(db_path, force=True)
        prune_already_done = True
        manager = _get_job_search_manager(settings)
        loc_q = (
            sel_cities[0]
            if len(sel_cities) == 1 and sel_cities[0] not in {"All India", "Remote (India-Eligible)"}
            else ""
        )
        remote_flag = sel_mode == "remote" or sel_cities == ["Remote (India-Eligible)"]
        kw_q = queries[0] if queries else "Software Developer"
        with wifi_loading_overlay():
            out = manager.search_jobs(
                db_path,
                JobSearchQuery(
                    keywords=kw_q,
                    location=loc_q,
                    page=1,
                    results_per_page=20,
                    remote_only=remote_flag,
                ),
                provider_mode="auto",
                include_remote_supplement=True,
            )
            if len(out.vacancies) < 8:
                manager.search_jobs(
                    db_path,
                    JobSearchQuery(keywords="", location=loc_q, page=1, results_per_page=20),
                    provider_mode="auto",
                    include_remote_supplement=False,
                )
        if out.vacancies:
            st.success("Updated matching opportunities below.")

    if not prune_already_done:
        prune_expired_vacancies(db_path)
        prune_already_done = True
    filter_cities = [] if (not sel_cities or "All India" in sel_cities) else sel_cities
    cached_pool = list_cached_vacancies(
        db_path,
        cities=filter_cities or None,
        work_mode=None if sel_mode == "any" else sel_mode,
        employment_type=None if sel_emp == "any" else sel_emp,
        limit=120,
    )
    if not cached_pool:
        st.info(
            "No cached active vacancies currently match these city/mode filters. Click "
            "**Discover Live Resume-Matched India Jobs** above to retrieve live openings from "
            "JobsForce India, Greenhouse, Lever, and Remotive."
        )
        return

    cand_effective = cand_base.model_copy(
        update={
            "confirmed_skills": active_skills,
            "is_student": (sel_exp == "student"),
            "experience_level": sel_exp,
            "preferred_cities": tuple(sel_cities),
            "preferred_work_mode": sel_mode,
            "target_employment_type": sel_emp,
        }
    )
    eligible_pool = cached_pool
    if sel_exp in {"student", "fresher"}:
        non_senior = [
            v
            for v in cached_pool
            if v.experience_tier != "senior"
            and (v.experience_min_years is None or v.experience_min_years < 3.0)
        ]
        if non_senior:
            eligible_pool = non_senior
        else:
            st.info(
                "Only senior-level vacancies matched these cached filters. Try searching broader roles "
                "or **Internships & Fresher Jobs** for entry-level eligibility."
            )
            return
    ranked = rank_vacancies_for_candidate(
        eligible_pool,
        cand_effective,
        reference_skills=reference_skills,
    )
    st.caption(
        f"Showing top {min(20, len(ranked))} of {len(ranked)} retrieved active India IT vacancies · "
        "Job Match Score (45% Required + 15% Preferred + 20% TF-IDF + 20% Location/Exp Fit) "
        "is independent of Career Alignment & Readiness scores."
    )
    for idx, rec in enumerate(ranked[:20]):
        _render_vacancy_action_card(
            rec.vacancy,
            matched_skills=rec.matched_skills,
            missing_skills=rec.missing_required_skills or rec.missing_preferred_skills,
            freshness_label="VERIFIED LISTING",
            match_score=rec.match_score,
            eligibility_status=rec.eligibility_status,
            eligibility_reasons=rec.eligibility_reasons,
            score_breakdown=rec.score_breakdown,
            explanation_summary=rec.explanation_summary,
            db_path=db_path,
            user=user,
            candidate_skills=active_skills,
            key_prefix="rec_job",
            idx=idx,
        )


@st.fragment
def _render_internships_fresher_tab(
    *,
    settings: AppSettings,
    user: AuthenticatedUser,
    reference_skills: Sequence[str],
    candidate_context: tuple[VacancyMatchInput, dict[str, Any]] | None = None,
) -> None:
    """Dedicated Internship & Entry-Level (0-2 yrs) discovery view."""
    db_path = get_db_target(settings)
    cand, _ = (
        candidate_context
        if candidate_context is not None
        else _build_candidate_match_context(db_path, user)
    )

    st.info(
        "Student & Fresher Eligibility Rule: Academic projects and coursework strengthen your "
        "technical skill match, while verified professional work experience determines eligibility "
        "for roles specifying minimum industry years."
    )
    c1, c2 = st.columns([2, 1])
    with c1:
        city_sel = st.multiselect(
            "Internship / Fresher Hubs",
            options=["All India", *INDIAN_IT_HUBS, "Remote (India-Eligible)"],
            default=["All India"],
            key="cl_intern_cities",
        )
    with c2:
        if st.button("Find Latest Internships & Fresher Openings", key="cl_intern_fetch", type="primary", use_container_width=True):
            manager = _get_job_search_manager(settings)
            with wifi_loading_overlay():
                manager.search_jobs(
                    db_path,
                    JobSearchQuery(keywords="intern", page=1, results_per_page=20),
                    provider_mode="auto",
                    include_remote_supplement=True,
                )
                manager.search_jobs(
                    db_path,
                    JobSearchQuery(keywords="", page=1, results_per_page=20),
                    provider_mode="auto",
                    include_remote_supplement=False,
                )

    items = [
        v
        for v in list_cached_vacancies(
            db_path,
            cities=None if ("All India" in city_sel or not city_sel) else city_sel,
            limit=150,
        )
        if _is_internship_or_fresher(v)
    ]
    if not items:
        st.info("No cached internship or fresher listings found yet. Click **Fetch Latest Internships & Fresher Openings** above.")
        return

    ranked = rank_vacancies_for_candidate(
        items,
        cand.model_copy(update={"target_employment_type": "internship"}),
        reference_skills=reference_skills,
    )
    st.caption(f"Showing {len(ranked)} verified internship / entry-level India IT listing(s).")
    for idx, rec in enumerate(ranked[:20]):
        _render_vacancy_action_card(
            rec.vacancy,
            matched_skills=rec.matched_skills,
            missing_skills=rec.missing_required_skills or rec.missing_preferred_skills,
            freshness_label="VERIFIED LISTING",
            match_score=rec.match_score,
            eligibility_status=rec.eligibility_status,
            eligibility_reasons=rec.eligibility_reasons,
            score_breakdown=rec.score_breakdown,
            explanation_summary=rec.explanation_summary,
            db_path=db_path,
            user=user,
            candidate_skills=cand.confirmed_skills,
            key_prefix="intern_tab",
            idx=idx,
        )


def _render_top_companies_tab(
    *,
    settings: AppSettings,
    user: AuthenticatedUser,
    cand_input: VacancyMatchInput,
    reference_skills: Sequence[str],
    prune_already_done: bool = False,
) -> None:
    """Top Technology Companies discovery dashboard with live official feeds + portal transparency."""
    db_path = get_db_target(settings)
    if not prune_already_done:
        prune_expired_vacancies(db_path)

    c_f1, c_f2, c_f3, c_btn = st.columns([1.4, 1.3, 1.3, 1.0], vertical_alignment="bottom")
    with c_f1:
        emp_type = st.selectbox(
            "Employer Category",
            options=[
                "All",
                "Global Tech",
                "Cloud & Security",
                "Product & Fintech",
                "Indian IT Services",
                "Discovered via Live Feed",
            ],
            key="cl_comp_type_filter",
        )
    with c_f2:
        comp_city = st.selectbox(
            "Preferred City",
            options=["All India", *INDIAN_IT_HUBS, "Remote (India-Eligible)"],
            key="cl_comp_city_filter",
        )
    with c_f3:
        comp_search = st.text_input(
            "Search Company",
            placeholder="e.g. Google, Amazon, AWS, Oracle...",
            key="cl_comp_search_kw",
        )
    with c_btn:
        if st.button(
            "Refresh Company Feeds",
            key="cl_comp_refresh",
            type="primary",
            use_container_width=True,
        ):
            manager = _get_job_search_manager(settings)
            loc_param = "" if comp_city in {"All India", "Remote (India-Eligible)"} else comp_city
            q = JobSearchQuery(
                keywords=comp_search.strip(),
                location=loc_param,
                page=1,
                results_per_page=25,
                remote_only=(comp_city == "Remote (India-Eligible)"),
            )
            with wifi_loading_overlay():
                prune_expired_vacancies(db_path, force=True)
                for pmode in ("company_feeds", "greenhouse", "lever"):
                    manager.search_jobs(db_path, q, provider_mode=pmode, bypass_cache=True)
            st.success("Refreshed live official company career feeds.")

    chk1, chk2, chk3 = st.columns(3)
    with chk1:
        priority_only = st.checkbox(
            "Priority Top 25 Tech Companies only",
            value=False,
            key="cl_comp_priority_only",
        )
    with chk2:
        feed_only = st.checkbox(
            "Live API feed employers only",
            value=False,
            key="cl_comp_feed_only",
        )
    with chk3:
        intern_fresher_only = st.checkbox(
            "Internships & Fresher opportunities only",
            value=False,
            key="cl_comp_intern_fresher_only",
        )

    rows = build_employer_directory_rows(db_path)
    city_filtered_list = None if comp_city == "All India" else [comp_city]

    # When city or internship filter is applied, compute exact matching counts cleanly from SQLite
    city_filtered_vacs = list_cached_vacancies(
        db_path,
        cities=city_filtered_list,
        limit=400,
    )
    if intern_fresher_only:
        city_filtered_vacs = [v for v in city_filtered_vacs if _is_internship_or_fresher(v)]

    search_low = comp_search.strip().lower()
    filtered: list[dict[str, Any]] = []
    for r in rows:
        if emp_type != "All" and r["employer_type"] != emp_type:
            continue
        if priority_only and not r.get("is_priority"):
            continue
        if feed_only and not r.get("feed_provider"):
            continue
        if search_low:
            hay_comp = f"{r['company_name']} {' '.join(r.get('domains') or ())} {' '.join(r.get('indian_hubs') or ())}".lower()
            if search_low not in hay_comp:
                continue
        if comp_city != "All India":
            hubs_low = {h.lower() for h in (r.get("indian_hubs") or ())}
            if comp_city.lower() not in hubs_low and not any(
                comp_city.lower() in h for h in hubs_low
            ):
                # Keep if company has observed openings in this city
                if not any(
                    v.company_name.lower() == r["company_name"].lower()
                    for v in city_filtered_vacs
                ):
                    continue
        filtered.append(r)

    st.caption(
        "CareerLens clearly distinguishes companies with working **Live Official Career Feeds** "
        "(Amazon, AWS, Oracle, AMD, Freshworks, Adobe, Razorpay, Paytm, Swiggy & Greenhouse/Lever partners) "
        "from employers where automated retrieval is unavailable (**Official Career Portal Only**). "
        "Company logos are displayed strictly for employer identification and do not imply sponsorship or partnership."
    )

    # Active Company Drilldown Panel (triggered by Explore Jobs button)
    selected_comp = str(st.session_state.get("cl_selected_company_explorer") or "").strip()
    if selected_comp:
        emp_meta = match_employer_from_text(selected_comp)
        head_c, clr_c = st.columns([4, 1], vertical_alignment="center")
        with head_c:
            st.markdown(f"### Verified Openings — {selected_comp}")
        with clr_c:
            if st.button("All Companies", key="cl_comp_clear_sel", use_container_width=True):
                st.session_state["cl_selected_company_explorer"] = ""
                st.rerun()

        comp_vacs = list_cached_vacancies(
            db_path,
            cities=city_filtered_list,
            company_name=selected_comp,
            limit=80,
        )
        if not comp_vacs and emp_meta and emp_meta.feed_provider:
            mgr = _get_job_search_manager(settings)
            with wifi_loading_overlay():
                mgr.search_jobs(
                    db_path,
                    JobSearchQuery(
                        keywords=selected_comp,
                        location="" if comp_city in {"All India", "Remote (India-Eligible)"} else comp_city,
                        page=1,
                        results_per_page=25,
                        remote_only=(comp_city == "Remote (India-Eligible)"),
                    ),
                    provider_mode=emp_meta.feed_provider,  # type: ignore[arg-type]
                    bypass_cache=False,
                )
            comp_vacs = list_cached_vacancies(
                db_path,
                cities=city_filtered_list,
                company_name=selected_comp,
                limit=80,
            )

        if intern_fresher_only:
            comp_vacs = [v for v in comp_vacs if _is_internship_or_fresher(v)]
        elif cand_input.experience_level in {"student", "fresher"} and cand_input.professional_experience_years < 1.0:
            non_sr = [
                v
                for v in comp_vacs
                if v.experience_tier != "senior"
                and (v.experience_min_years is None or v.experience_min_years < 3.0)
            ]
            if non_sr:
                comp_vacs = non_sr

        if comp_vacs:
            ranked_comp = rank_vacancies_for_candidate(
                comp_vacs,
                cand_input.model_copy(
                    update={"target_employment_type": "internship" if intern_fresher_only else "any"}
                ),
                reference_skills=reference_skills,
            )
            st.caption(f"Showing {min(15, len(ranked_comp))} of {len(ranked_comp)} retrieved genuine vacancy(ies) at {selected_comp}.")
            for idx, rec in enumerate(ranked_comp[:15]):
                _render_vacancy_action_card(
                    rec.vacancy,
                    matched_skills=rec.matched_skills,
                    missing_skills=rec.missing_required_skills or rec.missing_preferred_skills,
                    freshness_label="VERIFIED COMPANY FEED",
                    match_score=rec.match_score,
                    eligibility_status=rec.eligibility_status,
                    eligibility_reasons=rec.eligibility_reasons,
                    score_breakdown=rec.score_breakdown,
                    explanation_summary=rec.explanation_summary,
                    db_path=db_path,
                    user=user,
                    candidate_skills=cand_input.confirmed_skills,
                    key_prefix=f"comp_{selected_comp[:12]}",
                    idx=idx,
                )
        else:
            portal_url = emp_meta.career_portal_url if emp_meta else ""
            note = (
                emp_meta.integration_note
                if emp_meta and emp_meta.integration_note
                else "Individual vacancies could not be retrieved automatically for this selection."
            )
            st.info(f"**{selected_comp}:** {note}")
            if is_valid_http_url(portal_url):
                st.link_button(
                    f"Open {selected_comp} Official Careers Portal",
                    portal_url,
                    type="primary",
                )
        st.divider()

    # Clean 2-column Top Technology Companies Card Grid
    st.markdown(f"**Showing {len(filtered)} Technology Employer(s)**")
    for row_start in range(0, len(filtered), 2):
        cols = st.columns(2, gap="medium")
        for col_idx, comp_row in enumerate(filtered[row_start : row_start + 2]):
            with cols[col_idx]:
                cname = comp_row["company_name"]
                logo_html = build_company_logo_badge(
                    cname,
                    str(comp_row.get("brand_color") or "#6366F1"),
                    slug=str(comp_row.get("slug") or ""),
                    size_px=48,
                )
                is_live = bool(comp_row.get("feed_provider"))
                status_cls = "cl-badge-emerald" if is_live else "cl-badge-ref"
                priority_badge = (
                    '<span class="cl-badge cl-badge-cyan">Top 25</span> '
                    if comp_row.get("is_priority")
                    else ""
                )
                act_n = int(comp_row.get("active_vacancies") or 0)
                if comp_city != "All India" or intern_fresher_only:
                    # Reflect active filter-matching count honestly
                    act_n = sum(
                        1
                        for v in city_filtered_vacs
                        if (
                            v.company_name.lower() == cname.lower()
                            or (comp_row["slug"] == "aws" and "aws" in v.company_name.lower())
                        )
                    )
                if is_live:
                    count_line = (
                        f"<strong>{act_n}</strong> retrieved active opening(s)"
                        if act_n > 0
                        else "0 cached openings matching current filters (click Explore Jobs or Refresh)"
                    )
                else:
                    count_line = (
                        f"<strong>{act_n}</strong> aggregator opening(s)"
                        if act_n > 0
                        else "Individual vacancies unavailable via API — use Official Careers link"
                    )
                freshness_txt = (
                    f"Checked {(comp_row['last_verified_at'])[:10]}"
                    if comp_row.get("last_verified_at")
                    else "Not fetched yet"
                )
                domains_html = "".join(
                    f'<span class="cl-badge cl-badge-ref" style="margin:2px 4px 2px 0;">{esc(d)}</span>'
                    for d in (comp_row.get("domains") or ())[:4]
                )
                hubs_txt = ", ".join((comp_row.get("indian_hubs") or ())[:5]) or "India"

                st.markdown(
                    '<div class="cl-card" style="margin-bottom:0.65rem;padding:0.9rem 1rem;">'
                    '<div style="display:flex;align-items:center;justify-content:space-between;gap:0.6rem;margin-bottom:0.45rem;">'
                    f'<div style="display:flex;align-items:center;gap:0.65rem;min-width:0;">{logo_html}'
                    f'<div style="min-width:0;"><div style="font-weight:700;font-size:1.02rem;color:#0F172A;">{esc(cname)}</div>'
                    f'<div class="cl-kpi-note">{esc(comp_row["employer_type"])} · {esc(hubs_txt)}</div></div></div>'
                    f'<div style="flex-shrink:0;">{priority_badge}<span class="cl-badge {status_cls}">{esc(comp_row["feed_status"])}</span></div>'
                    "</div>"
                    f'<div style="margin:0.35rem 0;">{domains_html}</div>'
                    f'<div class="cl-kpi-note" style="margin-top:0.35rem;">{count_line} · {esc(freshness_txt)}</div>'
                    "</div>",
                    unsafe_allow_html=True,
                )
                b_exp, b_off = st.columns(2)
                with b_exp:
                    if st.button(
                        "Explore Jobs",
                        key=f"cl_comp_exp_{comp_row['slug']}_{row_start}_{col_idx}",
                        use_container_width=True,
                    ):
                        st.session_state["cl_selected_company_explorer"] = cname
                        st.rerun()
                with b_off:
                    portal_u = str(comp_row.get("career_portal_url") or "")
                    if is_valid_http_url(portal_u):
                        st.link_button(
                            "Official Careers",
                            portal_u,
                            use_container_width=True,
                        )
                    else:
                        st.button(
                            "Source via Feed",
                            key=f"cl_comp_src_{comp_row['slug']}_{row_start}_{col_idx}",
                            disabled=True,
                            use_container_width=True,
                        )

    # Personalized Top-Company Job Matches section right below
    if not selected_comp and city_filtered_vacs:
        priority_names = {
            r["company_name"].lower() for r in rows if r.get("is_priority")
        }
        top_comp_vacs = [
            v
            for v in city_filtered_vacs
            if v.company_name.lower() in priority_names or "aws" in v.company_name.lower()
        ]
        if cand_input.experience_level in {"student", "fresher"} and cand_input.professional_experience_years < 1.0:
            non_sr_top = [
                v
                for v in top_comp_vacs
                if v.experience_tier != "senior"
                and (v.experience_min_years is None or v.experience_min_years < 3.0)
            ]
            if non_sr_top:
                top_comp_vacs = non_sr_top
        if top_comp_vacs:
            st.markdown("### Personalized Recommendations From Priority Tech Companies")
            ranked_top = rank_vacancies_for_candidate(
                top_comp_vacs,
                cand_input.model_copy(
                    update={"target_employment_type": "internship" if intern_fresher_only else "any"}
                ),
                reference_skills=reference_skills,
            )
            for idx, rec in enumerate(ranked_top[:6]):
                _render_vacancy_action_card(
                    rec.vacancy,
                    matched_skills=rec.matched_skills,
                    missing_skills=rec.missing_required_skills or rec.missing_preferred_skills,
                    freshness_label="VERIFIED COMPANY FEED",
                    match_score=rec.match_score,
                    eligibility_status=rec.eligibility_status,
                    eligibility_reasons=rec.eligibility_reasons,
                    score_breakdown=rec.score_breakdown,
                    explanation_summary=rec.explanation_summary,
                    db_path=db_path,
                    user=user,
                    candidate_skills=cand_input.confirmed_skills,
                    key_prefix="top_comp_rec",
                    idx=idx,
                )

    with st.expander("View Compact Directory Table (25 Priority Companies + Discovered Feeds)"):
        table_rows = [
            {
                "Company": r["company_name"],
                "Segment": r["employer_type"],
                "Feed Coverage": r["feed_status"],
                "Indian Hubs": ", ".join(r["indian_hubs"][:5]) or "India",
                "Active Retrieved Openings": r["active_vacancies"],
                "Last Checked": (r["last_verified_at"] or "Not queried yet")[:19],
                "Official Career Portal": r["career_portal_url"] or "See listing source URL",
            }
            for r in filtered
        ]
        st.dataframe(
            pd.DataFrame(table_rows),
            use_container_width=True,
            hide_index=True,
            column_config={
                "Official Career Portal": st.column_config.LinkColumn("Official Career Portal"),
            },
        )


@st.fragment
def _render_india_market_tab(
    *,
    db_path: Path,
    reference_skills: Sequence[str],
    prune_already_done: bool = False,
) -> None:
    """Interactive India Job Market Dashboard derived strictly from observed SQLite records."""
    if not prune_already_done:
        prune_expired_vacancies(db_path)
    summary = get_vacancy_analytics_summary_cached(db_path, reference_skills=reference_skills)
    total_vacs = int(summary["total_active_vacancies"])

    st.info(
        "All charts represent **Observed Provider Coverage** across currently retrieved active "
        "listings in your SQLite workspace — not comprehensive national hiring totals."
    )
    if total_vacs == 0:
        st.warning(
            "No active retrieved vacancies in cache yet. Run a live search in **Recommended For You**, "
            "**Browse IT Jobs**, or **Top Companies** to populate observed India job market charts."
        )
        return

    intern_cnt = sum(
        int(r["vacancy_count"])
        for r in summary["by_employment_type"]
        if r["employment_type"] == "internship"
    )
    remote_cnt = sum(
        int(r["vacancy_count"])
        for r in summary["by_work_mode"]
        if r["work_mode"] == "remote"
    )
    render_kpi_grid(
        [
            KpiCardSpec(label="Observed Active Openings", value=str(total_vacs), note="Active non-expired cache", tone="default"),
            KpiCardSpec(label="Covered Indian Cities", value=str(len(summary["by_city"])), note="Alias-normalized hubs", tone="cyan"),
            KpiCardSpec(label="Internships Observed", value=str(intern_cnt), note="Explicit internship signals", tone="emerald"),
            KpiCardSpec(label="Remote India Eligible", value=str(remote_cnt), note="Remote work mode", tone="amber"),
        ]
    )

    fig_map = build_india_city_map_figure(summary["by_city"])
    if fig_map is not None:
        st.plotly_chart(fig_map, use_container_width=True)

    c1, c2 = st.columns(2, gap="medium")
    with c1:
        fig_cities = build_admin_bar_figure(
            summary["by_city"][:12],
            label_key="city",
            value_key="vacancy_count",
            title="Observed Listings by Indian City / Hub",
            xaxis_title="City",
            yaxis_title="Observed Vacancies",
        )
        if fig_cities is not None:
            st.plotly_chart(fig_cities, use_container_width=True)
    with c2:
        fig_skills = build_admin_bar_figure(
            summary["top_requested_skills"][:12],
            label_key="skill_name",
            value_key="vacancy_count",
            title="Most Requested Technical Skills (Observed Coverage)",
            xaxis_title="Skill",
            yaxis_title="Postings Mentioning Skill",
            color="#10B981",
        )
        if fig_skills is not None:
            st.plotly_chart(fig_skills, use_container_width=True)

    c3, c4 = st.columns(2, gap="medium")
    with c3:
        fig_comp = build_admin_bar_figure(
            summary["by_company"][:10],
            label_key="company_name",
            value_key="vacancy_count",
            title="Companies with Most Retrieved Vacancies",
            xaxis_title="Employer",
            yaxis_title="Observed Listings",
            color="#9333EA",
        )
        if fig_comp is not None:
            st.plotly_chart(fig_comp, use_container_width=True)
    with c4:
        cached_all = list_cached_vacancies(db_path, limit=250)
        fig_exp = build_experience_level_distribution_figure(cached_all)
        if fig_exp is not None:
            st.plotly_chart(fig_exp, use_container_width=True)

    fig_snap = build_snapshot_timeline_figure(summary["by_snapshot_date"])
    if fig_snap is not None:
        st.plotly_chart(fig_snap, use_container_width=True)


@st.fragment
def _render_application_tracker_fragment(
    db_path_str: str,
    user: AuthenticatedUser,
) -> None:
    """Manage user-saved jobs and track job application statuses cleanly."""
    db_path = resolve_cached_db_target(db_path_str)
    flash_app = st.session_state.pop("careerlens_app_tracker_flash", None)
    if flash_app:
        st.success(str(flash_app))

    tracker_slot = st.empty()
    tracker_slot.markdown(build_skeleton_cards_html(3), unsafe_allow_html=True)
    tracker_bundle = load_user_workspace_bundle(
        db_path,
        actor=user,
        target_user_id=user.id,
        include_applications=True,
        include_saved_jobs=True,
        include_notifications=(user.role != "admin"),
    )
    if user.role != "admin":
        set_request_scoped_notifications(db_path, user, tracker_bundle["notifications"])
    apps = tracker_bundle["applications"]
    saved = tracker_bundle["saved_jobs"]
    tracker_slot.empty()

    st.subheader(f"Application Pipeline Tracker ({len(apps)})")
    status_opts = ["Saved", "Applied", "Interview scheduled", "Offer received", "Rejected"]
    if not apps:
        st.info(
            "No saved jobs or tracked applications yet. Click **Save Job** on any verified listing "
            "above to start tracking."
        )
    else:
        for app_row in apps:
            aid = int(app_row["id"])
            applied_meta = (
                f" · Applied: {str(app_row['applied_at'])[:10]}"
                if app_row.get("applied_at")
                else ""
            )
            app_logo = build_company_logo_badge(str(app_row["company_name"]), size_px=48)
            st.markdown(
                '<div class="cl-card" style="padding:0.85rem 1rem;">'
                '<div class="cl-card-header">'
                f'<div style="display:flex;align-items:center;gap:0.75rem;min-width:0;flex:1 1 240px;">{app_logo}'
                '<div style="min-width:0;">'
                f"<strong>{esc(app_row['job_title'])}</strong>"
                f'<div class="cl-kpi-note">{esc(app_row["company_name"])} &middot; '
                f"{esc(app_row['location_raw'])} &middot; "
                f"Source: {esc(app_row['source_name'])}{esc(applied_meta)}</div>"
                "</div></div>"
                f'<span class="cl-badge cl-badge-cyan">{esc(app_row["status"])}</span>'
                "</div>"
                "</div>",
                unsafe_allow_html=True,
            )
            c_s, c_n, c_b = st.columns([2, 3, 1], vertical_alignment="bottom")
            with c_s:
                cur_s = str(app_row["status"])
                new_s = st.selectbox(
                    "Status",
                    options=status_opts,
                    index=status_opts.index(cur_s) if cur_s in status_opts else 0,
                    key=f"cl_app_st_{aid}",
                )
            with c_n:
                new_n = st.text_input(
                    "Application Notes",
                    value=str(app_row.get("notes") or ""),
                    max_chars=400,
                    key=f"cl_app_note_{aid}",
                )
            with c_b:
                if st.button("Update", key=f"cl_app_upd_{aid}", use_container_width=True):
                    update_job_application_status(
                        db_path,
                        actor=user,
                        application_id=aid,
                        status=new_s,
                        notes=new_n,
                    )
                    st.session_state["careerlens_app_tracker_flash"] = (
                        f"Updated '{app_row['job_title']}' -> {new_s}."
                    )
                    st.rerun()

    if saved:
        st.subheader(f"Saved Listings ({len(saved)})")
        for s_row in saved:
            sid = int(s_row["id"])
            c_info, c_rm = st.columns([5, 1], vertical_alignment="center")
            with c_info:
                saved_logo = build_company_logo_badge(str(s_row["company_name"]), size_px=48)
                apply_href = str(s_row.get("redirect_url") or "")
                link_part = (
                    f' &middot; <a class="cl-vacancy-link" href="{esc(apply_href)}" '
                    'target="_blank" rel="noopener noreferrer"><strong>Apply Link &nearr;</strong></a>'
                    if is_valid_http_url(apply_href)
                    else ""
                )
                st.markdown(
                    '<div class="cl-card" style="padding:0.75rem 1rem;margin-bottom:0.45rem;">'
                    f'<div style="display:flex;align-items:center;gap:0.75rem;min-width:0;">{saved_logo}'
                    '<div style="min-width:0;">'
                    f'<div style="font-weight:700;color:#0F172A;">{esc(s_row["title"])}</div>'
                    f'<div class="cl-kpi-note">{esc(s_row["company_name"])} ({esc(s_row["location_raw"])}) '
                    f"&middot; {esc(s_row['salary_text'])}{link_part}</div>"
                    "</div></div></div>",
                    unsafe_allow_html=True,
                )
            with c_rm:
                if st.button("Remove", key=f"cl_rm_saved_{sid}", use_container_width=True):
                    remove_saved_job(db_path, actor=user, saved_job_id=sid)
                    st.session_state["careerlens_app_tracker_flash"] = "Removed saved job."
                    st.rerun()


def render_saved_jobs_page() -> None:
    """Render dedicated Saved Jobs & Application Pipeline Tracker view."""
    settings = get_runtime_settings()
    user = require_page_access(
        get_db_target(settings),
        allowed_roles=("user", "admin"),
        resource="ui:saved-jobs",
    )
    if user is None:
        return

    render_hero(
        title="Saved Jobs & Applications",
        subtitle=(
            "Track bookmarked Indian IT opportunities, update interview milestones, and organize "
            "application notes stored privately in your SQLite workspace."
        ),
        badge_text="Opportunities · Application Tracker",
    )
    _render_application_tracker_fragment(db_target_cache_key(settings), user)


def render_jobs_page() -> None:
    """Render Module 7 simplified student-friendly India IT Job Hunter."""
    settings = get_runtime_settings()
    user = require_page_access(
        get_db_target(settings),
        allowed_roles=("user", "admin"),
        resource="ui:jobs",
    )
    if user is None:
        return

    render_hero(
        title="Indian IT Job Search",
        subtitle=(
            "Search genuine IT jobs and internships across India tailored to your confirmed "
            "skills, experience level, and preferred locations."
        ),
        badge_text="Opportunities · Live India IT Jobs",
    )

    jobs_slot = st.empty()
    jobs_slot.markdown(build_skeleton_cards_html(3), unsafe_allow_html=True)
    prune_expired_vacancies(get_db_target(settings))
    cand_input, cand_meta = _build_candidate_match_context(get_db_target(settings), user)
    jobs_slot.empty()
    candidate_skills = cand_meta["skills"]
    profile = cand_meta["profile"]
    raw_role = cand_meta["top_roles"][0] if cand_meta["top_roles"] else ""
    suggested_kw = strip_internal_role_suffix(raw_role)
    if not suggested_kw and candidate_skills:
        suggested_kw = normalize_job_search_keywords(
            "", confirmed_skills=candidate_skills
        )[0]
    db_str = db_target_cache_key(settings)
    version_key = active_dataset_version_tag(load_active_dataset_cached(db_str))
    ref_skills = [
        str(s["preferred_label"])
        for s in load_active_skills_cached(db_str, version_key, limit=1200)
    ]

    location_options = ["All India", *INDIAN_IT_HUBS, "Remote"]
    prof_city = str(profile.get("preferred_city") or "")
    default_loc_idx = location_options.index(prof_city) if prof_city in location_options else 0

    cat_options = ["All", *IT_CATEGORY_NAMES]
    prof_cat = str(profile.get("target_category_name") or "")
    default_cat_idx = cat_options.index(prof_cat) if prof_cat in cat_options else 0

    exp_options = ["All Levels", "Internship", "Fresher", "Junior", "Mid", "Senior"]
    prof_exp = str(profile.get("experience_level") or "").strip().title()
    default_exp_idx = exp_options.index(prof_exp) if prof_exp in exp_options else 0

    active_job_tab = render_lazy_tabs(
        [
            "Search Jobs",
            "Recommended For You",
            "Internships & Fresher Jobs",
            "Top Companies",
            "India Job Market",
            "Saved Jobs & Applications",
        ],
        key="cl_jobs_active_tab",
        label="Jobs sections",
    )

    if active_job_tab == "Search Jobs":
        with st.form("cl_job_search_form", clear_on_submit=False):
            c1, c2, c3 = st.columns([2, 1, 1])
            with c1:
                keywords = st.text_input(
                    "Job Title or Technical Skills",
                    value=suggested_kw,
                    key="cl_job_keywords",
                    placeholder="e.g. Backend Developer, Python, Java, React, AI/ML Intern",
                )
            with c2:
                location_opt = st.selectbox(
                    "Preferred City",
                    options=location_options,
                    index=default_loc_idx,
                    key="cl_job_location",
                )
            with c3:
                category_opt = st.selectbox(
                    "IT Career Category",
                    options=cat_options,
                    index=default_cat_idx,
                    key="cl_job_category",
                )

            c4, c5, c6, c7 = st.columns(4)
            with c4:
                exp_opt = st.selectbox(
                    "Experience Level",
                    options=exp_options,
                    index=default_exp_idx,
                    key="cl_job_exp_filter",
                )
            with c5:
                emp_opt = st.selectbox(
                    "Job Type",
                    options=["All Types", "Internship", "Full-time", "Contract"],
                    index=1 if exp_opt == "Internship" else 0,
                    key="cl_job_emp_filter",
                )
            with c6:
                mode_opt = st.selectbox(
                    "Work Mode",
                    options=["All Modes", "Remote", "Hybrid", "On-site"],
                    index=1 if location_opt == "Remote" else 0,
                    key="cl_job_mode_filter",
                )
            with c7:
                sort_opt = st.selectbox(
                    "Sort By",
                    options=["Relevance", "Latest"],
                    index=0,
                    key="cl_job_sort_by",
                )

            submitted = st.form_submit_button(
                "Search Jobs",
                type="primary",
                use_container_width=True,
            )

        if submitted:
            st.session_state["cl_live_browse_result_page"] = 1
            eff_kw, eff_loc, eff_cat = resolve_effective_search_params(
                keywords=keywords,
                location=location_opt,
                category=category_opt,
                confirmed_skills=candidate_skills,
            )
            remote_requested = (
                mode_opt == "Remote" or location_opt == "Remote" or eff_loc == "Remote"
            )
            query = JobSearchQuery(
                keywords=eff_kw,
                location="" if eff_loc == "Remote" else eff_loc,
                category=eff_cat,
                page=1,
                results_per_page=20,
                remote_only=remote_requested,
            )
            with wifi_loading_overlay():
                manager = _get_job_search_manager(settings)
                outcome = manager.search_jobs(
                    get_db_target(settings),
                    query,
                    provider_mode="auto",
                    include_remote_supplement=remote_requested or not eff_loc,
                    bypass_cache=False,
                )
                # Expand cleanly using normalized role/skill keywords if narrow non-company query returned few jobs
                matched_search_emp = match_employer_from_text(eff_kw)
                if (
                    matched_search_emp is None
                    and outcome.status in {"live", "cached", "no_results"}
                    and len(outcome.vacancies) < 5
                    and eff_kw
                ):
                    alt_terms = normalize_job_search_keywords(
                        eff_kw,
                        category=eff_cat,
                        confirmed_skills=candidate_skills,
                    )
                    merged_vacs = list(outcome.vacancies)
                    merged_providers = list(outcome.providers_queried)
                    merged_attrs = list(outcome.attributions)
                    seen_kws = {eff_kw.strip().lower()}
                    for alt_kw in alt_terms[1:3]:
                        alt_clean = alt_kw.strip()
                        if not alt_clean or alt_clean.lower() in seen_kws:
                            continue
                        seen_kws.add(alt_clean.lower())
                        if len(merged_vacs) >= 12:
                            break
                        alt_out = manager.search_jobs(
                            get_db_target(settings),
                            query.model_copy(update={"keywords": alt_clean}),
                            provider_mode="auto",
                            include_remote_supplement=remote_requested,
                            bypass_cache=False,
                        )
                        if alt_out.vacancies:
                            merged_vacs.extend(alt_out.vacancies)
                            for pq in alt_out.providers_queried:
                                if pq not in merged_providers:
                                    merged_providers.append(pq)
                            for pa in alt_out.attributions:
                                if pa not in merged_attrs:
                                    merged_attrs.append(pa)
                    if merged_vacs:
                        unique_merged, dup_cnt = deduplicate_vacancies(merged_vacs)
                        outcome = outcome.model_copy(
                            update={
                                "status": "live" if any(True for _ in unique_merged) else outcome.status,
                                "vacancies": unique_merged,
                                "duplicates_removed": outcome.duplicates_removed + dup_cnt,
                                "providers_queried": tuple(merged_providers),
                                "attributions": tuple(merged_attrs),
                            }
                        )
            st.session_state[SESSION_LAST_JOB_OUTCOME] = outcome.model_dump()

        raw_outcome = st.session_state.get(SESSION_LAST_JOB_OUTCOME)
        searched_kw = str(st.session_state.get("cl_job_keywords") or "")
        searched_emp = match_employer_from_text(searched_kw)
        if isinstance(raw_outcome, dict):
            parsed_outcome = JobSearchOutcome.model_validate(raw_outcome)
            if searched_emp is not None and not searched_emp.feed_provider:
                p_c1, p_c2 = st.columns([3, 1], vertical_alignment="center")
                with p_c1:
                    st.info(f"**{searched_emp.company_name} Official Careers:** {searched_emp.integration_note}")
                with p_c2:
                    st.link_button(
                        f"{searched_emp.company_name} Careers",
                        searched_emp.career_portal_url,
                        use_container_width=True,
                    )
            _render_outcome_results(
                parsed_outcome,
                candidate_skills=candidate_skills,
                reference_skills=ref_skills,
                sort_by=sort_opt,
                exp_filter=exp_opt,
                emp_filter=emp_opt,
                mode_filter=mode_opt,
                cand_input=cand_input,
                db_path=get_db_target(settings),
                user=user,
                key_prefix="live_browse",
            )
        else:
            st.info("Choose your career role, skills, and city above, then click **Search Jobs**.")

    elif active_job_tab == "Recommended For You":
        _render_recommended_jobs_tab(
            settings=settings,
            user=user,
            reference_skills=ref_skills,
            candidate_context=(cand_input, cand_meta),
            prune_already_done=True,
        )

    elif active_job_tab == "Internships & Fresher Jobs":
        _render_internships_fresher_tab(
            settings=settings,
            user=user,
            reference_skills=ref_skills,
            candidate_context=(cand_input, cand_meta),
        )

    elif active_job_tab == "Top Companies":
        _render_top_companies_tab(
            settings=settings,
            user=user,
            cand_input=cand_input,
            reference_skills=ref_skills,
            prune_already_done=True,
        )

    elif active_job_tab == "India Job Market":
        _render_india_market_tab(
            db_path=get_db_target(settings),
            reference_skills=ref_skills,
            prune_already_done=True,
        )

    elif active_job_tab == "Saved Jobs & Applications":
        _render_application_tracker_fragment(db_target_cache_key(settings), user)
