"""Integration tests for Ashby/Unstop SQLite schema, fee quarantine, Coach & Internship Finder UI."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.db.schema import init_database
from careerlens.nlp.coach_visuals import extract_job_filter_from_question
from careerlens.providers.base import JobSearchQuery, NormalizedVacancy, ProviderSearchResponse
from careerlens.providers.internship_intelligence import enrich_vacancy_internship_fields
from careerlens.providers.manager import (
    JobSearchManager,
    get_internship_source_metrics,
    list_cached_vacancies,
    list_flagged_internships_for_admin,
)
from careerlens.security.auth import register_user
from views.coach_view import _gather_matching_vacancies_for_coach

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_sample_internships(db_path: Path) -> None:
    """Persist representative paid, undisclosed, expired, and blocked-fee internships."""
    settings = load_settings(project_root=db_path.parent)
    mgr = JobSearchManager(settings)

    paid_bengaluru = enrich_vacancy_internship_fields(
        NormalizedVacancy(
            provider_name="unstop",
            external_job_id="u-blr-2028",
            dedup_hash="h-blr-2028",
            title="Python Backend Engineering Intern",
            company_name="XShare Tech",
            location_raw="Bengaluru, Karnataka, India",
            city="Bengaluru",
            state="Karnataka",
            country="India",
            is_remote=False,
            work_mode="onsite",
            employment_type="internship",
            experience_tier="internship",
            description_snippet="B.Tech CSE 2028 batch Python FastAPI SQL intern. Duration: 6 months.",
            required_skills=("Python", "FastAPI", "SQL"),
            apply_url="https://unstop.com/internships/u-blr-2028",
            redirect_url="https://unstop.com/internships/u-blr-2028",
            valid_through="2099-12-31",
            raw_payload_hash="hash-ublr-2028",
        ),
        structured_comp={
            "paid_unpaid": "paid",
            "pay_in": "monthly",
            "currency": "fa-rupee",
            "min_salary": 25000,
            "max_salary": 30000,
            "not_disclosed": False,
        },
        structured_elig={"studentPassoutYearsSelected": [2027, 2028], "engineering": [{"course": "btech"}]},
    )

    remote_paid = enrich_vacancy_internship_fields(
        NormalizedVacancy(
            provider_name="ashby",
            external_job_id="a-rem-1",
            dedup_hash="h-rem-1",
            title="AI/ML Research Intern",
            company_name="Atlan",
            location_raw="Remote - India",
            city="Remote (India-Eligible)",
            country="India",
            is_remote=True,
            work_mode="remote",
            employment_type="internship",
            experience_tier="internship",
            description_snippet="Remote Python PyTorch LLM intern for 2027 and 2028 batch.",
            required_skills=("Python", "PyTorch"),
            apply_url="https://jobs.ashbyhq.com/atlan/a-rem-1",
            redirect_url="https://jobs.ashbyhq.com/atlan/a-rem-1",
            raw_payload_hash="hash-arem-1",
        ),
        structured_comp={
            "compensationTierSummary": "INR 40,000 - 50,000 / month",
            "summaryComponents": [
                {
                    "compensationType": "Salary",
                    "currencyCode": "INR",
                    "interval": "MONTHLY",
                    "minValue": 40000,
                    "maxValue": 50000,
                }
            ]
        },
    )

    fee_blocked = enrich_vacancy_internship_fields(
        NormalizedVacancy(
            provider_name="unstop",
            external_job_id="u-fee-999",
            dedup_hash="h-fee-999",
            title="Web Development Training Internship",
            company_name="FeeTrap Institute",
            location_raw="Pune, India",
            city="Pune",
            employment_type="internship",
            experience_tier="internship",
            description_snippet="Pay registration fee Rs 1999 to receive training certificate.",
            apply_url="https://example.com/pay-fee",
            redirect_url="https://example.com/pay-fee",
            raw_payload_hash="hash-ufee-999",
        ),
        explicit_is_paid_fee=True,
        reg_fee_amount=1999.0,
    )

    query = JobSearchQuery(keywords="intern", location="", page=1, results_per_page=20)
    mgr._store_provider_response(
        db_path,
        query=query,
        provider_name="unstop",
        response=ProviderSearchResponse(
            provider_name="unstop",
            total_available=2,
            page=1,
            vacancies=(paid_bengaluru, fee_blocked),
            attribution_text="Unstop Public API",
            attribution_url="https://unstop.com/internships",
            http_status=200,
            latency_ms=12.0,
        ),
    )
    mgr._store_provider_response(
        db_path,
        query=query,
        provider_name="ashby",
        response=ProviderSearchResponse(
            provider_name="ashby",
            total_available=1,
            page=1,
            vacancies=(remote_paid,),
            attribution_text="Ashby Public API",
            attribution_url="https://jobs.ashbyhq.com/atlan",
            http_status=200,
            latency_ms=15.0,
        ),
    )


def test_sqlite_schema_quarantines_fee_roles_and_tracks_metrics(tmp_path: Path) -> None:
    db_path = tmp_path / "intern_test.db"
    init_database(db_path)

    # Confirm updated CHECK constraint allows 'ashby' and 'unstop'
    conn = sqlite3.connect(db_path)
    ddl = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='job_vacancies'"
    ).fetchone()[0]
    conn.close()
    assert "'ashby'" in ddl and "'unstop'" in ddl

    _seed_sample_internships(db_path)

    # Normal listing must EXCLUDE fee-blocked role automatically
    public_paid = list_cached_vacancies(
        db_path, employment_type="internship", paid_stipend_only=True, min_stipend_inr=15000
    )
    titles = [v.title for v in public_paid]
    assert "Python Backend Engineering Intern" in titles
    assert "AI/ML Research Intern" in titles
    assert "Web Development Training Internship" not in titles

    # Admin quarantine helper surfaces blocked / flagged internship cleanly
    flagged = list_flagged_internships_for_admin(db_path)
    assert any(v.external_job_id == "u-fee-999" and v.safety_status == "blocked_fee_required" for v in flagged)

    metrics = get_internship_source_metrics(db_path)
    assert metrics["unstop"]["paid_intern_count"] == 1
    assert metrics["ashby"]["paid_intern_count"] == 1


def test_coach_gathers_filtered_paid_internships_and_renders_finder_page(
    tmp_path: Path, monkeypatch
) -> None:
    db_path = tmp_path / "ui_intern.db"
    init_database(db_path)
    _seed_sample_internships(db_path)

    user = register_user(
        db_path,
        username="aarav2028",
        full_name="Aarav Verma",
        email="aarav2028@example.com",
        password="StrongPassword!123",
        role="user",
    )

    # Test AI Coach internship filter gathering with stipend + batch + remote
    jf = extract_job_filter_from_question(
        "Show remote Python internships with stipends >= 15000 for 2028 batch"
    )
    coach_jobs = _gather_matching_vacancies_for_coach(
        db_path,
        extracted_names=["Python", "SQL", "FastAPI"],
        profile={"experience_level": "student", "preferred_city": "Bengaluru"},
        ext=None,
        recs=[],
        job_filter=jf,
        allow_live_fetch=False,
    )
    assert len(coach_jobs) >= 1
    assert coach_jobs[0]["compensation_status"] == "confirmed_paid"
    assert coach_jobs[0]["stipend_monthly_inr"] >= 15000

    # Render Streamlit Paid Internship Finder page cleanly via AppTest (offline stubbed auto-boot)
    import views.internships_view as iv_mod

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    monkeypatch.setattr(
        iv_mod,
        "get_runtime_settings",
        lambda: load_settings(project_root=PROJECT_ROOT, environ={"CAREERLENS_DB_PATH": str(db_path), "CAREERLENS_ENV": "testing"}),
    )

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.internships_view import render_internships_page
render_internships_page()
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = user.id
    at.session_state["_cl_intern_auto_hydrated"] = True
    at.run()
    assert len(at.exception) == 0
    markdown_blob = "\n".join(str(m.value) for m in at.markdown)
    assert "Paid IT Internship Finder" in markdown_blob
    assert "Python Backend Engineering Intern" in markdown_blob
    assert "AI/ML Research Intern" in markdown_blob
    assert "Web Development Training Internship" not in markdown_blob

    # Also verify app.py registers Internship Finder inside sidebar pages cleanly
    at_app = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=20)
    at_app.session_state["careerlens_user_id"] = user.id
    at_app.session_state["_cl_seen_auth_splash"] = True
    at_app.session_state["_cl_dash_boot_done"] = True
    at_app.run()
    assert len(at_app.exception) == 0
    nav_pages = at_app.session_state["_cl_nav_pages"]
    assert nav_pages["jobs"].title == "Jobs"
    assert nav_pages["jobs"].url_path == "job-search"
    assert nav_pages["internships"].title == "Internships"
    assert nav_pages["internships"].url_path == "internship-finder"
    assert nav_pages["saved_jobs"].title == "Saved Jobs & Applications"
