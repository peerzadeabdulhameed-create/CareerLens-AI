"""Explainable Resume-to-Vacancy Matching & Hard Eligibility Engine (Separate from Career Alignment)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from careerlens.providers.base import NormalizedVacancy

EligibilityStatus = Literal[
    "Meets published requirements",
    "Some requirements missing",
    "Eligibility could not be verified",
]

VACANCY_MATCH_DISCLAIMER = (
    "Job match scores and eligibility assessments reflect observed skill overlap, stated experience, "
    "and posting text similarity — never hiring probability or selection guarantees."
)

_PREFERRED_SECTION_RE = re.compile(
    r"(?:preferred|nice to have|good to have|bonus|optional|plus|desirable)\b",
    re.IGNORECASE,
)


class VacancyMatchInput(BaseModel):
    """Confirmed candidate profile used strictly for job-specific matching (projects != work exp)."""

    model_config = ConfigDict(frozen=True)

    confirmed_skills: tuple[str, ...] = ()
    resume_text: str = ""
    professional_experience_years: float = 0.0
    is_student: bool = False
    experience_level: str = "fresher"
    highest_education: str = ""
    preferred_categories: tuple[str, ...] = ()
    preferred_cities: tuple[str, ...] = ()
    preferred_work_mode: Literal["any", "remote", "hybrid", "onsite"] = "any"
    target_employment_type: Literal["any", "internship", "full-time", "contract"] = "any"


class VacancyRecommendation(BaseModel):
    """Explainable job-specific match & separate hard-eligibility report."""

    model_config = ConfigDict(frozen=True)

    vacancy: NormalizedVacancy
    match_score: float
    required_skill_coverage: float
    preferred_skill_coverage: float
    tfidf_similarity: float
    context_fit_score: float
    matched_skills: tuple[str, ...]
    missing_required_skills: tuple[str, ...]
    missing_preferred_skills: tuple[str, ...]
    eligibility_status: EligibilityStatus
    eligibility_reasons: tuple[str, ...]
    score_breakdown: dict[str, float]
    explanation_summary: str
    disclaimer: str = VACANCY_MATCH_DISCLAIMER


def _core_skill_token(label: str) -> str:
    return re.sub(r"\s*\([^)]*\)$", "", " ".join(label.strip().split())).strip()


def extract_vacancy_skill_requirements(
    title: str,
    description_text: str,
    reference_skills: Sequence[str],
    *,
    existing_required: Sequence[str] = (),
    existing_preferred: Sequence[str] = (),
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Extract required vs preferred technical skills strictly from JD text & structured lists."""
    req: list[str] = []
    pref: list[str] = []
    req_low: set[str] = set()
    pref_low: set[str] = set()

    for r in existing_required:
        cleaned = _core_skill_token(str(r))
        if cleaned and cleaned.casefold() not in req_low:
            req_low.add(cleaned.casefold())
            req.append(cleaned)
    for p in existing_preferred:
        cleaned = _core_skill_token(str(p))
        if cleaned and cleaned.casefold() not in req_low and cleaned.casefold() not in pref_low:
            pref_low.add(cleaned.casefold())
            pref.append(cleaned)

    # Split description on Preferred / Nice to have header if present
    split_match = _PREFERRED_SECTION_RE.search(description_text)
    if split_match:
        req_text = f"{title} {description_text[:split_match.start()]}"
        pref_text = description_text[split_match.start() :]
    else:
        req_text = f"{title} {description_text}"
        pref_text = ""

    req_text_low = req_text.lower()
    pref_text_low = pref_text.lower()

    for raw_skill in reference_skills:
        core = _core_skill_token(str(raw_skill))
        low = core.casefold()
        if not core or len(core) < 2 or low in req_low or low in pref_low:
            continue
        in_req = low in req_text_low
        in_pref = bool(pref_text_low and low in pref_text_low)
        if not in_req and not in_pref:
            continue
        flags = 0 if len(core) <= 2 else re.IGNORECASE
        pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(core)}(?![A-Za-z0-9])", flags)
        if in_req and pat.search(req_text):
            req_low.add(low)
            req.append(core)
        elif in_pref and pat.search(pref_text):
            pref_low.add(low)
            pref.append(core)

    return tuple(req[:24]), tuple(pref[:16])


def _normalize_candidate_skill_cores(skills: Sequence[str]) -> set[str]:
    cores: set[str] = set()
    for raw in skills:
        core = _core_skill_token(str(raw)).casefold()
        if core:
            cores.add(core)
            if core == "postgresql":
                cores.add("postgres")
            elif core == "kubernetes":
                cores.add("k8s")
            elif core == "javascript":
                cores.add("js")
            elif core == "typescript":
                cores.add("ts")
    return cores


def _evaluate_hard_eligibility(
    vac: NormalizedVacancy,
    candidate: VacancyMatchInput,
    missing_req: tuple[str, ...],
) -> tuple[EligibilityStatus, tuple[str, ...]]:
    """Assess hard experience/student/skill eligibility separately from skill overlap score."""
    reasons: list[str] = []
    missing_blocker = False
    unverified_exp = False

    min_yrs = vac.experience_min_years
    prof_yrs = max(0.0, float(candidate.professional_experience_years))
    tier = vac.experience_tier

    # Rule: Students or 0-yr freshers cannot satisfy senior or multi-year experience requirements
    if tier == "senior":
        req_floor = min_yrs if min_yrs is not None else 4.0
        if prof_yrs < req_floor:
            missing_blocker = True
            reasons.append(
                f"Role states Senior level ({req_floor:g}+ yrs); "
                f"verified work experience is {prof_yrs:g} yrs (projects excluded)."
            )
    elif min_yrs is not None and min_yrs > 0.5:
        if prof_yrs + 0.25 < min_yrs:
            missing_blocker = True
            reasons.append(
                f"Requires {min_yrs:g}+ yrs professional experience; "
                f"resume shows {prof_yrs:g} yrs."
            )
    elif tier in {"internship", "fresher"}:
        reasons.append(f"Open to {tier} candidates ({vac.employment_type}).")
    elif tier == "unspecified":
        unverified_exp = True
        reasons.append("Upstream listing did not publish explicit years of experience.")

    # Education check only when both JD specifies and candidate info exists
    if vac.education_req and candidate.highest_education.strip():
        edu_cand = candidate.highest_education.lower()
        edu_req_low = vac.education_req.lower()
        if "master" in edu_req_low or "m.tech" in edu_req_low or "mca" in edu_req_low:
            if not any(t in edu_cand for t in ("master", "m.tech", "m.sc", "mca", "ph.d", "ms ")):
                missing_blocker = True
                reasons.append(f"Mentions {vac.education_req}; candidate listed {candidate.highest_education}.")

    if missing_req:
        if len(missing_req) >= max(2, len(vac.required_skills) // 2 + 1):
            missing_blocker = True
        reasons.append(f"Missing required skills mentioned in JD: {', '.join(missing_req[:4])}.")

    if missing_blocker:
        return "Some requirements missing", tuple(reasons)
    if unverified_exp and not vac.required_skills:
        return "Eligibility could not be verified", tuple(reasons)
    if unverified_exp:
        return "Eligibility could not be verified", tuple(reasons)
    if not reasons:
        reasons.append("Confirmed skills and experience align with stated requirements.")
    return "Meets published requirements", tuple(reasons)


def _compute_context_fit(vac: NormalizedVacancy, candidate: VacancyMatchInput) -> float:
    """Compute [0, 1] fit across preferred cities, work mode, experience tier, and employment type."""
    scores: list[float] = []

    # 1. Location fit
    pref_cities_low = {c.strip().casefold() for c in candidate.preferred_cities if c.strip()}
    if not pref_cities_low or "all india" in pref_cities_low or "all" in pref_cities_low:
        scores.append(1.0)
    else:
        vac_cities = {
            c.casefold()
            for c in [vac.city or "", *vac.city_aliases]
            if c
        }
        if vac.is_remote and ("remote" in pref_cities_low or "remote (india-eligible)" in pref_cities_low):
            scores.append(1.0)
        elif vac_cities & pref_cities_low:
            scores.append(1.0)
        elif vac.is_remote:
            scores.append(0.75)
        else:
            scores.append(0.15)

    # 2. Work mode fit
    if candidate.preferred_work_mode == "any" or vac.work_mode == "unspecified":
        scores.append(0.8)
    elif vac.work_mode == candidate.preferred_work_mode:
        scores.append(1.0)
    elif vac.is_remote and candidate.preferred_work_mode == "remote":
        scores.append(1.0)
    else:
        scores.append(0.3)

    # 3. Employment type fit
    if candidate.target_employment_type == "any" or vac.employment_type == "unspecified":
        scores.append(0.8)
    elif vac.employment_type == candidate.target_employment_type:
        scores.append(1.0)
    else:
        scores.append(0.25)

    # 4. Experience tier alignment
    prof_yrs = candidate.professional_experience_years
    is_entry = candidate.is_student or candidate.experience_level == "fresher"
    if is_entry and vac.experience_tier in {"internship", "fresher"}:
        scores.append(1.0)
    elif is_entry and (vac.experience_tier == "senior" or (vac.experience_min_years or 0) >= 3.0):
        scores.append(0.05)
    elif vac.experience_min_years is not None:
        scores.append(1.0 if prof_yrs + 0.5 >= vac.experience_min_years else 0.25)
    else:
        scores.append(0.75)

    return round(sum(scores) / max(1, len(scores)), 4)


def rank_vacancies_for_candidate(
    vacancies: Sequence[NormalizedVacancy],
    candidate: VacancyMatchInput,
    *,
    reference_skills: Sequence[str] = (),
) -> list[VacancyRecommendation]:
    """Score, explain, and rank live vacancies separately from career alignment/readiness."""
    if not vacancies:
        return []

    cand_cores = _normalize_candidate_skill_cores(candidate.confirmed_skills)
    cand_doc = " ".join(
        [
            *candidate.confirmed_skills,
            *candidate.preferred_categories,
            candidate.resume_text[:4000],
        ]
    ).strip()

    vac_docs: list[str] = []
    req_pref_pairs: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    for vac in vacancies:
        req, pref = extract_vacancy_skill_requirements(
            vac.title,
            vac.description_snippet,
            reference_skills,
            existing_required=vac.required_skills,
            existing_preferred=vac.preferred_skills,
        )
        req_pref_pairs.append((req, pref))
        vac_docs.append(
            f"{vac.title} {vac.company_name} {vac.category_tag or ''} "
            f"{' '.join(req)} {' '.join(pref)} {vac.description_snippet}"
        )

    if cand_doc:
        try:
            vec = TfidfVectorizer(ngram_range=(1, 2), stop_words="english", min_df=1)
            mat = vec.fit_transform([cand_doc, *vac_docs])
            sims = cosine_similarity(mat[0:1], mat[1:]).ravel()
        except ValueError:
            sims = [0.0] * len(vacancies)
    else:
        sims = [0.0] * len(vacancies)

    ranked: list[VacancyRecommendation] = []
    for idx, vac in enumerate(vacancies):
        req_skills, pref_skills = req_pref_pairs[idx]
        matched_list: list[str] = []
        missing_req: list[str] = []
        missing_pref: list[str] = []

        for sk in req_skills:
            if _core_skill_token(sk).casefold() in cand_cores:
                matched_list.append(sk)
            else:
                missing_req.append(sk)

        matched_pref = 0
        for sk in pref_skills:
            if _core_skill_token(sk).casefold() in cand_cores:
                matched_pref += 1
                if sk not in matched_list:
                    matched_list.append(sk)
            else:
                missing_pref.append(sk)

        # Fallback keyword overlap directly against candidate skills if reference_skills omitted some
        if not req_skills and candidate.confirmed_skills:
            hay = f"{vac.title} {vac.description_snippet}"
            for raw_cand in candidate.confirmed_skills:
                core = _core_skill_token(raw_cand)
                if len(core) < 2:
                    continue
                flags = 0 if len(core) <= 2 else re.IGNORECASE
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(core)}(?![A-Za-z0-9])", hay, flags):
                    if core not in matched_list:
                        matched_list.append(core)

        req_cov = (
            (len(req_skills) - len(missing_req)) / len(req_skills)
            if req_skills
            else (min(1.0, len(matched_list) / 4.0) if candidate.confirmed_skills else 0.0)
        )
        pref_cov = (matched_pref / len(pref_skills)) if pref_skills else (1.0 if matched_list else 0.0)
        tfidf_sim = max(0.0, min(1.0, float(sims[idx])))
        ctx_fit = _compute_context_fit(vac, candidate)

        # Explainable weights: Required 45% + Preferred 15% + TF-IDF 20% + Context Fit 20%
        score = round(
            min(
                100.0,
                max(
                    0.0,
                    100.0
                    * (
                        0.45 * req_cov
                        + 0.15 * pref_cov
                        + 0.20 * tfidf_sim
                        + 0.20 * ctx_fit
                    ),
                ),
            ),
            1,
        )

        elig_status, elig_reasons = _evaluate_hard_eligibility(
            vac, candidate, tuple(missing_req)
        )
        is_entry_cand = (
            candidate.is_student
            or candidate.experience_level == "fresher"
            or candidate.professional_experience_years < 1.0
        )
        is_senior_role = (
            vac.experience_tier == "senior"
            or (vac.experience_min_years is not None and vac.experience_min_years >= 3.0)
        )
        if elig_status == "Some requirements missing" and is_senior_role and is_entry_cand:
            # Never rank senior roles as high-match fresher opportunities merely on keyword overlap
            score = round(min(score, 49.0), 1)

        breakdown = {
            "required_skills_pts": round(45.0 * req_cov, 1),
            "preferred_skills_pts": round(15.0 * pref_cov, 1),
            "text_similarity_pts": round(20.0 * tfidf_sim, 1),
            "context_fit_pts": round(20.0 * ctx_fit, 1),
        }
        summary = (
            f"Matches {len(matched_list)} candidate skill(s) "
            f"({len(req_skills) - len(missing_req)}/{len(req_skills)} required extracted skills), "
            f"{tfidf_sim * 100:.0f}% text similarity, {ctx_fit * 100:.0f}% location/experience fit. "
            f"Eligibility: {elig_status}."
        )

        ranked.append(
            VacancyRecommendation(
                vacancy=vac.model_copy(
                    update={"required_skills": req_skills, "preferred_skills": pref_skills}
                ),
                match_score=score,
                required_skill_coverage=round(req_cov, 4),
                preferred_skill_coverage=round(pref_cov, 4),
                tfidf_similarity=round(tfidf_sim, 4),
                context_fit_score=ctx_fit,
                matched_skills=tuple(matched_list),
                missing_required_skills=tuple(missing_req),
                missing_preferred_skills=tuple(missing_pref),
                eligibility_status=elig_status,
                eligibility_reasons=elig_reasons,
                score_breakdown=breakdown,
                explanation_summary=summary,
            )
        )

    ranked.sort(
        key=lambda rec: (
            0 if rec.eligibility_status == "Meets published requirements" else (1 if rec.eligibility_status == "Eligibility could not be verified" else 2),
            -rec.match_score,
            -len(rec.matched_skills),
            rec.vacancy.title.casefold(),
        )
    )
    return ranked


_INTERNAL_ROLE_SYNONYMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("backend developer", ("Backend Developer", "Python Developer", "Backend Engineer")),
    ("frontend developer", ("Frontend Developer", "React Developer", "UI Developer")),
    ("full stack developer", ("Full Stack Developer", "Software Developer", "MERN Developer")),
    ("python developer", ("Python Developer", "Backend Developer", "Software Engineer")),
    ("java developer", ("Java Developer", "Backend Developer", "Software Engineer")),
    ("software developer", ("Software Developer", "Software Engineer", "Application Developer")),
    ("software engineer", ("Software Engineer", "Software Developer")),
    ("data scientist", ("Data Scientist", "Machine Learning Engineer", "Data Analyst")),
    ("data analyst", ("Data Analyst", "Business Intelligence Analyst", "SQL Analyst")),
    ("machine learning engineer", ("Machine Learning Engineer", "AI Engineer", "Data Scientist")),
    ("ai engineer", ("AI Engineer", "Machine Learning Engineer", "Generative AI Engineer")),
    ("devops engineer", ("DevOps Engineer", "Cloud Engineer", "Site Reliability Engineer")),
    ("cloud engineer", ("Cloud Engineer", "DevOps Engineer", "Platform Engineer")),
    ("cybersecurity analyst", ("Cybersecurity Analyst", "Security Engineer", "SOC Analyst")),
    ("qa engineer", ("QA Engineer", "Software Tester", "Automation Test Engineer")),
    ("ui/ux designer", ("UI UX Designer", "Product Designer", "UI Developer")),
)

_CATEGORY_TO_DEFAULT_KEYWORD: dict[str, str] = {
    "Software Development": "Software Developer",
    "Python Development": "Python Developer",
    "Java Development": "Java Developer",
    "Web Development": "Web Developer",
    "Full Stack Development": "Full Stack Developer",
    "Frontend Development": "Frontend Developer",
    "Backend Development": "Backend Developer",
    "Data Analytics": "Data Analyst",
    "Data Science": "Data Scientist",
    "Artificial Intelligence": "AI Engineer",
    "Machine Learning": "Machine Learning Engineer",
    "Cloud Computing": "Cloud Engineer",
    "DevOps": "DevOps Engineer",
    "Cybersecurity": "Cybersecurity",
    "Database Administration": "Database Administrator",
    "Networking": "Network Engineer",
    "Software Testing and QA": "QA Engineer",
    "UI/UX Design": "UI UX Designer",
}


def strip_internal_role_suffix(title: str | None) -> str:
    """Strip internal CareerLens track suffixes like '(India IT Track)' or '(GenAI & LLM)'."""
    raw = " ".join(str(title or "").strip().split())
    if not raw:
        return ""
    cleaned = re.sub(r"\s*\([^)]*\)\s*", " ", raw)
    return " ".join(cleaned.split()).strip()


def normalize_job_search_keywords(
    raw_query: str | None,
    *,
    category: str | None = None,
    confirmed_skills: Sequence[str] = (),
) -> tuple[str, ...]:
    """Expand internal career titles into practical job board search keywords."""
    cleaned = strip_internal_role_suffix(raw_query)
    if not cleaned and category and category in _CATEGORY_TO_DEFAULT_KEYWORD:
        cleaned = _CATEGORY_TO_DEFAULT_KEYWORD[category]

    variants: list[str] = []
    if cleaned:
        variants.append(cleaned)
        low = cleaned.casefold()
        for pattern, synonyms in _INTERNAL_ROLE_SYNONYMS:
            if pattern in low:
                variants.extend(synonyms)
                break

    for raw_skill in confirmed_skills[:4]:
        tok = _core_skill_token(str(raw_skill))
        if tok and len(tok) >= 2:
            if tok.casefold() in {"python", "java", "react", "node.js", "fastapi", "django"}:
                variants.append(f"{tok} Developer")
            elif len(variants) < 3:
                variants.append(tok)

    if not variants:
        variants.append("Software Developer")

    return tuple(dict.fromkeys(v.strip() for v in variants if v.strip()))[:4]


def resolve_effective_search_params(
    *,
    keywords: str,
    location: str,
    category: str | None,
    confirmed_skills: Sequence[str] = (),
) -> tuple[str, str, str | None]:
    """Normalize keyword, city alias, and prevent conflicting category vs keyword filters."""
    from careerlens.providers.base import extract_all_indian_cities_and_states

    clean_kw = strip_internal_role_suffix(keywords)
    clean_loc = " ".join(str(location or "").strip().split())
    if clean_loc.casefold() in {"all", "all india", "india", ""}:
        norm_loc = ""
    elif clean_loc.casefold() in {"remote", "remote (india-eligible)"}:
        norm_loc = "Remote"
    else:
        norm_city, _, _ = extract_all_indian_cities_and_states(clean_loc)
        norm_loc = norm_city or clean_loc

    eff_category = category if category and category != "All" else None
    if clean_kw and eff_category:
        # Avoid dropping explicit keyword searches when an unrelated default category is selected
        kw_low = clean_kw.casefold()
        cat_tokens = {
            tok
            for tok in re.split(r"[\s/&]+", eff_category.casefold())
            if tok and tok not in {"and", "development", "computing", "administration"}
        }
        if cat_tokens and not any(tok in kw_low for tok in cat_tokens):
            eff_category = None
    elif not clean_kw and eff_category:
        clean_kw = _CATEGORY_TO_DEFAULT_KEYWORD.get(eff_category, eff_category)
    elif not clean_kw and confirmed_skills:
        skill_variants = normalize_job_search_keywords("", confirmed_skills=confirmed_skills)
        if skill_variants:
            clean_kw = skill_variants[0]

    return clean_kw, norm_loc, eff_category


def generate_resume_job_search_queries(
    *,
    top_role_title: str | None = None,
    confirmed_skills: Sequence[str] = (),
    is_student: bool = False,
    experience_level: str = "fresher",
) -> tuple[str, ...]:
    """Generate clean, non-PII search keyword strings from confirmed skills & career alignment."""
    clean_skills = [_core_skill_token(s) for s in confirmed_skills if _core_skill_token(s)]
    queries: list[str] = []

    if top_role_title:
        role_clean = strip_internal_role_suffix(top_role_title)
        if role_clean:
            if is_student:
                queries.append(f"{role_clean} intern")
            queries.extend(normalize_job_search_keywords(role_clean, confirmed_skills=clean_skills))

    if len(clean_skills) >= 2:
        top_pair = f"{clean_skills[0]} {clean_skills[1]}"
        if is_student or experience_level == "student":
            queries.append(f"{top_pair} intern")
        elif experience_level == "fresher":
            queries.append(f"{top_pair} developer")
        else:
            queries.append(top_pair)
    elif clean_skills:
        queries.append(f"{clean_skills[0]} Developer")

    return tuple(dict.fromkeys(q.strip() for q in queries if q.strip()))[:4]
