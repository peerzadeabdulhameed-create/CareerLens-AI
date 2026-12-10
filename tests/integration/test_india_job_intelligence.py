"""Integration & unit tests for Phase 15 Live India IT Job Intelligence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from careerlens.analytics.charts import (
    build_india_city_map_figure,
    build_snapshot_timeline_figure,
)
from careerlens.config import load_settings
from careerlens.db.repositories import (
    list_job_applications,
    remove_saved_job,
    save_user_job,
    update_job_application_status,
)
from careerlens.db.schema import init_database
from careerlens.nlp.ai_coach import generate_coach_reply
from careerlens.providers.base import (
    JobSearchQuery,
    NormalizedVacancy,
    compute_payload_hash,
    compute_vacancy_dedup_hash,
    extract_all_indian_cities_and_states,
    is_genuine_it_vacancy,
)
from careerlens.providers.companies import VERIFIED_EMPLOYERS, build_employer_directory_rows
from careerlens.providers.greenhouse import GreenhouseJobBoardProvider
from careerlens.providers.job_matcher import (
    VacancyMatchInput,
    generate_resume_job_search_queries,
    normalize_job_search_keywords,
    rank_vacancies_for_candidate,
    resolve_effective_search_params,
    strip_internal_role_suffix,
)
from careerlens.providers.lever import LeverPostingsProvider
from careerlens.providers.manager import (
    JobSearchManager,
    get_vacancy_analytics_summary,
    list_cached_vacancies,
    prune_expired_vacancies,
    verify_vacancy_application_url,
)
from careerlens.security.auth import AuthorizationError, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_india_city_alias_normalization_and_it_filter() -> None:
    """Verify multi-city India alias normalization and strict IT vs non-IT filtering."""
    city, state, all_c = extract_all_indian_cities_and_states(
        "Bangalore, India; Navi Mumbai; Vizag"
    )
    assert city == "Bengaluru"
    assert state == "Karnataka"
    assert all_c == ("Bengaluru", "Mumbai", "Visakhapatnam")

    c2, s2, _ = extract_all_indian_cities_and_states("Secunderabad / Gurgaon / Trivandrum")
    assert c2 == "Hyderabad"
    assert s2 == "Telangana"

    assert is_genuine_it_vacancy("Backend Python Developer", department="Engineering") is True
    assert is_genuine_it_vacancy("Analyst II - SIEM/SecOps", department="Security") is True
    assert is_genuine_it_vacancy("Account Executive", department="Enterprise Sales") is False
    assert is_genuine_it_vacancy("Marketing Specialist", category_tag="IT") is False


def test_greenhouse_and_lever_adapters_filtering_and_manager_dedup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Greenhouse & Lever providers filter to India IT, deduplicate, and store schema fields."""
    settings = load_settings(project_root=tmp_path, environ={})
    db_path = tmp_path / "gh_lv.db"
    init_database(db_path)

    gh_handler = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 101,
                        "title": "Software Engineer - Backend (Python, FastAPI)",
                        "company_name": "Razorpay",
                        "location": {"name": "Bengaluru, India"},
                        "absolute_url": "https://boards.greenhouse.io/razorpay/jobs/101",
                        "departments": [{"name": "Engineering"}],
                        "content": "<p>Required: Python, FastAPI, PostgreSQL. 2-4 years experience. B.Tech preferred.</p>",
                        "first_published": "2026-12-01T10:00:00Z",
                    },
                    {
                        "id": 102,
                        "title": "Account Executive - Enterprise Sales",
                        "company_name": "Razorpay",
                        "location": {"name": "Mumbai, India"},
                        "absolute_url": "https://boards.greenhouse.io/razorpay/jobs/102",
                        "departments": [{"name": "Sales"}],
                        "content": "<p>Enterprise quota sales.</p>",
                    },
                    {
                        "id": 103,
                        "title": "Backend Engineer",
                        "company_name": "Razorpay",
                        "location": {"name": "San Francisco, CA"},
                        "absolute_url": "https://boards.greenhouse.io/razorpay/jobs/103",
                        "departments": [{"name": "Engineering"}],
                        "content": "<p>US office only.</p>",
                    },
                ]
            },
        )
    )
    lv_handler = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json=[
                {
                    "id": "lv-1",
                    "text": "Software Engineer Intern (React & TypeScript)",
                    "categories": {
                        "location": "Bangalore, Karnataka",
                        "department": "Engineering",
                        "commitment": "Internship",
                    },
                    "workplaceType": "hybrid",
                    "createdAt": 1796200000000,
                    "descriptionPlain": "Required: React, TypeScript, HTML, CSS. Open to final-year students.",
                    "hostedUrl": "https://jobs.lever.co/meesho/lv-1",
                    "applyUrl": "https://jobs.lever.co/meesho/lv-1/apply",
                },
                {
                    # Duplicate of Greenhouse role above to test cross-provider dedup
                    "id": "lv-dup",
                    "text": "Software Engineer - Backend (Python, FastAPI)",
                    "categories": {"location": "Bengaluru, India", "department": "Engineering"},
                    "descriptionPlain": "Python FastAPI backend.",
                    "hostedUrl": "https://jobs.lever.co/meesho/lv-dup",
                },
            ],
        )
    )

    razorpay_emp = tuple(e for e in VERIFIED_EMPLOYERS if e.slug == "razorpay")
    meesho_emp = tuple(e for e in VERIFIED_EMPLOYERS if e.slug == "meesho")

    gh_prov = GreenhouseJobBoardProvider(settings, transport=gh_handler, employers=razorpay_emp)
    lv_prov = LeverPostingsProvider(settings, transport=lv_handler, employers=meesho_emp)
    mgr = JobSearchManager(settings, providers={"greenhouse": gh_prov, "lever": lv_prov})

    out = mgr.search_jobs(
        db_path,
        JobSearchQuery(keywords="", location="", page=1, results_per_page=20),
        provider_mode="all_public_india",
    )
    assert out.status == "live"
    assert len(out.vacancies) == 3
    titles = {v.title for v in out.vacancies}
    assert "Account Executive - Enterprise Sales" not in titles
    assert "US office only." not in str(out.vacancies)

    gh_job = next(v for v in out.vacancies if v.provider_name == "greenhouse")
    assert gh_job.city == "Bengaluru"
    assert gh_job.experience_tier == "mid"
    assert gh_job.experience_min_years == 2.0

    lv_intern = next(v for v in out.vacancies if "Intern" in v.title)
    assert lv_intern.work_mode == "hybrid"
    assert lv_intern.employment_type == "internship"
    assert lv_intern.experience_tier == "internship"
    assert lv_intern.apply_url.endswith("/apply")

    # Employer directory honesty & chart builders
    dir_rows = build_employer_directory_rows(db_path)
    google_row = next(r for r in dir_rows if r["company_name"] == "Google")
    assert google_row["feed_status"] == "Official Career Portal Only"
    razor_row = next(r for r in dir_rows if r["company_name"] == "Razorpay")
    assert "Greenhouse" in razor_row["feed_status"]
    assert razor_row["active_vacancies"] == 1
    meesho_row = next(r for r in dir_rows if r["company_name"] == "Meesho")
    assert meesho_row["active_vacancies"] == 2

    analytics = get_vacancy_analytics_summary(db_path, reference_skills=("Python", "React", "TypeScript", "FastAPI"))
    assert analytics["total_active_vacancies"] == 3
    assert build_india_city_map_figure(analytics["by_city"]) is not None
    assert build_snapshot_timeline_figure(analytics["by_snapshot_date"]) is not None

    # Verify Job Hunter UI renders all new tabs cleanly via Streamlit AppTest
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    user = register_user(db_path, username="ui.tester", email="ui@ex.in", full_name="UI Tester", password="StrongPass!2026")
    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.jobs_view import render_jobs_page
render_jobs_page()
""",
        default_timeout=20,
    )
    at.session_state["careerlens_user_id"] = user.id
    at.run()
    assert len(at.exception) == 0


def test_twelve_profiles_job_matching_and_student_senior_eligibility_guard() -> None:
    """Validate matching & strict hard-eligibility separation across all 12 requested IT personas."""
    ref_skills = (
        "Python", "FastAPI", "Django", "Java", "Spring Boot", "React", "TypeScript", "JavaScript",
        "Node.js", "PostgreSQL", "MongoDB", "SQL", "Pandas", "Machine Learning", "PyTorch",
        "LLMs", "RAG", "Network Security", "SIEM", "OWASP", "AWS", "Kubernetes", "Docker",
        "Terraform", "Playwright", "Pytest", "Selenium", "HTML", "CSS",
    )

    def _mk_vac(
        vid: str,
        title: str,
        company: str,
        city: str,
        desc: str,
        *,
        work_mode: str = "onsite",
        emp_type: str = "full-time",
        exp_tier: str = "junior",
        min_yrs: float | None = 1.0,
    ) -> NormalizedVacancy:
        return NormalizedVacancy(
            provider_name="greenhouse",
            external_job_id=vid,
            dedup_hash=compute_vacancy_dedup_hash(title, company, city),
            title=title,
            company_name=company,
            location_raw=f"{city}, India",
            city=city,
            is_remote=(work_mode == "remote"),
            description_snippet=desc,
            redirect_url=f"https://example.com/jobs/{vid}",
            apply_url=f"https://example.com/apply/{vid}",
            raw_payload_hash=compute_payload_hash({"id": vid}),
            work_mode=work_mode,  # type: ignore[arg-type]
            employment_type=emp_type,  # type: ignore[arg-type]
            experience_tier=exp_tier,  # type: ignore[arg-type]
            experience_min_years=min_yrs,
            city_aliases=(city,),
        )

    pool = (
        _mk_vac("py-be", "Backend Python Engineer", "Razorpay", "Bengaluru", "Required: Python, FastAPI, PostgreSQL. Preferred: Docker. 1-3 years.", min_yrs=1.0),
        _mk_vac("java-be", "Java Spring Boot Developer", "Infosys", "Pune", "Required: Java, Spring Boot, SQL. 1-2 years.", min_yrs=1.0),
        _mk_vac("fe", "Frontend React Developer", "Meesho", "Bengaluru", "Required: React, TypeScript, HTML, CSS. 1-2 years.", min_yrs=1.0),
        _mk_vac("fs", "Full Stack MERN Developer", "CRED", "Bengaluru", "Required: React, Node.js, MongoDB, JavaScript. 2 years.", exp_tier="mid", min_yrs=2.0),
        _mk_vac("ds", "Data Scientist", "Databricks", "Bengaluru", "Required: Python, Pandas, SQL, Machine Learning. 2 years.", exp_tier="mid", min_yrs=2.0),
        _mk_vac("aiml", "AI / ML Engineer (GenAI)", "Sarvam", "Hyderabad", "Required: Python, PyTorch, LLMs, RAG. 1-3 years.", min_yrs=1.0),
        _mk_vac("sec", "Cybersecurity Analyst - SIEM & OWASP", "Zscaler", "Hyderabad", "Required: Network Security, SIEM, OWASP. 1-3 years.", min_yrs=1.0),
        _mk_vac("cloud", "Cloud Engineer (AWS & Terraform)", "Okta", "Bengaluru", "Required: AWS, Terraform, Docker. 2 years.", exp_tier="mid", min_yrs=2.0),
        _mk_vac("devops", "DevOps & Kubernetes SRE", "GitLab", "Remote (India-Eligible)", "Required: Kubernetes, Docker, AWS. 2 years.", work_mode="remote", exp_tier="mid", min_yrs=2.0),
        _mk_vac("qa", "Automation QA / SDET Engineer", "BrowserStack", "Mumbai", "Required: Playwright, Pytest, Selenium, Python. 1-2 years.", min_yrs=1.0),
        _mk_vac("intern", "Software Engineering Intern (Python & React)", "Meesho", "Bengaluru", "Open to B.Tech final-year students. Python, React, Git.", emp_type="internship", exp_tier="internship", min_yrs=0.0),
        _mk_vac("fresher", "Graduate Software Engineer Trainee (Fresher)", "Zoho", "Chennai", "Required: Java, Python, SQL. 0-1 years.", exp_tier="fresher", min_yrs=0.0),
        _mk_vac("sr-trap", "Senior Staff Python Architect", "Stripe", "Bengaluru", "Required: Python, FastAPI, PostgreSQL. Minimum 6+ years experience required.", exp_tier="senior", min_yrs=6.0),
    )

    personas = [
        ("Python Backend Developer", ("Python", "FastAPI", "PostgreSQL", "Docker"), 2.0, False, "junior", "py-be"),
        ("Java Developer", ("Java", "Spring Boot", "SQL"), 2.0, False, "junior", "java-be"),
        ("Frontend Developer", ("React", "TypeScript", "HTML", "CSS"), 2.0, False, "junior", "fe"),
        ("Full Stack Developer", ("React", "Node.js", "MongoDB", "JavaScript"), 3.0, False, "mid", "fs"),
        ("Data Scientist", ("Python", "Pandas", "SQL", "Machine Learning"), 3.0, False, "mid", "ds"),
        ("AI/ML Engineer", ("Python", "PyTorch", "LLMs", "RAG"), 2.0, False, "junior", "aiml"),
        ("Cybersecurity Analyst", ("Network Security", "SIEM", "OWASP"), 2.0, False, "junior", "sec"),
        ("Cloud Engineer", ("AWS", "Terraform", "Docker"), 3.0, False, "mid", "cloud"),
        ("DevOps Engineer", ("Kubernetes", "Docker", "AWS"), 3.0, False, "mid", "devops"),
        ("Software Testing Engineer", ("Playwright", "Pytest", "Selenium", "Python"), 2.0, False, "junior", "qa"),
        ("Student seeking internships", ("Python", "React"), 0.0, True, "student", "intern"),
        ("Fresher seeking entry-level", ("Java", "Python", "SQL"), 0.0, False, "fresher", "fresher"),
    ]

    for label, skills, prof_yrs, is_stu, exp_lvl, expected_id in personas:
        cand = VacancyMatchInput(
            confirmed_skills=skills,
            professional_experience_years=prof_yrs,
            is_student=is_stu,
            experience_level=exp_lvl,
            target_employment_type="internship" if is_stu else "any",
        )
        ranked = rank_vacancies_for_candidate(pool, cand, reference_skills=ref_skills)
        assert ranked[0].vacancy.external_job_id == expected_id, f"{label} got {ranked[0].vacancy.external_job_id}"

        # Ensure Student with Python skills fails hard eligibility on 6+ yr Senior Architect
        if is_stu:
            sr_rec = next(r for r in ranked if r.vacancy.external_job_id == "sr-trap")
            assert sr_rec.eligibility_status == "Some requirements missing"
            assert sr_rec.match_score <= 49.0

    # Non-PII query builder strips internal suffixes & prevents conflicting category filters
    assert strip_internal_role_suffix("Backend Developer (India IT Track)") == "Backend Developer"
    norm_kws = normalize_job_search_keywords(
        "Backend Developer (India IT Track)", confirmed_skills=("Python", "FastAPI")
    )
    assert "Backend Developer" in norm_kws
    assert "Python Developer" in norm_kws
    assert "Backend Engineer" in norm_kws
    eff_kw, eff_loc, eff_cat = resolve_effective_search_params(
        keywords="Java Developer",
        location="Bangalore",
        category="Data Science",
    )
    assert eff_kw == "Java Developer"
    assert eff_loc == "Bengaluru"
    assert eff_cat is None  # Prevent unrelated Data Science category from hiding Java roles

    qs = generate_resume_job_search_queries(
        top_role_title="Python Backend Developer",
        confirmed_skills=("Python", "FastAPI"),
        is_student=True,
    )
    assert any("intern" in q.lower() for q in qs)


def test_expiration_url_verification_tracker_coach_and_idor(tmp_path: Path) -> None:
    """Test expired pruning, HTTP closed-job detection, tracker lifecycle, IDOR & Coach grounding."""
    db_path = tmp_path / "lifecycle.db"
    init_database(db_path)
    settings = load_settings(project_root=tmp_path, environ={})

    now = datetime.now(UTC)
    past_date = (now - timedelta(days=3)).strftime("%Y-%m-%d")

    prov = GreenhouseJobBoardProvider(
        settings,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 901,
                            "title": "Active Python Backend Engineer",
                            "company_name": "Razorpay",
                            "location": {"name": "Bengaluru, India"},
                            "absolute_url": "https://example.com/open-job",
                            "departments": [{"name": "Engineering"}],
                            "content": "<p>Python FastAPI.</p>",
                        },
                        {
                            "id": 902,
                            "title": "Expired Python Developer",
                            "company_name": "Razorpay",
                            "location": {"name": "Bengaluru, India"},
                            "absolute_url": "https://example.com/expired-job",
                            "departments": [{"name": "Engineering"}],
                            "content": "<p>Python.</p>",
                            "application_deadline": past_date,
                        },
                    ]
                },
            )
        ),
        employers=tuple(e for e in VERIFIED_EMPLOYERS if e.slug == "razorpay"),
    )
    mgr = JobSearchManager(settings, providers={"greenhouse": prov})
    mgr.search_jobs(db_path, JobSearchQuery(keywords=""), provider_mode="greenhouse")
    pruned = prune_expired_vacancies(db_path)
    assert pruned == 1
    active = list_cached_vacancies(db_path)
    assert [v.external_job_id for v in active] == ["razorpaysoftwareprivatelimited:901"]

    # URL verification must NOT treat closed-message HTTP 200 as active
    closed_check = verify_vacancy_application_url(
        db_path,
        provider_name="greenhouse",
        external_job_id="razorpaysoftwareprivatelimited:901",
        url="https://example.com/open-job",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, text="<html>Sorry, this position has been filled.</html>")
        ),
    )
    assert closed_check["availability_status"] == "withdrawn"
    assert list_cached_vacancies(db_path) == []

    # Saved Jobs + Application Tracker + strict IDOR enforcement
    user_a = register_user(db_path, username="user.a", email="a@ex.in", full_name="User A", password="StrongPass!2026")
    user_b = register_user(db_path, username="user.b", email="b@ex.in", full_name="User B", password="StrongPass!2026")
    saved = save_user_job(
        db_path,
        actor=user_a,
        target_user_id=user_a.id,
        provider_name="greenhouse",
        external_job_id="razorpay:901",
        dedup_hash="dhash1",
        title="Backend Engineer",
        company_name="Razorpay",
        location_raw="Bengaluru",
        is_remote=False,
        category_tag="Engineering",
        redirect_url="https://example.com/open-job",
        salary_text="Salary not verified / omitted",
        skill_match_pct=82.5,
    )
    apps = list_job_applications(db_path, actor=user_a, target_user_id=user_a.id)
    assert len(apps) == 1
    updated_app = update_job_application_status(
        db_path,
        actor=user_a,
        application_id=int(apps[0]["id"]),
        status="Applied",
        notes="Submitted via portal",
    )
    assert updated_app["status"] == "Applied"
    assert updated_app["applied_at"] is not None

    with pytest.raises(AuthorizationError):
        list_job_applications(db_path, actor=user_b, target_user_id=user_a.id)
    with pytest.raises(AuthorizationError):
        remove_saved_job(db_path, actor=user_b, saved_job_id=int(saved["id"]))

    # Coach prompt/fallback grounding with live vacancy context & injection sanitization
    reply = generate_coach_reply(
        settings=settings,
        question="Which jobs match my backend resume in Bengaluru?",
        consent_external_ai=False,
        workspace_context={
            "extracted_skills": ["Python", "FastAPI"],
            "matching_active_vacancies": [
                {
                    "title": "Backend Engineer",
                    "company": "Razorpay",
                    "city": "Bengaluru",
                    "match_score": 82.5,
                    "eligibility_status": "Meets published requirements",
                    "apply_url": "https://example.com/open-job",
                }
            ],
        },
        db_path=db_path,
    )
    assert "Razorpay" in reply.reply_text
    assert "Backend Engineer" in reply.reply_text
