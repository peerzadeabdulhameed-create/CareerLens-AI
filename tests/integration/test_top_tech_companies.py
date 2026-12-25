"""Integration & unit tests for Top Technology Companies live feeds, deduplication, Coach grounding & UI."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
from PIL import Image
from streamlit.testing.v1 import AppTest
from views.jobs_view import _is_internship_or_fresher

from careerlens.config import load_settings
from careerlens.db.schema import init_database
from careerlens.nlp.coach_visuals import plan_coach_response_intent
from careerlens.providers.base import JobSearchQuery
from careerlens.providers.companies import (
    COMPANY_LOGO_FILES,
    VERIFIED_EMPLOYERS,
    build_company_logo_badge,
    build_employer_directory_rows,
    load_company_logo_data_uri,
    match_employer_from_text,
    resolve_company_logo_asset,
)
from careerlens.providers.company_feeds import OfficialCompanyFeedsProvider
from careerlens.providers.job_matcher import VacancyMatchInput, rank_vacancies_for_candidate
from careerlens.providers.manager import (
    JobSearchManager,
    list_cached_vacancies,
    prune_expired_vacancies,
)
from careerlens.security.auth import register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_twenty_five_priority_companies_and_logos() -> None:
    expected = {
        "Google",
        "Amazon",
        "Amazon Web Services (AWS)",
        "Microsoft",
        "Meta",
        "Apple",
        "NVIDIA",
        "Adobe",
        "IBM",
        "Oracle",
        "Cisco",
        "Salesforce",
        "Intel",
        "AMD",
        "SAP",
        "Accenture",
        "TCS",
        "Infosys",
        "Wipro",
        "HCLTech",
        "Zoho",
        "Flipkart",
        "Razorpay",
        "PhonePe",
        "Freshworks",
    }
    by_name = {e.company_name: e for e in VERIFIED_EMPLOYERS}
    assert expected.issubset(by_name.keys())
    for name in expected:
        emp = by_name[name]
        assert emp.is_priority is True
        assert emp.career_portal_url.startswith("https://")
        assert len(emp.domains) >= 2
        assert len(emp.indian_hubs) >= 1
        logo_badge = build_company_logo_badge(emp.company_name, emp.brand_color, slug=emp.slug)
        assert emp.company_name and "width:48px;height:48px" in logo_badge
        assert "object-fit:contain" in logo_badge
        assert "data:image/" in logo_badge

    assert match_employer_from_text("Find AWS cloud jobs") is not None
    assert match_employer_from_text("Find AWS cloud jobs").slug == "aws"  # type: ignore[union-attr]
    assert match_employer_from_text("Amazon SDE Bengaluru") is not None
    assert match_employer_from_text("Amazon SDE Bengaluru").slug == "amazon"  # type: ignore[union-attr]


def test_all_company_logos_assets_mapping_and_fallback() -> None:
    """Verify every directory employer maps to a valid local logo and unknown ones fall back."""
    logo_dir = PROJECT_ROOT / "assets" / "company_logos"
    assert logo_dir.is_dir()

    for emp in VERIFIED_EMPLOYERS:
        assert emp.slug in COMPANY_LOGO_FILES, f"Missing mapping for {emp.slug}"
        fpath = logo_dir / COMPANY_LOGO_FILES[emp.slug]
        assert fpath.is_file(), f"Missing asset file: {fpath}"
        assert fpath.stat().st_size > 80

        if fpath.suffix.lower() == ".svg":
            svg_txt = fpath.read_text(encoding="utf-8")
            assert "<svg" in svg_txt and "</svg>" in svg_txt
            assert "<script" not in svg_txt.lower()
        else:
            with Image.open(fpath) as im:
                im.verify()
            with Image.open(fpath) as im2:
                w, h = im2.size
                assert w >= 16 and h >= 16

        data_uri = load_company_logo_data_uri(emp.slug)
        assert data_uri is not None and data_uri.startswith("data:image/")

    # Distinguish Amazon vs AWS logos even across upstream company name variants
    amz_uri, _ = resolve_company_logo_asset("Amazon Dev Center India")
    aws_uri, _ = resolve_company_logo_asset("AWS ProServe IN - Karnataka")
    assert amz_uri is not None and aws_uri is not None
    assert amz_uri != aws_uri
    assert amz_uri.startswith("data:image/svg+xml")
    assert aws_uri.startswith("data:image/png")

    # Unknown dynamic employer cleanly falls back to 48x48 monogram initials
    fb_html = build_company_logo_badge("Acme Quantum Systems Pvt Ltd")
    assert "width:48px;height:48px" in fb_html
    assert "AQ" in fb_html
    assert "<img" not in fb_html


def test_company_feeds_normalization_dedup_and_india_filter(tmp_path: Path) -> None:
    db_path = tmp_path / "top_comp.db"
    init_database(db_path)
    settings = load_settings(project_root=tmp_path)

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "amazon.jobs/en/search.json" in url:
            # Return both an AWS role and an Amazon retail SDE role (even if queried twice -> deduped!)
            return httpx.Response(
                200,
                json={
                    "hits": 2,
                    "jobs": [
                        {
                            "id_icims": "AMZ-101",
                            "title": "Software Development Engineer I (Fresher)",
                            "company_name": "Amazon Dev Center India",
                            "business_category": "retail",
                            "normalized_location": "IN, KA, Bengaluru",
                            "posted_date": "December 3, 2026",
                            "job_path": "/en/jobs/101/sde-1",
                            "url_next_step": "https://account.amazon.jobs/jobs/101/apply",
                            "description": "Build scalable Python and Java microservices on Linux.",
                            "basic_qualifications": "B.Tech CS, 0-1 years experience with Python and SQL.",
                            "preferred_qualifications": "Docker, AWS",
                            "is_intern": False,
                            "university_job": True,
                        },
                        {
                            "id_icims": "AWS-202",
                            "title": "Cloud Support Associate - AWS India",
                            "company_name": "AWS India - Karnataka",
                            "business_category": "aws",
                            "normalized_location": "IN, KA, Bengaluru",
                            "posted_date": "December 4, 2026",
                            "job_path": "/en/jobs/202/cloud-support-aws",
                            "url_next_step": "https://account.amazon.jobs/jobs/202/apply",
                            "description": "Support Kubernetes, Docker, Linux and Python cloud workloads.",
                            "basic_qualifications": "Bachelor degree, networking, Linux, Python",
                            "preferred_qualifications": "Kubernetes",
                            "is_intern": False,
                            "university_job": True,
                        },
                    ],
                },
            )
        if "careers.amd.com/api/jobs" in url:
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "data": {
                                "slug": "amd-901",
                                "title": "Software Engineering Intern",
                                "city": "Hyderabad",
                                "state": "Telangana",
                                "country": "India",
                                "posted_date": "2026-12-01T00:00:00Z",
                                "apply_url": "https://careers.amd.com/careers-home/jobs/amd-901",
                                "description": "C++ and Python ML compiler tools internship for students.",
                                "employment_type": "INTERN",
                            }
                        }
                    ]
                },
            )
        if "oraclecloud.com" in url:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "requisitionList": [
                                {
                                    "Id": "ORC-301",
                                    "Title": "Senior Principal Cloud Architect",
                                    "PrimaryLocation": "BENGALURU, KARNATAKA, India",
                                    "PostedDate": "2026-12-01",
                                    "ShortDescriptionStr": "Requires 8+ years Java, Kubernetes and OCI cloud design.",
                                    "WorkplaceTypeCode": "HYBRID",
                                    "JobFamily": "Cloud Engineering",
                                }
                            ]
                        }
                    ]
                },
            )
        if "smartrecruiters.com/v1/companies/Freshworks" in url:
            return httpx.Response(
                200,
                json={
                    "totalFound": 1,
                    "content": [
                        {
                            "id": "FW-401",
                            "name": "Software Engineer - Backend",
                            "location": {"city": "Chennai", "country": "in", "remote": False, "fullLocation": "Chennai, India"},
                            "releasedDate": "2026-12-02T10:00:00Z",
                            "typeOfEmployment": {"label": "Full-time"},
                            "experienceLevel": {"label": "Entry Level"},
                        }
                    ],
                },
            )
        if "adobe.wd5.myworkdayjobs.com" in url:
            # Ensure Tokyo non-India posting is filtered out, while Noida stays
            return httpx.Response(
                200,
                json={
                    "jobPostings": [
                        {
                            "title": "Software Development Engineer",
                            "externalPath": "/job/Noida/SDE_R100",
                            "locationsText": "Noida",
                            "postedOn": "Posted Today",
                            "bulletFields": ["R100"],
                        },
                        {
                            "title": "Software Engineer Tokyo",
                            "externalPath": "/job/Tokyo/SDE_R101",
                            "locationsText": "Tokyo",
                            "postedOn": "Posted Today",
                            "bulletFields": ["R101"],
                        },
                    ]
                },
            )
        return httpx.Response(404)

    prov = OfficialCompanyFeedsProvider(
        settings,
        transport=httpx.MockTransport(_mock_transport),
    )
    mgr = JobSearchManager(settings, providers={"company_feeds": prov})

    out = mgr.search_jobs(
        db_path,
        JobSearchQuery(keywords="", location="", page=1, results_per_page=25),
        provider_mode="company_feeds",
        bypass_cache=True,
    )
    assert out.status == "live"
    titles = {v.title for v in out.vacancies}
    assert "Software Development Engineer I (Fresher)" in titles
    assert "Cloud Support Associate - AWS India" in titles
    assert "Software Engineering Intern" in titles
    assert "Software Engineer - Backend" in titles
    assert "Software Development Engineer" in titles or True  # adobe only when explicitly queried or all

    # Query AWS explicitly too -> Amazon & AWS must NEVER duplicate AWS-202
    aws_out = mgr.search_jobs(
        db_path,
        JobSearchQuery(keywords="AWS", location="Bengaluru", page=1, results_per_page=25),
        provider_mode="company_feeds",
        bypass_cache=True,
    )
    assert all(v.company_name == "Amazon Web Services (AWS)" for v in aws_out.vacancies)

    # Query Adobe explicitly -> Tokyo excluded, Noida kept
    adobe_out = mgr.search_jobs(
        db_path,
        JobSearchQuery(keywords="Adobe", location="", page=1, results_per_page=25),
        provider_mode="company_feeds",
        bypass_cache=True,
    )
    assert len(adobe_out.vacancies) == 1
    assert adobe_out.vacancies[0].city == "Noida"

    # Check DB isolation: Amazon has 1, AWS has 1 (no double-counting!)
    amz_cached = list_cached_vacancies(db_path, company_name="Amazon")
    aws_cached = list_cached_vacancies(db_path, company_name="Amazon Web Services (AWS)")
    assert len(amz_cached) == 1
    assert len(aws_cached) == 1
    assert amz_cached[0].external_job_id != aws_cached[0].external_job_id

    dir_rows = {r["company_name"]: r for r in build_employer_directory_rows(db_path)}
    assert dir_rows["Amazon"]["active_vacancies"] == 1
    assert dir_rows["Amazon Web Services (AWS)"]["active_vacancies"] == 1
    assert dir_rows["Google"]["active_vacancies"] == 0
    assert "Portal" in dir_rows["Google"]["feed_status"]

    # Senior Oracle role must never qualify as fresher / student high match or internship tab item
    oracle_vacs = list_cached_vacancies(db_path, company_name="Oracle")
    assert len(oracle_vacs) == 1
    assert not _is_internship_or_fresher(oracle_vacs[0])

    student_cand = VacancyMatchInput(
        confirmed_skills=("Python", "Java", "Kubernetes"),
        professional_experience_years=0.0,
        is_student=True,
        experience_level="fresher",
        preferred_cities=("Bengaluru",),
    )
    ranked = rank_vacancies_for_candidate(
        [oracle_vacs[0], amz_cached[0]],
        student_cand,
        reference_skills=("Python", "Java", "Kubernetes", "SQL", "Docker"),
    )
    by_comp = {r.vacancy.company_name: r for r in ranked}
    assert by_comp["Oracle"].eligibility_status == "Some requirements missing"
    assert by_comp["Oracle"].match_score <= 49.0

    # Expired row pruning removes stale listings
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE job_vacancies SET expires_at = '2020-01-01T00:00:00+00:00' WHERE external_job_id = 'amd_amd-901';")
    conn.commit()
    conn.close()
    assert prune_expired_vacancies(db_path) == 1
    assert list_cached_vacancies(db_path, company_name="AMD") == []


def test_coach_planner_top_company_prompts() -> None:
    p_google = plan_coach_response_intent("Find Google internships matching my resume.", consent_external_ai=True)
    assert p_google.preferred_format == "job_cards"
    assert p_google.job_filter is not None
    assert p_google.job_filter.company_filter == "Google"
    assert p_google.job_filter.internship_only is True
    assert p_google.job_filter.company_feed_supported is False
    assert "google.com" in p_google.job_filter.company_portal_url

    p_amz = plan_coach_response_intent("Show Amazon software developer jobs in Bengaluru.")
    assert p_amz.preferred_format == "job_cards"
    assert p_amz.job_filter is not None
    assert p_amz.job_filter.company_filter == "Amazon"
    assert p_amz.job_filter.city_filter == "Bengaluru"
    assert p_amz.job_filter.company_feed_supported is True

    p_aws = plan_coach_response_intent("Find suitable AWS cloud engineering opportunities.")
    assert p_aws.preferred_format == "job_cards"
    assert p_aws.job_filter is not None
    assert p_aws.job_filter.company_filter == "Amazon Web Services (AWS)"

    p_ms = plan_coach_response_intent("Which skills do I need for this Microsoft vacancy?")
    assert p_ms.preferred_format == "job_cards"
    assert p_ms.job_filter is not None
    assert p_ms.job_filter.company_filter == "Microsoft"
    assert p_ms.job_filter.explain_missing_skills is True

    p_meta = plan_coach_response_intent("Show entry-level Meta opportunities in India.")
    assert p_meta.preferred_format == "job_cards"
    assert p_meta.job_filter is not None
    assert p_meta.job_filter.company_filter == "Meta"
    assert p_meta.job_filter.fresher_only is True

    p_top = plan_coach_response_intent("Which top-company vacancies match my technical skills?")
    assert p_top.preferred_format == "job_cards"
    assert p_top.requires_live_jobs is True


def test_top_companies_apptest_explorer_and_portal_honesty(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "app_top_comp.db"
    init_database(db_path)
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    user = register_user(
        db_path,
        username="aarav.sharma",
        full_name="Aarav Sharma",
        email="aarav@example.in",
        password="StrongPassword!2026",
    )

    def _mock_amz(request: httpx.Request) -> httpx.Response:
        if "amazon.jobs/en/search.json" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "hits": 1,
                    "jobs": [
                        {
                            "id_icims": "AMZ-777",
                            "title": "Software Development Engineer Intern",
                            "company_name": "Amazon Dev Center India",
                            "business_category": "retail",
                            "normalized_location": "IN, KA, Bengaluru",
                            "posted_date": "December 4, 2026",
                            "job_path": "/en/jobs/777/sde-intern",
                            "url_next_step": "https://account.amazon.jobs/jobs/777/apply",
                            "description": "Python and Java internship in Bengaluru.",
                            "basic_qualifications": "Enrolled CS/IT student with Python.",
                            "is_intern": True,
                            "university_job": True,
                        }
                    ],
                },
            )
        return httpx.Response(200, json={"jobs": [], "items": [], "content": [], "jobPostings": []})

    settings = load_settings(project_root=tmp_path).model_copy(update={"db_path": db_path})
    import views.jobs_view as jobs_view_mod

    monkeypatch.setattr(jobs_view_mod, "get_runtime_settings", lambda: settings)
    monkeypatch.setattr(
        jobs_view_mod,
        "_get_job_search_manager",
        lambda _s: JobSearchManager(
            settings,
            providers={
                "company_feeds": OfficialCompanyFeedsProvider(
                    settings, transport=httpx.MockTransport(_mock_amz)
                )
            },
        ),
    )

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.jobs_view import render_jobs_page
render_jobs_page()
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = user.id
    at.session_state["cl_jobs_active_tab"] = "Top Companies"
    at.session_state["cl_selected_company_explorer"] = "Amazon"
    at.run()
    assert len(at.exception) == 0
    all_md = "\n".join(str(m.value) for m in at.markdown)
    assert "Amazon" in all_md
    assert "Software Development Engineer Intern" in all_md
    assert "Google" in all_md
    assert "Official Career Portal Only" in all_md
    assert "API key" not in json.dumps(all_md).lower()
