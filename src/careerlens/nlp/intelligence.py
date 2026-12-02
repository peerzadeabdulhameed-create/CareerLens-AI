"""Explainable Career Readiness Score, Skill Priority Engine, Comparison & Resume Coach."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from careerlens.config import AppSettings
from careerlens.db.connection import get_connection
from careerlens.db.repositories import get_occupation_detail
from careerlens.nlp.ai_coach import CoachReply, generate_coach_reply
from careerlens.nlp.matcher import OccupationRecommendation
from careerlens.nlp.resume_parser import count_words
from careerlens.nlp.roadmap import lookup_official_learning_resource
from careerlens.nlp.skill_extractor import (
    ResumeExtractionResult,
    SkillMatchRule,
    extract_certifications_and_projects,
    extract_contact_signals,
    extract_skills,
    extract_structured_projects,
    segment_resume_lines,
)
from careerlens.providers.base import NormalizedVacancy
from careerlens.security.audit import utc_now_iso

READINESS_DISCLAIMER = (
    "Career Readiness Score (0–100) summarizes skill alignment, project/experience signals, "
    "and resume completeness. It is NOT a hiring probability or employer guarantee."
)


class ReadinessFactor(BaseModel):
    """Single transparent scoring factor contributing to Career Readiness."""

    model_config = ConfigDict(frozen=True)

    name: str
    weight_pct: float
    raw_score_pct: float
    weighted_points: float
    available: bool
    note: str


class CareerReadinessReport(BaseModel):
    """Complete explainable 0-100 Career Readiness assessment."""

    model_config = ConfigDict(frozen=True)

    score: float
    target_role_title: str
    target_occupation_id: int | None
    factors: tuple[ReadinessFactor, ...]
    strengths: tuple[str, ...]
    improvement_opportunities: tuple[str, ...]
    unavailable_signals: tuple[str, ...]
    explanation_text: str
    computed_at: str
    disclaimer: str = READINESS_DISCLAIMER


class SkillPriorityItem(BaseModel):
    """Classified missing skill card with priority rationale and learning metadata."""

    model_config = ConfigDict(frozen=True)

    skill_name: str
    priority: str  # "High" | "Medium" | "Low"
    priority_tier: str  # "essential" | "optional"
    why_it_matters: str
    relevant_roles: tuple[str, ...]
    recommended_resource_label: str
    recommended_resource_url: str | None
    suggested_duration_hours: int
    market_demand_hits: int = 0


class ResumeImprovementItem(BaseModel):
    """Actionable student-friendly resume improvement item with concrete patterns."""

    model_config = ConfigDict(frozen=True)

    key: str
    priority: str  # "High" | "Medium" | "Optional"
    title: str
    what_is_missing: str
    why_it_matters: str
    how_to_improve: str
    example_before: str
    example_after: str
    target_section: str


class ResumeChecklistItem(BaseModel):
    """Interactive verification checklist item for student-friendly resume review."""

    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    status: str  # "Complete" | "Needs improvement" | "Could not verify" | "Optional"
    detail: str
    target_section: str


class JobDescriptionMatchReport(BaseModel):
    """Optional side-by-side comparison against a pasted real job description."""

    model_config = ConfigDict(frozen=True)

    job_title_hint: str
    jd_word_count: int
    keyword_match_pct: float
    matched_skills: tuple[str, ...]
    missing_skills: tuple[str, ...]
    extracted_jd_skills: tuple[str, ...]
    suggestions: tuple[str, ...]
    disclaimer: str = (
        "Direct comparison between your current resume and the job description text you pasted. "
        "Separate from CareerLens ESCO career matching. Only add skills you genuinely know."
    )


class ResumeImprovementReport(BaseModel):
    """Actionable deterministic resume completeness and structural feedback."""

    model_config = ConfigDict(frozen=True)

    completeness_score: float
    strengths: tuple[str, ...]
    missing_sections: tuple[str, ...]
    missing_keywords: tuple[str, ...]
    improvement_suggestions: tuple[str, ...]
    role_specific_recommendations: tuple[str, ...]
    formatting_notes: tuple[str, ...]
    before_after_examples: tuple[tuple[str, str, str], ...]
    word_count: int = 0
    rating_label: str = "Fair"
    rating_summary: str = ""
    items: tuple[ResumeImprovementItem, ...] = ()
    checklist: tuple[ResumeChecklistItem, ...] = ()
    disclaimer: str = (
        "Internal resume completeness check based on extracted structure and skills — "
        "NOT an employer ATS guarantee. Never fabricate skills or unverified metrics."
    )


def compute_career_readiness(
    *,
    extraction: ResumeExtractionResult | None,
    resume_text: str,
    target_rec: OccupationRecommendation | dict[str, Any] | None,
    experience_level: str = "fresher",
    self_assessed_skills: Sequence[str] = (),
    assessments: Sequence[dict[str, Any]] = (),
    roadmap_items: Sequence[dict[str, Any]] = (),
) -> CareerReadinessReport:
    """Compute explainable 0-100 Career Readiness without unfairly penalizing students."""
    now_iso = utc_now_iso()
    unavailable: list[str] = []
    strengths: list[str] = []
    improvements: list[str] = []

    if isinstance(target_rec, dict):
        role_title = str(target_rec.get("occupation_title") or "Selected IT Role")
        occ_id = int(target_rec["occupation_id"]) if target_rec.get("occupation_id") else None
        req_cov = float(target_rec.get("essential_coverage") or 0.0)
        opt_cov = float(target_rec.get("optional_coverage") or 0.0)
        missing_ess = list(target_rec.get("missing_essential_skills") or [])
    elif target_rec is not None:
        role_title = target_rec.title
        occ_id = target_rec.occupation_id
        req_cov = float(target_rec.essential_coverage)
        opt_cov = float(target_rec.optional_coverage)
        missing_ess = list(target_rec.missing_essential_skills)
    else:
        role_title = "General India IT Track"
        occ_id = None
        req_cov = 0.0
        opt_cov = 0.0
        missing_ess = []

    # 1. Required (50%) & Optional (15%) skill coverage
    if target_rec is None:
        unavailable.append("No target occupation scored yet (upload a resume or select a goal).")

    # 2. Project evidence (15%)
    projects: tuple[str, ...] = ()
    certs: tuple[str, ...] = ()
    sections: tuple[str, ...] = ()
    if extraction is not None:
        projects = extraction.projects
        certs = extraction.certifications
        sections = extraction.sections_detected
    if not projects and resume_text.strip():
        certs, projects = extract_certifications_and_projects(segment_resume_lines(resume_text))

    proj_count = len(projects)
    if proj_count >= 2:
        proj_score = 1.0
        strengths.append(f"{proj_count} technical project entry(s) documented in resume.")
    elif proj_count == 1:
        proj_score = 0.7
        improvements.append(
            "Add a second applied technical project highlighting measurable outcomes."
        )
    elif "projects" in sections:
        proj_score = 0.6
    else:
        proj_score = 0.25 if (len(self_assessed_skills) >= 3 or assessments) else 0.0
        unavailable.append("No dedicated Projects section detected.")
        improvements.append("Include a Projects section detailing stack, architecture, and impact.")

    # 3. Experience evidence (10%) — student/fresher fair handling
    is_entry = experience_level in {"student", "fresher"}
    has_exp = False
    exp_score = 0.0
    if extraction is not None and extraction.experience.confidence in {"high", "medium"}:
        has_exp = True
        yrs = float(extraction.experience.years_min or 0.0)
        exp_score = 1.0 if yrs >= 1.0 else 0.85
        strengths.append("Verifiable experience/internship timeline detected.")
    elif is_entry:
        # Credit projects/certifications proportionally so freshers aren't unfairly zeroed
        exp_score = min(1.0, max(0.5, 0.5 + 0.25 * min(proj_count, 2)))
        unavailable.append(
            "Formal work experience unstated — student fairness credit applied from projects."
        )
    else:
        exp_score = 0.25 if resume_text.strip() else 0.0
        unavailable.append("Work experience duration unstated.")
        improvements.append("Clarify internship or industry timeline using month/year ranges.")

    # 4. Resume & profile completeness (10%)
    comp_parts = 0.0
    if resume_text.strip():
        comp_parts += 0.35
    if extraction and extraction.skills:
        comp_parts += 0.25
    if extraction and extraction.education:
        comp_parts += 0.20
    if certs or self_assessed_skills or assessments:
        comp_parts += 0.20
    completeness_score = min(1.0, comp_parts)

    # Boost lightly from completed roadmap milestones if tracked
    if roadmap_items:
        done_n = sum(1 for r in roadmap_items if r.get("status") == "completed")
        if done_n > 0:
            strengths.append(f"{done_n} learning roadmap milestone(s) completed.")

    if req_cov >= 0.6:
        strengths.append(f"{req_cov * 100:.0f}% coverage of essential target-role skills.")
    elif missing_ess:
        improvements.append(
            f"Close high-priority essential gaps next: {', '.join(missing_ess[:3])}."
        )

    weights = [
        (
            "Required Skill Coverage",
            50.0,
            req_cov,
            target_rec is not None,
            "ESCO core role overlap",
        ),
        (
            "Optional Skill Coverage",
            15.0,
            opt_cov,
            target_rec is not None,
            "Supplementary growth skills",
        ),
        (
            "Relevant Project Evidence",
            15.0,
            proj_score,
            proj_count > 0 or has_exp,
            "Applied technical builds",
        ),
        (
            "Relevant Experience / Fresher Credit",
            10.0,
            exp_score,
            has_exp or is_entry,
            "Work history or student project parity",
        ),
        (
            "Resume & Profile Completeness",
            10.0,
            completeness_score,
            bool(resume_text.strip()),
            "Sections, education & review",
        ),
    ]

    factors = tuple(
        ReadinessFactor(
            name=n,
            weight_pct=w,
            raw_score_pct=round(raw * 100.0, 1),
            weighted_points=round(w * raw, 2),
            available=avail,
            note=note,
        )
        for n, w, raw, avail, note in weights
    )
    total_score = round(min(100.0, sum(f.weighted_points for f in factors)), 1)

    explanation_text = (
        f"Readiness of {total_score:.1f}/100 for {role_title} combines required skills "
        f"({factors[0].weighted_points:.1f}/50), optional ({factors[1].weighted_points:.1f}/15), "
        f"projects ({factors[2].weighted_points:.1f}/15), experience/student parity "
        f"({factors[3].weighted_points:.1f}/10), and completeness "
        f"({factors[4].weighted_points:.1f}/10)."
    )

    return CareerReadinessReport(
        score=total_score,
        target_role_title=role_title,
        target_occupation_id=occ_id,
        factors=factors,
        strengths=tuple(strengths) or ("Ready to start building your skill baseline.",),
        improvement_opportunities=tuple(improvements)
        or ("Maintain momentum by practicing role-specific projects and interview questions.",),
        unavailable_signals=tuple(unavailable),
        explanation_text=explanation_text,
        computed_at=now_iso,
    )


def classify_missing_skill_priorities(
    db_path: Path,
    *,
    missing_essential: Sequence[str],
    missing_optional: Sequence[str],
    vacancies: Sequence[NormalizedVacancy] = (),
    experience_level: str = "fresher",
    limit: int = 12,
) -> list[SkillPriorityItem]:
    """Classify missing skills into High/Medium/Low priority with market & role signals."""
    role_map: dict[str, list[str]] = {}
    conn = get_connection(db_path, read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT LOWER(s.preferred_label) AS skill_low, o.title
            FROM occupation_skill_map osm
            INNER JOIN skills s ON s.id = osm.skill_id
            INNER JOIN occupations o ON o.id = osm.occupation_id
            INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
            WHERE dv.validation_status = 'active' AND o.is_active = 1;
            """
        ).fetchall()
        for r in rows:
            role_map.setdefault(str(r["skill_low"]), []).append(str(r["title"]))
    finally:
        conn.close()

    vac_corpus = " ".join(f"{v.title} {v.description_snippet}".lower() for v in vacancies)
    items: list[SkillPriorityItem] = []

    def _build(skill_name: str, tier: str) -> SkillPriorityItem:
        low = skill_name.casefold()
        rel_roles = tuple(dict.fromkeys(role_map.get(low, [])))[:4]
        market_hits = vac_corpus.count(low) if vacancies and len(low) >= 3 else 0
        if tier == "essential" and (len(rel_roles) >= 2 or market_hits > 0):
            priority = "High"
            why = (
                f"Core essential requirement across {max(1, len(rel_roles))} active IT role(s)"
                + (
                    f" and referenced in {market_hits} cached job snippet(s)."
                    if market_hits
                    else "."
                )
            )
        elif tier == "essential" or len(rel_roles) >= 3 or market_hits > 0:
            priority = "Medium"
            why = (
                "Important capability that strengthens readiness and broadens IT role eligibility."
            )
        else:
            priority = "Low"
            why = (
                "Optional specialization that strengthens profiles once core essentials are solid."
            )

        ref = lookup_official_learning_resource(skill_name)
        base_hrs = 14 if tier == "essential" else 8
        if experience_level in {"mid", "senior"}:
            base_hrs = max(5, base_hrs - 4)

        return SkillPriorityItem(
            skill_name=skill_name,
            priority=priority,
            priority_tier=tier,
            why_it_matters=why,
            relevant_roles=rel_roles,
            recommended_resource_label=ref[0]
            if ref
            else "Official Documentation / Applied Practice",
            recommended_resource_url=ref[1] if ref else None,
            suggested_duration_hours=base_hrs,
            market_demand_hits=market_hits,
        )

    for sk in missing_essential:
        items.append(_build(sk, "essential"))
    for sk in missing_optional:
        items.append(_build(sk, "optional"))

    rank_order = {"High": 0, "Medium": 1, "Low": 2}
    items.sort(
        key=lambda it: (rank_order[it.priority], -len(it.relevant_roles), it.skill_name.lower())
    )
    return items[: max(1, int(limit))]


def build_career_comparison_table(
    db_path: Path,
    *,
    occupation_ids: Sequence[int],
    user_skills: Sequence[str],
    verified_salary_stats: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Build side-by-side structured comparison rows for 2-3 selected India IT roles."""
    known_low = {s.strip().casefold() for s in user_skills if s.strip()}
    rows: list[dict[str, str]] = []

    for oid in occupation_ids[:3]:
        detail = get_occupation_detail(db_path, int(oid))
        if detail is None:
            continue
        ess = [str(s["preferred_label"]) for s in detail.get("essential_skills") or []]
        opt = [str(s["preferred_label"]) for s in detail.get("optional_skills") or []]
        matched_ess = [s for s in ess if s.casefold() in known_low]
        missing_ess = [s for s in ess if s.casefold() not in known_low]
        cov_pct = (len(matched_ess) / len(ess) * 100.0) if ess else 0.0

        sal_note = "Not available in live verified feed"
        if verified_salary_stats and int(verified_salary_stats.get("verified_count") or 0) > 0:
            sal_note = (
                f"INR {verified_salary_stats['avg_min_inr']:,.0f}–"
                f"{verified_salary_stats['avg_max_inr']:,.0f}/yr (verified IT listings avg)"
            )

        prereqs = ", ".join(ess[:4]) if ess else "Core IT fundamentals"
        rows.append(
            {
                "Career Role": str(detail["title"]),
                "IT Domain": str(detail["category_name"]),
                "Required Essential Skills": ", ".join(ess[:6])
                + (f" (+{len(ess) - 6})" if len(ess) > 6 else ""),
                "Your Essential Alignment": f"{cov_pct:.0f}% ({len(matched_ess)}/{len(ess)})",
                "Top Missing Essential": ", ".join(missing_ess[:5]) or "None",
                "Typical Responsibilities": str(detail["description"])[:160],
                "Learning Prerequisites": prereqs,
                "Growth / Optional Areas": ", ".join(opt[:4]) or "Cross-functional tools",
                "Verified Salary Context": sal_note,
            }
        )
    return rows


def _build_tailored_before_after(
    *,
    item_key: str,
    skills: Sequence[Any],
    structured_projects: Sequence[Any],
    role_title: str | None,
) -> tuple[str, str]:
    """Generate truthful, user-context-grounded structural Before/After examples."""
    skill_names = [
        str(getattr(s, "display_name", "") or getattr(s, "canonical_label", "")).strip()
        for s in skills[:6]
    ]
    skill_str = ", ".join(s for s in skill_names if s) or "Python, SQL, Git"
    top_proj = structured_projects[0] if structured_projects else None

    if item_key == "summary":
        goal = role_title or "entry-level software developer"
        return (
            "Looking for an IT job where I can use my skills.",
            f"Final-year student skilled in {skill_str}. Built hands-on projects and seeking "
            f"{goal} opportunities to apply clean code and problem-solving.",
        )
    if item_key == "projects":
        if top_proj is not None:
            proj_name = str(getattr(top_proj, "title", "Project")).strip()
            techs = ", ".join(getattr(top_proj, "technologies", ())[:4]) or skill_str
            return (
                f"Worked on {proj_name}.",
                f"Built {proj_name} using {techs}; implemented core features, tested edge cases, "
                f"and documented setup & outcomes cleanly.",
            )
        return (
            "Built a web application for college.",
            f"Built a responsive web app using {skill_str} — designed schema, implemented "
            "REST endpoints, and verified flows with automated tests.",
        )
    if item_key == "metrics":
        proj_ref = (
            str(getattr(top_proj, "title", "REST API service")).strip()
            if top_proj is not None
            else "backend module"
        )
        return (
            f"Improved performance of {proj_ref}.",
            f"Built {proj_ref} handling [X records/users] with [N automated tests] "
            "(replace brackets only with metrics you can verify).",
        )
    if item_key == "skills":
        return (
            "Know coding, databases, and tools.",
            f"Technical Skills: {skill_str}.",
        )
    return (
        "Completed B.Tech.",
        "B.Tech in Computer Science & Engineering · [University Name], 2021–2025.",
    )


def analyze_resume_improvements(
    *,
    resume_text: str,
    extraction: ResumeExtractionResult | None,
    target_rec: OccupationRecommendation | dict[str, Any] | None = None,
    experience_level: str = "fresher",
) -> ResumeImprovementReport:
    """Inspect resume structure, skills, projects, and clarity without fabricating facts."""
    text = (resume_text or "").strip()
    word_total = count_words(text)
    tagged = segment_resume_lines(text) if text else []
    secs = set(extraction.sections_detected) if (extraction and extraction.sections_detected) else {
        sec for sec, _ in tagged
    }
    skills = list(extraction.skills) if extraction else []
    projects = list(extraction.projects) if extraction else []
    structured_projects = (
        list(extraction.structured_projects)
        if (extraction and extraction.structured_projects)
        else (list(extract_structured_projects(tagged)) if tagged else [])
    )
    education = list(extraction.education) if extraction else []
    certs = list(extraction.certifications) if extraction else []
    if not certs and tagged:
        derived_certs, derived_projs = extract_certifications_and_projects(tagged)
        certs = list(derived_certs)
        if not projects:
            projects = list(derived_projs)
    contact = (
        extraction.contact_signals
        if (extraction and extraction.contact_signals is not None)
        else (extract_contact_signals(text) if text else None)
    )

    is_entry = experience_level in {"student", "fresher"} or (
        extraction is not None and not extraction.experience.full_time_months
    )
    has_summary = "summary" in secs
    has_skills = ("skills" in secs) or (len(skills) >= 3)
    has_projects = ("projects" in secs) or bool(projects) or bool(structured_projects)
    has_education = ("education" in secs) or bool(education)
    has_experience = (
        "experience" in secs
        or "internships" in secs
        or (
            extraction is not None
            and (
                (extraction.experience.full_time_months or 0) > 0
                or (extraction.experience.internship_months or 0) > 0
                or extraction.experience.confidence in {"high", "medium"}
            )
        )
    )

    missing_secs: list[str] = []
    if not has_summary:
        missing_secs.append("Summary")
    if not has_skills:
        missing_secs.append("Skills")
    if not has_projects:
        missing_secs.append("Projects")
    if not has_education:
        missing_secs.append("Education")
    if not has_experience and not is_entry:
        missing_secs.append("Experience")

    strengths: list[str] = []
    suggestions: list[str] = []
    formatting_notes: list[str] = []
    items: list[ResumeImprovementItem] = []

    role_title: str | None = None
    missing_kw: list[str] = []
    role_recs: list[str] = []
    if target_rec is not None:
        m_ess = (
            target_rec.get("missing_essential_skills")
            if isinstance(target_rec, dict)
            else target_rec.missing_essential_skills
        ) or []
        raw_role = (
            target_rec.get("occupation_title")
            if isinstance(target_rec, dict)
            else target_rec.title
        )
        role_title = str(raw_role or "").strip() or None
        missing_kw = [str(k) for k in list(m_ess)[:8]]
        if missing_kw and role_title:
            role_recs.append(
                f"To strengthen alignment for {role_title}, build hands-on evidence with: "
                f"{', '.join(missing_kw[:4])}."
            )
    if not role_recs:
        role_recs.append(
            "Explore top career matches after confirming skills to see role-specific skill gaps."
        )

    if word_total >= 160:
        strengths.append(f"Readable resume content parsed ({word_total} words).")
    elif word_total > 0:
        suggestions.append(
            f"Resume is brief ({word_total} words); add concise project outcomes and tool details."
        )

    if len(skills) >= 5:
        strengths.append(f"{len(skills)} IT skills identified cleanly.")
    else:
        b_ex, a_ex = _build_tailored_before_after(
            item_key="skills",
            skills=skills,
            structured_projects=structured_projects,
            role_title=role_title,
        )
        msg = "List your core languages, frameworks, and tools under a clear Skills heading."
        suggestions.append(msg)
        items.append(
            ResumeImprovementItem(
                key="add_clear_skills",
                priority="High",
                title="Expand and confirm your Skills section",
                what_is_missing=(
                    f"Only {len(skills)} recognized IT skill(s) were detected automatically."
                ),
                why_it_matters=(
                    "Recruiters and CareerLens matching rely heavily on explicit skill names."
                ),
                how_to_improve="Group real skills you know under Skills (e.g., Python, SQL, Git).",
                example_before=b_ex,
                example_after=a_ex,
                target_section="My Skills",
            )
        )

    if not has_summary:
        b_ex, a_ex = _build_tailored_before_after(
            item_key="summary",
            skills=skills,
            structured_projects=structured_projects,
            role_title=role_title,
        )
        items.append(
            ResumeImprovementItem(
                key="add_summary",
                priority="Medium",
                title="Add a short 2–3 line Summary",
                what_is_missing="No Summary or Objective section was found at the top.",
                why_it_matters="A clear intro tells recruiters your focus area in under 5 seconds.",
                how_to_improve=(
                    "Mention your current year/degree, top 3 skills, and target career role."
                ),
                example_before=b_ex,
                example_after=a_ex,
                target_section="Summary",
            )
        )
    else:
        strengths.append("Clear profile summary included.")

    if has_projects and structured_projects:
        strengths.append(f"{len(structured_projects)} project(s) with technical context detected.")
        weak_proj = [p for p in structured_projects if not p.technologies or not p.summary]
        if weak_proj:
            b_ex, a_ex = _build_tailored_before_after(
                item_key="projects",
                skills=skills,
                structured_projects=structured_projects,
                role_title=role_title,
            )
            items.append(
                ResumeImprovementItem(
                    key="clarify_projects",
                    priority="High" if len(weak_proj) == len(structured_projects) else "Medium",
                    title="Clarify your role & tools in Projects",
                    what_is_missing=(
                        f"{weak_proj[0].title} does not clearly state tools or what you built."
                    ),
                    why_it_matters=(
                        "Hiring managers look for what you built, what tech you used, and why."
                    ),
                    how_to_improve="Add 2 bullets per project: Problem solved + Stack + Result.",
                    example_before=b_ex,
                    example_after=a_ex,
                    target_section="Your Projects",
                )
            )
    elif has_projects:
        strengths.append("Projects section included.")
    else:
        b_ex, a_ex = _build_tailored_before_after(
            item_key="projects",
            skills=skills,
            structured_projects=structured_projects,
            role_title=role_title,
        )
        suggestions.append(
            "Add a Projects section detailing your coursework, personal builds, or capstone."
        )
        items.append(
            ResumeImprovementItem(
                key="add_projects",
                priority="High",
                title="Add 1–2 academic or personal projects",
                what_is_missing="No Projects section was found in your resume.",
                why_it_matters=(
                    "For students and freshers, projects are the strongest proof of skill."
                ),
                how_to_improve=(
                    "Include college, hackathon, or self-built projects with the stack used."
                ),
                example_before=b_ex,
                example_after=a_ex,
                target_section="Your Projects",
            )
        )

    if not has_education:
        b_ex, a_ex = _build_tailored_before_after(
            item_key="education",
            skills=skills,
            structured_projects=structured_projects,
            role_title=role_title,
        )
        suggestions.append(
            "Add your degree, college, and expected graduation year under Education."
        )
        items.append(
            ResumeImprovementItem(
                key="add_education",
                priority="High",
                title="Include clear Education details",
                what_is_missing="Degree or graduation timeline was not clearly detected.",
                why_it_matters="Campus & fresher recruiters filter eligibility by degree and year.",
                how_to_improve="Add degree name, branch, institution, and graduation year cleanly.",
                example_before=b_ex,
                example_after=a_ex,
                target_section="Education",
            )
        )
    else:
        strengths.append("Education qualifications clearly listed.")

    if certs:
        strengths.append(f"{len(certs)} certification(s) verified.")
    else:
        items.append(
            ResumeImprovementItem(
                key="add_certifications",
                priority="Optional",
                title="Add relevant verified certifications (if completed)",
                what_is_missing="No technical certifications or coursework badges detected.",
                why_it_matters=(
                    "Verified NPTEL, AWS, Google, or Coursera certificates boost credibility."
                ),
                how_to_improve="List each completed certificate on its own line with issuer name.",
                example_before="Did online Python course.",
                example_after=(
                    "NPTEL Programming in Python · AWS Cloud Practitioner (Completed 2024)."
                ),
                target_section="Certifications",
            )
        )

    proj_or_exp_text = "\n".join(
        line for sec, line in tagged if sec in {"experience", "internships", "projects"}
    )
    has_quantified_outcomes = bool(
        re.search(
            r"\b\d+(?:\.\d+)?\s*(?:%|ms|s\b|x\b|users?|records?|rows?|tests?|endpoints?|"
            r"queries|requests?|datasets?|accuracy|f1)\b",
            proj_or_exp_text or text,
            re.IGNORECASE,
        )
    )
    if not has_quantified_outcomes and text:
        b_ex, a_ex = _build_tailored_before_after(
            item_key="metrics",
            skills=skills,
            structured_projects=structured_projects,
            role_title=role_title,
        )
        suggestions.append(
            "Where truthful, add measurable scope (e.g., dataset size, test count, API endpoints)."
        )
        items.append(
            ResumeImprovementItem(
                key="add_outcomes",
                priority="Optional",
                title="Show measurable project outcomes (when real)",
                what_is_missing="Bullets describe tasks but show few measurable outcomes or scale.",
                why_it_matters="Numbers help recruiters understand project scope without guessing.",
                how_to_improve="Mention verified facts like dataset rows, tests written, or users.",
                example_before=b_ex,
                example_after=a_ex,
                target_section="Your Projects",
            )
        )

    has_contact_link = contact is not None and (
        contact.has_github or contact.has_portfolio or contact.has_linkedin
    )
    if contact is not None and not has_contact_link:
        items.append(
            ResumeImprovementItem(
                key="add_links",
                priority="Optional",
                title="Add GitHub, LinkedIn, or portfolio links",
                what_is_missing="No GitHub, LinkedIn, or portfolio URL was detected.",
                why_it_matters=(
                    "Recruiters often click GitHub/LinkedIn to verify real student work."
                ),
                how_to_improve="Place clickable profile links neatly in your header.",
                example_before="Name | City",
                example_after="Name · City · github.com/username · linkedin.com/in/username",
                target_section="Header",
            )
        )

    if len(text) > 0 and "\n" not in text:
        formatting_notes.append(
            "Extracted text appears on a single line; check PDF layout or column breaks."
        )
    elif word_total < 60 and text:
        formatting_notes.append(
            "Very few words extracted; avoid hiding key skills inside images or screenshots."
        )

    # Interactive Checklist (student-fair, transparent status labels)
    has_email = bool(contact and contact.has_email)
    has_profile_link = bool(contact and (contact.has_github or contact.has_linkedin))
    contact_status = (
        "Complete"
        if (has_email and has_profile_link)
        else ("Needs improvement" if has_email else "Could not verify")
    )
    checklist: list[ResumeChecklistItem] = [
        ResumeChecklistItem(
            key="chk_contact",
            label="Contact & Profile Links",
            status=contact_status,
            detail=(
                "Email and technical profile link(s) detected."
                if (has_email and has_profile_link)
                else "Include email and a GitHub/LinkedIn link cleanly in your header."
            ),
            target_section="Header",
        ),
        ResumeChecklistItem(
            key="chk_summary",
            label="Career Summary",
            status="Complete" if has_summary else "Needs improvement",
            detail=(
                "Short intro summary detected."
                if has_summary
                else "Add 2–3 lines introducing your skills and target career."
            ),
            target_section="Summary",
        ),
        ResumeChecklistItem(
            key="chk_skills",
            label="Skills Clarity",
            status="Complete" if len(skills) >= 5 else "Needs improvement",
            detail=(
                f"{len(skills)} recognized IT skills detected."
                if len(skills) >= 5
                else "List at least 5 core tools/languages under Skills."
            ),
            target_section="My Skills",
        ),
        ResumeChecklistItem(
            key="chk_education",
            label="Education Details",
            status="Complete" if has_education else "Could not verify",
            detail=(
                f"{len(education)} education entry(s) parsed."
                if education
                else ("Education section detected." if has_education else "Add degree and year.")
            ),
            target_section="Education",
        ),
        ResumeChecklistItem(
            key="chk_projects",
            label="Technical Projects",
            status=(
                "Complete"
                if len(structured_projects) >= 2
                else ("Needs improvement" if has_projects else "Could not verify")
            ),
            detail=(
                f"{len(structured_projects)} project(s) with stack/summary found."
                if structured_projects
                else "Document 1–2 applied builds with technologies used."
            ),
            target_section="Your Projects",
        ),
        ResumeChecklistItem(
            key="chk_experience",
            label="Work Experience / Internships",
            status=(
                "Complete"
                if has_experience
                else ("Optional" if is_entry else "Could not verify")
            ),
            detail=(
                "Verified timeline parsed."
                if has_experience
                else (
                    "Optional for students & freshers — strong projects count fairly."
                    if is_entry
                    else "Add month/year ranges under Work Experience."
                )
            ),
            target_section="Work Experience",
        ),
        ResumeChecklistItem(
            key="chk_certs",
            label="Certifications",
            status="Complete" if certs else "Optional",
            detail=(
                f"{len(certs)} certification(s) listed separately."
                if certs
                else "Optional: add completed NPTEL, AWS, Google, or Coursera certificates."
            ),
            target_section="Certifications",
        ),
    ]

    # Deterministic fair score (never unfairly zeroes students for lacking full-time jobs)
    score = 0.0
    if word_total >= 140:
        score += 22.0
    elif word_total >= 50:
        score += 12.0
    elif word_total > 0:
        score += 5.0
    score += min(28.0, len(skills) * 4.0)
    score += 22.0 if len(structured_projects) >= 2 else (16.0 if has_projects else 0.0)
    score += 15.0 if has_education else 0.0
    score += 7.0 if has_summary else 0.0
    score += 6.0 if (has_experience or is_entry and (has_projects or certs)) else 0.0
    score = round(min(100.0, score), 1)

    if score >= 80.0:
        rating_label = "Strong"
        rating_summary = (
            "Your resume has clear sections, verifiable skills, and strong project proof."
        )
    elif score >= 60.0:
        rating_label = "Good"
        rating_summary = (
            "Your resume has a solid foundation, and a few targeted edits can make it stronger."
        )
    else:
        rating_label = "Fair"
        rating_summary = (
            "Good start — adding clearer skills, project details, and a short summary will help."
        )

    examples = tuple(
        (it.title, it.example_before, it.example_after) for it in items[:4]
    ) or (
        (
            "Project Bullet Structure",
            "Built a web app in Python.",
            "Built a FastAPI + SQLite REST API with parameterized SQL & 15 pytest unit tests.",
        ),
        (
            "Skill Clarity Structure",
            "Worked on coding and databases.",
            "Technical Skills: Python, SQL, PostgreSQL, Docker, Git, REST APIs.",
        ),
    )

    priority_rank = {"High": 0, "Medium": 1, "Optional": 2}
    ordered_items = tuple(sorted(items, key=lambda x: priority_rank.get(x.priority, 3)))

    return ResumeImprovementReport(
        completeness_score=score,
        strengths=tuple(strengths) or ("Readable text parsed cleanly.",),
        missing_sections=tuple(missing_secs),
        missing_keywords=tuple(missing_kw),
        improvement_suggestions=tuple(suggestions)
        or (
            "Resume covers core sections cleanly; tailor project bullets to your target role.",
        ),
        role_specific_recommendations=tuple(role_recs),
        formatting_notes=tuple(formatting_notes)
        or ("No layout or hidden-text issues detected.",),
        before_after_examples=examples,
        word_count=word_total,
        rating_label=rating_label,
        rating_summary=rating_summary,
        items=ordered_items,
        checklist=tuple(checklist),
    )


def compare_resume_against_job_description(
    *,
    resume_text: str,
    extraction: ResumeExtractionResult | None,
    job_description: str,
    vocabulary: Sequence[SkillMatchRule],
) -> JobDescriptionMatchReport:
    """Compare the user's resume against a pasted job description separately from ESCO ranking."""
    jd_clean = (job_description or "").strip()
    jd_words = count_words(jd_clean)
    if not jd_clean or not vocabulary:
        return JobDescriptionMatchReport(
            job_title_hint="Target Job Description",
            jd_word_count=jd_words,
            keyword_match_pct=0.0,
            matched_skills=(),
            missing_skills=(),
            extracted_jd_skills=(),
            suggestions=(
                "Paste a job description to compare required skills against your resume.",
            ),
        )

    first_line = next((ln.strip() for ln in jd_clean.splitlines() if ln.strip()), "Job Description")
    jd_tagged = [("skills", line) for line in jd_clean.splitlines() if line.strip()]
    jd_skills = extract_skills(jd_tagged, tuple(vocabulary))
    jd_labels = tuple(dict.fromkeys(s.display_name for s in jd_skills))

    resume_codes = {s.skill_code for s in extraction.skills} if extraction else set()
    resume_labels = {
        s.canonical_label.casefold() for s in extraction.skills
    } if extraction else set()
    if resume_text.strip() and not resume_codes:
        res_skills = extract_skills(segment_resume_lines(resume_text), tuple(vocabulary))
        resume_codes = {s.skill_code for s in res_skills}
        resume_labels = {s.canonical_label.casefold() for s in res_skills}

    matched: list[str] = []
    missing: list[str] = []
    for sk in jd_skills:
        if sk.skill_code in resume_codes or sk.canonical_label.casefold() in resume_labels:
            if sk.display_name not in matched:
                matched.append(sk.display_name)
        else:
            if sk.display_name not in missing:
                missing.append(sk.display_name)

    denom = len(jd_labels) or 1
    pct = round((len(matched) / denom) * 100.0, 1) if jd_labels else 0.0

    tips: list[str] = []
    if not jd_labels:
        tips.append(
            "No standardized IT skills from the taxonomy matched this text; try pasting the "
            "'Requirements' or 'Skills' section."
        )
    else:
        if missing:
            tips.append(
                f"If you genuinely have hands-on experience with {', '.join(missing[:4])}, "
                "mention them clearly in your Skills or Projects sections."
            )
        if matched:
            tips.append(
                f"Highlight concrete project evidence for matched requirements: "
                f"{', '.join(matched[:4])}."
            )

    return JobDescriptionMatchReport(
        job_title_hint=first_line[:80],
        jd_word_count=jd_words,
        keyword_match_pct=pct,
        matched_skills=tuple(matched),
        missing_skills=tuple(missing),
        extracted_jd_skills=jd_labels,
        suggestions=tuple(tips),
    )


def generate_ai_resume_rewrite(
    *,
    settings: AppSettings,
    consent_external_ai: bool,
    snippet: str,
    target_role: str | None = None,
    skills: Sequence[str] = (),
    db_path: Path | None = None,
) -> CoachReply:
    """Safely rewrite a student's summary or bullet using consented Gemini with honest fallback."""
    clean_snippet = " ".join(snippet.strip().split())[:700]
    role_note = target_role or "entry-level software developer"
    skill_list = ", ".join(s for s in skills[:10] if s) or "listed technical skills"

    prompt = (
        f"Rewrite the student's resume text below to be concise, clear, and action-oriented "
        f"for an aspiring {role_note}. STRICT RULES: Do NOT invent companies, years, degrees, "
        f"tools, or fake metrics that are not in the input. Keep it to 2–3 crisp sentences or "
        f"bullets. Return ONLY the improved suggestion plus 1 short tip.\n\n"
        f"Verified Skills: {skill_list}\n"
        f"Student Text: {clean_snippet}"
    )

    if not settings.has_gemini_credentials or not consent_external_ai:
        improved = (
            f"**Suggested Structure (Local Pattern Helper — External AI not used):**\n"
            f"- Action + Scope: {clean_snippet}\n"
            f"- Tip: State the tools you used (e.g., from {skill_list}) and what problem "
            f"the feature solved without inventing numbers."
        )
        return CoachReply(
            status="consent_required" if settings.has_gemini_credentials else "unconfigured",
            provider_label="Local Pattern Helper (Zero Fabrication)",
            reply_text=improved,
            used_context_summary={"target_role": role_note},
            error_code="consent_required" if settings.has_gemini_credentials else "missing_key",
        )

    return generate_coach_reply(
        settings=settings,
        question=prompt,
        consent_external_ai=True,
        workspace_context={
            "target_role": role_note,
            "skills": list(skills[:10]),
        },
        db_path=db_path,
    )


def summarize_market_skills(
    vacancies: Sequence[NormalizedVacancy],
    vocabulary_labels: Sequence[str],
    *,
    top_n: int = 12,
) -> list[tuple[str, int]]:
    """Count verified IT skills mentioned across live/cached job titles and descriptions."""
    if not vacancies or not vocabulary_labels:
        return []
    counter: Counter[str] = Counter()
    docs = [f"{v.title} {v.description_snippet}".lower() for v in vacancies]
    for label in vocabulary_labels:
        clean = str(label).strip()
        if len(clean) < 2:
            continue
        low = clean.lower()
        hits = sum(1 for d in docs if low in d)
        if hits > 0:
            counter[clean] = hits
    return counter.most_common(top_n)
