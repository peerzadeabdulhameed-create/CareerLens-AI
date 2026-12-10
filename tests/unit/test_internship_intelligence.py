"""Unit tests for stipend extraction, false-internship bug prevention, student eligibility & safety rules."""

from __future__ import annotations

import httpx

from careerlens.config import load_settings
from careerlens.nlp.coach_visuals import (
    extract_job_filter_from_question,
    plan_coach_response_intent,
)
from careerlens.providers.ashby import AshbyJobBoardProvider
from careerlens.providers.base import (
    JobSearchQuery,
    NormalizedVacancy,
    extract_experience_and_education,
    normalize_employment_type,
)
from careerlens.providers.internship_intelligence import (
    IT_INTERNSHIP_DOMAINS,
    check_student_eligibility,
    enrich_vacancy_internship_fields,
    evaluate_internship_safety,
    extract_stipend_metadata,
    extract_student_eligibility,
    matches_internship_domain,
)
from careerlens.providers.unstop import UnstopInternshipsProvider


def test_false_internship_substring_bug_fixed() -> None:
    """Titles containing 'Internal' or 'International' must NEVER classify as internships."""
    for title in (
        "Senior Internal Audit Manager",
        "Engineering Manager - Internal Systems",
        "Principal Security Architect - Internal Tools",
        "International Accounts Receivable Lead",
    ):
        emp = normalize_employment_type(
            title=title,
            contract_raw="",
            description="8+ years managing enterprise internal workflows.",
        )
        exp_tier, _, _, _ = extract_experience_and_education(
            title, "8+ years managing enterprise internal workflows.", employment_type=emp
        )
        assert emp != "internship"
        assert exp_tier != "internship"

    assert normalize_employment_type(title="Software Engineering Intern", contract_raw="", description="") == "internship"
    assert normalize_employment_type(title="Backend Developer Internship 2028", contract_raw="", description="") == "internship"


def test_all_twenty_it_domains_and_matching() -> None:
    assert len(IT_INTERNSHIP_DOMAINS) == 20
    vac = NormalizedVacancy(
        provider_name="unstop",
        external_job_id="u1",
        dedup_hash="d1",
        title="Backend Python FastAPI Intern",
        company_name="Razorpay",
        location_raw="Bengaluru",
        required_skills=("Python", "FastAPI", "PostgreSQL"),
        description_snippet="Build REST APIs and microservices in Python.",
        redirect_url="https://unstop.com/internships/u1",
        apply_url="https://unstop.com/internships/u1",
        raw_payload_hash="hash-u1",
    )
    assert matches_internship_domain(vac, "Python Development") is True
    assert matches_internship_domain(vac, "Backend Development") is True
    assert matches_internship_domain(vac, "UI/UX") is False


def test_stipend_metadata_six_states_and_annual_ctc_guard() -> None:
    """Never misclassify annual LPA/CTC as monthly stipend; preserve all 6 stipend categories."""
    # 1. Confirmed monthly stipend
    paid = extract_stipend_metadata(
        "Python Backend Intern",
        "Monthly Stipend: INR 25,000 - 30,000 per month in Bengaluru.",
    )
    assert paid["compensation_status"] == "confirmed_paid"
    assert paid["stipend_monthly_inr"] == 25000.0

    # Annual CTC / LPA must NOT turn into monthly stipend
    ctc_only = extract_stipend_metadata(
        "Software Intern",
        "PPO conversion CTC up to 12 LPA - 15 LPA after graduation.",
    )
    assert ctc_only["compensation_status"] == "not_disclosed"
    assert ctc_only["stipend_monthly_inr"] is None

    # 2. Paid undisclosed
    paid_undisc = extract_stipend_metadata(
        "Cloud Engineering Intern",
        "This is a paid internship with competitive stipend provided.",
    )
    assert paid_undisc["compensation_status"] == "paid_undisclosed"
    assert paid_undisc["stipend_monthly_inr"] is None

    # 3. Performance-based
    perf = extract_stipend_metadata(
        "Web Developer Intern",
        "Performance-based stipend depending on deliverables.",
    )
    assert perf["compensation_status"] == "performance_based"

    # 4. Unpaid
    unpaid = extract_stipend_metadata(
        "Frontend Intern",
        "This is an unpaid learning internship without remuneration.",
    )
    assert unpaid["compensation_status"] == "unpaid"

    # 5. Not disclosed
    undisc = extract_stipend_metadata(
        "Software Engineering Intern",
        "Work with mentors on production web services.",
    )
    assert undisc["compensation_status"] == "not_disclosed"

    # 6. Fee detected
    fee = extract_stipend_metadata(
        "IT Training Internship",
        "Students must pay a registration fee of Rs 1500.",
        has_student_fee=True,
    )
    assert fee["compensation_status"] == "fee_required"


def test_eligibility_extraction_and_hard_batch_gate() -> None:
    desc = (
        "Eligibility: B.Tech / M.Tech in CSE/IT, 2027 and 2028 graduating batch, "
        "minimum CGPA 7.5, duration 6 months, pre-final year students. Apply before 2027-02-15."
    )
    elig = extract_student_eligibility("AI/ML Intern", desc)
    assert "B.Tech" in elig["eligible_degrees"]
    assert 2027 in elig["eligible_grad_years"]
    assert 2028 in elig["eligible_grad_years"]
    assert elig["min_cgpa"] == 7.5
    assert elig["duration_text"] == "6 months"
    assert elig["application_deadline"] == "2027-02-15"

    vac = enrich_vacancy_internship_fields(
        NormalizedVacancy(
            provider_name="greenhouse",
            external_job_id="gh1",
            dedup_hash="ghhash1",
            title="AI/ML Intern",
            company_name="Stripe",
            location_raw="Bengaluru",
            employment_type="internship",
            experience_tier="internship",
            description_snippet=desc,
            apply_url="https://stripe.com/jobs/1",
            redirect_url="https://stripe.com/jobs/1",
            raw_payload_hash="hash-gh1",
        )
    )
    ok_2028, reasons_2028 = check_student_eligibility(vac, grad_year=2028, degree="B.Tech", cgpa=8.2)
    assert ok_2028 is True and reasons_2028 == ()

    ok_2026, reasons_2026 = check_student_eligibility(vac, grad_year=2026, degree="B.Tech", cgpa=8.2)
    assert ok_2026 is False and any("Batch mismatch" in r for r in reasons_2026)

    ok_low_cgpa, reasons_cgpa = check_student_eligibility(vac, grad_year=2028, degree="B.Tech", cgpa=6.5)
    assert ok_low_cgpa is False and any("CGPA mismatch" in r for r in reasons_cgpa)


def test_safety_verification_blocks_student_fees_without_fabrication() -> None:
    st_official, fee_off, flags_off = evaluate_internship_safety(
        company_name="Google",
        apply_url="https://www.google.com/about/careers/applications/jobs/results/123",
        redirect_url="",
        description_text="Paid SWE Intern in Bengaluru. Free to apply.",
        provider_name="company_feeds",
    )
    assert st_official == "verified_official"
    assert fee_off == "confirmed_no_fee"
    assert "official_source_or_ats_domain" in flags_off

    st_blocked, fee_blocked, flags_blocked = evaluate_internship_safety(
        company_name="Unknown Training Corp",
        apply_url="https://forms.example.com/register",
        redirect_url="",
        description_text="Pay registration fee INR 999 for internship training and certificate.",
        provider_name="unstop",
        explicit_is_paid_fee=True,
        reg_fee_amount=999.0,
    )
    assert st_blocked == "blocked_fee_required"
    assert fee_blocked == "fee_required"
    assert len(flags_blocked) >= 1


def test_ashby_and_unstop_providers_normalize_and_extract_compensation(tmp_path) -> None:
    settings = load_settings(project_root=tmp_path)

    def _ashby_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "ash-101",
                        "title": "Software Engineering Intern",
                        "location": "Bengaluru, India",
                        "employmentType": "Intern",
                        "isRemote": False,
                        "publishedAt": "2026-12-01T10:00:00Z",
                        "jobUrl": "https://jobs.ashbyhq.com/atlan/ash-101",
                        "descriptionPlain": "Python backend engineering intern for 2028 batch. 6 months.",
                        "compensation": {
                            "compensationTierSummary": "INR 50,000 / month",
                            "summaryComponents": [
                                {
                                    "compensationType": "Salary",
                                    "currencyCode": "INR",
                                    "interval": "MONTHLY",
                                    "minValue": 50000,
                                    "maxValue": 60000,
                                }
                            ],
                        },
                    }
                ]
            },
        )

    ashby = AshbyJobBoardProvider(
        settings, transport=httpx.MockTransport(_ashby_transport)
    )
    resp_a = ashby.search(JobSearchQuery(keywords="Atlan intern", location="Bengaluru"))
    assert len(resp_a.vacancies) == 1
    va = resp_a.vacancies[0]
    assert va.provider_name == "ashby"
    assert va.employment_type == "internship"
    assert va.compensation_status == "confirmed_paid"
    assert va.stipend_monthly_inr == 50000.0
    assert 2028 in va.eligible_grad_years

    def _unstop_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "total": 2,
                    "data": [
                        {
                            "id": 1845019,
                            "title": "Product Development Internship",
                            "organisation": {"name": "XShare"},
                            "isPaid": False,
                            "regn_open": 1,
                            "end_date": "2026-12-19T00:00:00+05:30",
                            "seo_url": "https://unstop.com/internships/product-dev-1845019",
                            "required_skills": [{"skill_name": "Python"}, {"skill_name": "React"}],
                            "jobDetail": {
                                "paid_unpaid": "paid",
                                "pay_in": "monthly",
                                "currency": "fa-rupee",
                                "min_salary": 45000,
                                "max_salary": 45000,
                                "type": "wfh",
                                "locations": [],
                                "not_disclosed": False,
                            },
                            "regnRequirements": {
                                "end_regn_dt": "2026-12-19T00:00:00+05:30",
                                "eligibility": '{"studentPassoutYearsSelected":[2027,2028],"engineering":[{"course":"btech"},{"course":"mtech"}]}',
                            },
                        },
                        {
                            "id": 999999,
                            "title": "Telecalling Sales Internship",
                            "organisation": {"name": "NonIT Corp"},
                            "isPaid": False,
                            "regn_open": 1,
                            "end_date": "2026-12-20T00:00:00+05:30",
                            "seo_url": "https://unstop.com/internships/sales-999999",
                            "jobDetail": {"paid_unpaid": "paid", "min_salary": 5000, "pay_in": "monthly"},
                        },
                    ],
                }
            },
        )

    unstop = UnstopInternshipsProvider(
        settings, transport=httpx.MockTransport(_unstop_transport)
    )
    resp_u = unstop.search(JobSearchQuery(keywords="Python intern"))
    assert len(resp_u.vacancies) == 1  # Telecalling sales internship excluded!
    vu = resp_u.vacancies[0]
    assert vu.provider_name == "unstop"
    assert vu.compensation_status == "confirmed_paid"
    assert vu.stipend_monthly_inr == 45000.0
    assert vu.is_remote is True
    assert vu.eligible_grad_years == (2027, 2028)
    assert "Python" in vu.required_skills


def test_coach_query_extraction_handles_stipend_batch_remote_and_companies() -> None:
    qf = extract_job_filter_from_question(
        "Find paid IT internships in Bengaluru with stipend >= ₹15,000 for 2028 batch"
    )
    assert qf.internship_only is True
    assert qf.paid_only is True
    assert qf.min_stipend_inr == 15000
    assert qf.grad_year == 2028
    assert qf.city_filter == "Bengaluru"

    qf_multi = extract_job_filter_from_question(
        "Find official Google, Microsoft and Amazon internships for remote Python developers"
    )
    assert qf_multi.internship_only is True
    assert qf_multi.remote_only is True
    assert set(["Google", "Microsoft", "Amazon"]).issubset(set(qf_multi.mentioned_companies))
    plan = plan_coach_response_intent("Show remote Python internships with stipends")
    assert plan.requires_live_jobs is True
    assert plan.preferred_format == "job_cards"


def test_employer_logo_resolution_caching_aggregator_guard_and_onerror_fallback() -> None:
    from careerlens.providers.companies import (
        build_company_logo_badge,
        is_valid_employer_logo_url,
        load_company_logo_data_uri,
        register_verified_employer_logo,
    )

    # Extra early-career / Ashby / govt verified local logos exist
    assert load_company_logo_data_uri("atlan") is not None
    assert load_company_logo_data_uri("notion") is not None
    assert load_company_logo_data_uri("meity_c2s") is not None

    # Aggregator or HTTP URLs must NEVER pass as hiring employer logos
    assert is_valid_employer_logo_url("https://d8it4huxumps7.cloudfront.net/unstop-default.png") is False
    assert is_valid_employer_logo_url("https://boards.greenhouse.io/logo.png") is False
    assert is_valid_employer_logo_url("http://insecure.example.com/logo.png") is False
    assert (
        is_valid_employer_logo_url(
            "https://d8it4huxumps7.cloudfront.net/uploads/images/150x150/6b1408e7_organisation_image-123.png"
        )
        is True
    )

    # Registered real employer logo renders with inline onerror monogram fallback
    reg = register_verified_employer_logo(
        "SampleHiringCorp",
        "https://cdn.example.com/assets/samplehiringcorp-logo.png",
    )
    assert reg == "https://cdn.example.com/assets/samplehiringcorp-logo.png"
    badge_html = build_company_logo_badge("SampleHiringCorp", size_px=48)
    assert "width:48px;height:48px" in badge_html
    assert "onerror=" in badge_html
    assert "cl-logo-fb" in badge_html

    # Aggregator fallback returns initials monogram cleanly (no <img>)
    fb_only = build_company_logo_badge(
        "NoLogo Startup Pvt Ltd",
        fallback_logo_url="https://unstop.com/logo.png",
    )
    assert "<img" not in fb_only
    assert "NL" in fb_only or "NS" in fb_only
