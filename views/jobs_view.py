"""Module 7: Live & Cached Indian IT Job Search with Provenance, Skill Match & Salary Gates."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import streamlit as st

from careerlens.config import AppSettings
from careerlens.constants import INDIAN_IT_HUBS, IT_CATEGORY_NAMES
from careerlens.db.repositories import (
    get_resume_extraction,
    get_user_career_profile,
    list_active_skills,
    list_job_applications,
    list_learning_roadmap_items,
    list_saved_jobs,
    list_user_recommendations,
    list_user_resumes,
    remove_saved_job,
    save_user_job,
    update_job_application_status,
)
from careerlens.providers.base import JobSearchQuery, NormalizedVacancy, is_valid_http_url
from careerlens.providers.manager import (
    JobSearchManager,
    JobSearchOutcome,
    list_cached_vacancies,
    score_vacancy_skill_gaps,
    score_vacancy_skill_overlap,
)
from careerlens.security.auth import AuthenticatedUser
from careerlens.ui.components import (
    KpiCardSpec,
    build_vacancy_card_html,
    esc,
    format_verified_salary,
    render_hero,
    render_kpi_grid,
)
from careerlens.ui.runtime import (
    SESSION_LAST_JOB_OUTCOME,
    get_runtime_settings,
    require_page_access,
)


def _get_job_search_manager(settings: AppSettings) -> JobSearchManager:
    """Instantiate JobSearchManager (isolated seam for deterministic testing)."""
    return JobSearchManager(settings)


def _gather_candidate_skills(db_path: Path, user: AuthenticatedUser) -> list[str]:
    """Collect normalized user skills from latest resume, profile, and completed roadmap."""
    collected: list[str] = []
    seen_low: set[str] = set()

    def _add(raw: object) -> None:
        cleaned = " ".join(str(raw or "").strip().split())
        if cleaned and cleaned.casefold() not in seen_low:
            seen_low.add(cleaned.casefold())
            collected.append(cleaned)

    resumes = list_user_resumes(db_path, actor=user, target_user_id=user.id)
    for res in resumes:
        if res["extraction_status"] == "success":
            ext = get_resume_extraction(db_path, actor=user, resume_id=int(res["id"]))
            if ext:
                for sk in ext.get("extracted_skills") or []:
                    _add(sk.get("display_name") or sk.get("canonical_label"))
            break

    profile = get_user_career_profile(db_path, actor=user, target_user_id=user.id)
    for sk in profile.get("self_assessed_skills") or []:
        _add(sk)

    for item in list_learning_roadmap_items(db_path, actor=user, target_user_id=user.id):
        if item.get("status") == "completed":
            _add(item.get("skill_name"))

    return collected


def _is_internship_or_fresher(vac: NormalizedVacancy) -> bool:
    hay = f"{vac.title} {vac.contract_type or ''} {vac.description_snippet}".lower()
    return any(tok in hay for tok in ("intern", "fresher", "trainee", "graduate", "apprentice"))


def _render_outcome_results(
    outcome: JobSearchOutcome,
    *,
    verified_salary_only: bool,
    candidate_skills: Sequence[str],
    reference_skills: Sequence[str] = (),
    sort_by_skill_match: bool,
    intern_only: bool = False,
    db_path: Path | None = None,
    user: AuthenticatedUser | None = None,
) -> None:
    """Render live/cached/fallback banners, attributions, skill overlap & vacancy cards."""
    if outcome.status == "live":
        st.success(outcome.status_message)
    elif outcome.status == "cached":
        st.info(outcome.status_message)
    elif outcome.status in {"unconfigured_fallback", "provider_error_fallback"}:
        st.warning(outcome.status_message)
    else:
        st.info(outcome.status_message)

    if outcome.attributions:
        links = []
        for attr in outcome.attributions:
            text = esc(attr.get("text") or "External Job Provider")
            url = str(attr.get("url") or "")
            if is_valid_http_url(url):
                links.append(
                    f'<a class="cl-vacancy-link" href="{esc(url)}" '
                    f'target="_blank" rel="noopener noreferrer">{text}</a>'
                )
            else:
                links.append(text)
        st.markdown(
            '<div class="cl-disclaimer">Provider Attribution: '
            + " &middot; ".join(links)
            + "</div>",
            unsafe_allow_html=True,
        )

    vacancies: list[NormalizedVacancy] = [
        v
        for v in outcome.vacancies
        if (not verified_salary_only or (v.salary_verified and v.salary_currency == "INR"))
        and (not intern_only or _is_internship_or_fresher(v))
    ]

    if not vacancies:
        if outcome.vacancies and verified_salary_only:
            st.info(
                "Returned listings did not include verified INR annual salary bounds, so all "
                "items were filtered out cleanly. Uncheck 'Verified INR salaries only' to view "
                "listings with omitted salary metadata."
            )
        elif outcome.status in {"unconfigured_fallback", "provider_error_fallback", "no_results"}:
            st.caption(
                "CareerLens never generates placeholder or mock vacancies when live providers "
                "are unconfigured or return no matches."
            )
        return

    scored_pairs = [
        (
            vac,
            score_vacancy_skill_overlap(vac, candidate_skills),
            score_vacancy_skill_gaps(vac, candidate_skills, reference_skills),
        )
        for vac in vacancies
    ]
    if sort_by_skill_match and candidate_skills:
        scored_pairs.sort(key=lambda pair: (-len(pair[1]), pair[0].title.casefold()))

    freshness_label = "CACHED REAL SNAPSHOT" if outcome.cache_hit else "LIVE API RESPONSE"
    meta_bits = [freshness_label]
    if outcome.fetched_at:
        meta_bits.append(f"Fetched: {outcome.fetched_at}")
    if outcome.duplicates_removed > 0:
        meta_bits.append(f"{outcome.duplicates_removed} cross-provider duplicate(s) removed")
    if outcome.total_available is not None:
        meta_bits.append(f"Upstream total estimate: {outcome.total_available}")
    st.caption(f"Showing {len(scored_pairs)} genuine listing(s) · {' · '.join(meta_bits)}")

    for idx, (vac, matched, missing) in enumerate(scored_pairs):
        st.markdown(
            build_vacancy_card_html(
                vac,
                matched_skills=matched,
                missing_skills=missing,
                freshness_label=freshness_label,
            ),
            unsafe_allow_html=True,
        )
        if db_path is not None and user is not None:
            pct = (
                round((len(matched) / max(1, len(candidate_skills))) * 100.0, 1)
                if candidate_skills
                else 0.0
            )
            if st.button(
                f"Save Job: {vac.title[:40]}",
                key=f"cl_save_job_{idx}_{vac.dedup_hash[:10]}",
            ):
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
                    redirect_url=vac.redirect_url,
                    salary_text=format_verified_salary(vac),
                    skill_match_pct=pct,
                )
                st.success(f"Saved '{vac.title}' to Saved Jobs & Application Tracker.")


@st.fragment
def _render_cached_browser_fragment(
    db_path_str: str,
    candidate_skills: Sequence[str],
    reference_skills: Sequence[str] = (),
) -> None:
    """Browse active previously fetched vacancies locally without API calls."""
    col1, col2, col3 = st.columns([2, 2, 1])
    with col1:
        kw = st.text_input("Filter Cached Keywords", key="cl_cached_kw")
    with col2:
        city = st.selectbox(
            "City / Hub",
            options=["All", *INDIAN_IT_HUBS, "Remote (India-Eligible)"],
            key="cl_cached_city",
        )
    with col3:
        remote_only = st.checkbox("Remote only", value=False, key="cl_cached_remote")
    verified_only = st.checkbox(
        "Verified INR salaries only",
        value=False,
        key="cl_cached_verified",
    )

    items = list_cached_vacancies(
        Path(db_path_str),
        keywords=kw or None,
        city=None if city == "All" else city,
        remote_only=remote_only,
        verified_salary_only=verified_only,
        limit=50,
    )
    if not items:
        st.info("No active cached vacancies match your local filter criteria.")
        return
    st.caption(f"Found {len(items)} active cached real vacancy card(s) in SQLite.")
    for vac in items:
        matched = score_vacancy_skill_overlap(vac, candidate_skills)
        missing = score_vacancy_skill_gaps(vac, candidate_skills, reference_skills)
        st.markdown(
            build_vacancy_card_html(
                vac,
                matched_skills=matched,
                missing_skills=missing,
                freshness_label="CACHED REAL SNAPSHOT",
            ),
            unsafe_allow_html=True,
        )


@st.fragment
def _render_application_tracker_fragment(
    db_path_str: str,
    user: AuthenticatedUser,
) -> None:
    """Manage user-saved jobs and track job application statuses cleanly."""
    db_path = Path(db_path_str)
    flash_app = st.session_state.pop("careerlens_app_tracker_flash", None)
    if flash_app:
        st.success(str(flash_app))

    apps = list_job_applications(db_path, actor=user, target_user_id=user.id)
    saved = list_saved_jobs(db_path, actor=user, target_user_id=user.id)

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
            st.markdown(
                '<div class="cl-card" style="padding:0.85rem 1rem;">'
                '<div class="cl-card-header">'
                f"<strong>{esc(app_row['job_title'])}</strong>"
                f'<span class="cl-badge cl-badge-cyan">{esc(app_row["status"])}</span>'
                "</div>"
                f'<div class="cl-kpi-note">{esc(app_row["company_name"])} &middot; '
                f"{esc(app_row['location_raw'])} &middot; "
                f"Source: {esc(app_row['source_name'])}</div>"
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
                st.markdown(
                    f"**{s_row['title']}** — {s_row['company_name']} ({s_row['location_raw']}) · "
                    f"{s_row['salary_text']}"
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
        settings.db_path,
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
    _render_application_tracker_fragment(str(settings.db_path), user)


def render_jobs_page() -> None:
    """Render Module 7 Indian IT Job Search interface."""
    settings = get_runtime_settings()
    user = require_page_access(
        settings.db_path,
        allowed_roles=("user", "admin"),
        resource="ui:jobs",
    )
    if user is None:
        return

    render_hero(
        title="Indian IT Job Search",
        subtitle=(
            "Query verified Indian IT job providers with SQLite caching, cross-provider "
            "deduplication, candidate skill-overlap scoring, and verified-INR salary gating. "
            "Live API responses and cached real snapshots are clearly badged — never fabricated."
        ),
        badge_text="Module 7 · Zero-Fabrication Job Feed",
    )

    adzuna_status = "Configured" if settings.has_adzuna_credentials else "API Keys Unset"
    jooble_status = "Configured" if settings.has_jooble_credentials else "API Key Unset"
    render_kpi_grid(
        [
            KpiCardSpec(
                label="Adzuna India (IN)",
                value=adzuna_status,
                note="Primary India city IT hub feed",
                tone="emerald" if settings.has_adzuna_credentials else "amber",
            ),
            KpiCardSpec(
                label="Jooble India",
                value=jooble_status,
                note="Secondary India REST feed",
                tone="emerald" if settings.has_jooble_credentials else "amber",
            ),
            KpiCardSpec(
                label="JobsForce India & Remotive",
                value="Ready (Zero-Key)",
                note="Public Indian IT & Remote IT feeds",
                tone="cyan",
            ),
            KpiCardSpec(
                label="Salary & Data Integrity",
                value="Verified Only",
                note="Predicted salaries & fake samples suppressed",
                tone="default",
            ),
        ]
    )

    if not settings.has_adzuna_credentials and not settings.has_jooble_credentials:
        st.warning(
            "Adzuna India (`ADZUNA_APP_ID` / `ADZUNA_APP_KEY`) and Jooble India (`JOOBLE_API_KEY`) "
            "credentials are not configured in `.env` or `.streamlit/secrets.toml`. "
            "Switch Provider Mode to `jobsforce` (free India IT listings) or `remotive` "
            "(remote IT), or enable the Remotive supplement below."
        )

    profile = get_user_career_profile(settings.db_path, actor=user, target_user_id=user.id)
    candidate_skills = _gather_candidate_skills(settings.db_path, user)

    resumes = list_user_resumes(settings.db_path, actor=user, target_user_id=user.id)
    suggested_kw = ""
    for res in resumes:
        if res["extraction_status"] == "success":
            recs = list_user_recommendations(
                settings.db_path,
                actor=user,
                resume_id=int(res["id"]),
            )
            if recs:
                suggested_kw = str(recs[0]["occupation_title"])
            break

    location_options = ["All India", *INDIAN_IT_HUBS, "Remote"]
    prof_city = str(profile.get("preferred_city") or "")
    default_loc_idx = location_options.index(prof_city) if prof_city in location_options else 0

    cat_options = ["All", *IT_CATEGORY_NAMES]
    prof_cat = str(profile.get("target_category_name") or "")
    default_cat_idx = cat_options.index(prof_cat) if prof_cat in cat_options else 0

    tab_search, tab_cached, tab_tracker = st.tabs(
        [
            "Live Provider Search",
            "Cached Stored Vacancies",
            "Saved Jobs & Application Tracker",
        ]
    )

    with tab_search:
        with st.form("cl_job_search_form", clear_on_submit=False):
            c1, c2, c3 = st.columns([2, 1, 1])
            with c1:
                keywords = st.text_input(
                    "Keywords / Role / Tech Stack",
                    value=suggested_kw,
                    key="cl_job_keywords",
                    placeholder="e.g. Python, Backend Developer, DevOps, React",
                )
            with c2:
                location_opt = st.selectbox(
                    "India Hub / Location",
                    options=location_options,
                    index=default_loc_idx,
                    key="cl_job_location",
                )
            with c3:
                category_opt = st.selectbox(
                    "IT Category",
                    options=cat_options,
                    index=default_cat_idx,
                    key="cl_job_category",
                )

            c4, c5, c6 = st.columns([1, 1, 1])
            with c4:
                provider_mode = st.selectbox(
                    "Provider Mode",
                    options=["auto", "jobsforce", "remotive", "adzuna", "jooble"],
                    index=0,
                    key="cl_job_provider",
                )
            with c5:
                page_num = int(
                    st.number_input(
                        "Page",
                        min_value=1,
                        max_value=50,
                        value=1,
                        step=1,
                        key="cl_job_page",
                    )
                )
            with c6:
                per_page = int(
                    st.selectbox(
                        "Results Per Page",
                        options=[10, 20, 30],
                        index=1,
                        key="cl_job_per_page",
                    )
                )

            c7, c8, c9, c10, c11, c12 = st.columns(6)
            with c7:
                include_remote = st.checkbox(
                    "Remotive auto supplement",
                    value=False,
                    key="cl_job_include_remote",
                )
            with c8:
                remote_only = st.checkbox("Remote only", value=False, key="cl_job_remote_only")
            with c9:
                intern_only = st.checkbox(
                    "Internships & Fresher",
                    value=False,
                    key="cl_job_intern_only",
                )
            with c10:
                verified_only = st.checkbox(
                    "Verified INR salaries only",
                    value=False,
                    key="cl_job_verified_salary",
                )
            with c11:
                sort_skill = st.checkbox(
                    "Sort by skill match",
                    value=bool(candidate_skills),
                    key="cl_job_sort_skill",
                )
            with c12:
                bypass_cache = st.checkbox(
                    "Bypass cache",
                    value=False,
                    key="cl_job_bypass_cache",
                )

            submitted = st.form_submit_button(
                "Search Indian IT Jobs",
                type="primary",
                use_container_width=True,
            )

        if submitted:
            query_location = "" if location_opt == "All India" else location_opt
            query = JobSearchQuery(
                keywords=keywords.strip(),
                location=query_location,
                category=None if category_opt == "All" else category_opt,
                page=page_num,
                results_per_page=per_page,
                remote_only=remote_only or location_opt == "Remote",
            )
            with st.spinner("Querying verified job providers and SQLite cache..."):
                manager = _get_job_search_manager(settings)
                outcome = manager.search_jobs(
                    settings.db_path,
                    query,
                    provider_mode=provider_mode,  # type: ignore[arg-type]
                    include_remote_supplement=include_remote,
                    bypass_cache=bypass_cache,
                )
            st.session_state[SESSION_LAST_JOB_OUTCOME] = outcome.model_dump()

        raw_outcome = st.session_state.get(SESSION_LAST_JOB_OUTCOME)
        ref_skills = [
            str(s["preferred_label"]) for s in list_active_skills(settings.db_path, limit=250)
        ]
        if isinstance(raw_outcome, dict):
            parsed_outcome = JobSearchOutcome.model_validate(raw_outcome)
            _render_outcome_results(
                parsed_outcome,
                verified_salary_only=verified_only,
                candidate_skills=candidate_skills,
                reference_skills=ref_skills,
                sort_by_skill_match=sort_skill,
                intern_only=intern_only,
                db_path=settings.db_path,
                user=user,
            )
        else:
            st.info("Configure your filters above and click **Search Indian IT Jobs** to query.")

    with tab_cached:
        ref_skills_cached = [
            str(s["preferred_label"]) for s in list_active_skills(settings.db_path, limit=250)
        ]
        _render_cached_browser_fragment(
            str(settings.db_path),
            candidate_skills,
            reference_skills=ref_skills_cached,
        )

    with tab_tracker:
        _render_application_tracker_fragment(str(settings.db_path), user)
