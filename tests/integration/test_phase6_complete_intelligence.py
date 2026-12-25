"""Tests covering Phase 6 Career Intelligence, AI Coach, Readiness, Tracker & Interview."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from careerlens.analytics.charts import (
    build_career_readiness_gauge_figure,
    build_market_demand_skills_figure,
    build_skill_category_radar_figure,
    build_work_mode_pie_figure,
)
from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import (
    append_ai_coach_message,
    clear_ai_coach_messages,
    export_user_data,
    list_ai_coach_messages,
    list_interview_practice_logs,
    list_job_applications,
    list_readiness_history,
    list_saved_jobs,
    list_user_activity,
    list_user_notifications,
    log_interview_practice,
    mark_notification_read,
    remove_saved_job,
    save_readiness_snapshot,
    save_user_job,
    sync_user_notifications,
    update_job_application_status,
    update_privacy_preferences,
)
from careerlens.db.schema import init_database
from careerlens.nlp.ai_coach import generate_coach_reply
from careerlens.nlp.intelligence import (
    analyze_resume_improvements,
    build_career_comparison_table,
    classify_missing_skill_priorities,
    compute_career_readiness,
    summarize_market_skills,
)
from careerlens.nlp.interview_prep import generate_interview_prep_pack
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.nlp.skill_extractor import (
    build_skill_vocabulary_from_records,
    classify_skill_category,
    extract_resume_profile,
)
from careerlens.providers.base import NormalizedVacancy
from careerlens.security.auth import AuthorizationError, register_user


def _seed_two_roles(db_path: Path) -> tuple[int, int]:
    bundle = validate_and_deduplicate_bundle(
        dataset_name="Phase6 Test Taxonomy",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-p6c",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py",
                "isco_group": "2512",
                "nco_2015_code": "2512.01",
                "title": "Python Backend Developer",
                "alt_labels": ["Backend Developer"],
                "description": "Design FastAPI REST backends and relational SQL databases.",
                "category_name": "Python Development",
                "source_attribution": "ESCO",
            },
            {
                "occupation_code": "occ-da",
                "isco_group": "2521",
                "nco_2015_code": "2521.01",
                "title": "Data Analyst",
                "alt_labels": ["BI Analyst"],
                "description": "Analyze SQL datasets and build visual dashboards.",
                "category_name": "Data Analytics",
                "source_attribution": "ESCO",
            },
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python (computer programming)",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python language",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-sql",
                "preferred_label": "SQL",
                "skill_type": "knowledge",
                "reuse_level": "sector-specific",
                "description": "Structured query language",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-docker",
                "preferred_label": "Docker",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Container runtime",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-py", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-sql", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-docker", "relation_type": "optional"},
            {"occupation_code": "occ-da", "skill_code": "sk-sql", "relation_type": "essential"},
        ],
        strict_mode=True,
    )
    res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res.dataset_version_id)
    from careerlens.db.connection import get_connection

    conn = get_connection(db_path, read_only=True)
    try:
        rows = conn.execute("SELECT id, title FROM occupations ORDER BY id ASC;").fetchall()
        return int(rows[0]["id"]), int(rows[1]["id"])
    finally:
        conn.close()


def test_readiness_priority_comparison_resume_coach_and_charts(tmp_path: Path) -> None:
    """Verify Readiness (student fairness), Priority Engine, Comparison, Resume Coach & Charts."""
    db_path = tmp_path / "intel.db"
    init_database(db_path)
    occ1, occ2 = _seed_two_roles(db_path)

    # 1. Student with no resume yet still gets transparent unpenalized readiness
    empty_r = compute_career_readiness(
        extraction=None,
        resume_text="",
        target_rec=None,
        experience_level="student",
        self_assessed_skills=["Python"],
    )
    assert 0.0 <= empty_r.score <= 100.0
    assert empty_r.unavailable_signals

    # 2. Resume with Projects & Certifications
    vocab = build_skill_vocabulary_from_records(
        [
            {
                "skill_code": "sk-py",
                "preferred_label": "Python (computer programming)",
                "alt_labels": [],
                "skill_type": "tool_tech",
            },
            {
                "skill_code": "sk-sql",
                "preferred_label": "SQL",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
        ]
    )
    resume_txt = (
        "Ananya Verma\nSkills: Python, SQL, Git\n"
        "Projects:\n- Built FastAPI inventory tracker with SQLite database and 20 pytest tests.\n"
        "- Built CLI log analyzer in Python.\n"
        "Certifications:\n- AWS Certified Cloud Practitioner\n"
        "Education: B.Tech Computer Science 2025\n"
    )
    ext = extract_resume_profile(resume_txt, vocab)
    assert ext.projects
    assert ext.certifications
    assert (
        classify_skill_category("Python", "Python (computer programming)", "tool_tech")
        == "Programming Languages"
    )

    target_rec = {
        "occupation_id": occ1,
        "occupation_title": "Python Backend Developer",
        "essential_coverage": 1.0,
        "optional_coverage": 0.0,
        "missing_essential_skills": ["Docker"],
    }
    full_r = compute_career_readiness(
        extraction=ext,
        resume_text=resume_txt,
        target_rec=target_rec,
        experience_level="fresher",
    )
    assert full_r.score > empty_r.score
    assert build_career_readiness_gauge_figure(full_r.score, full_r.target_role_title) is not None

    # 3. Priority, Comparison, Resume Improvement & Market Visuals
    sample_vac = NormalizedVacancy(
        provider_name="jobsforce",
        external_job_id="jf-1",
        dedup_hash="d1",
        title="Junior Python Docker Engineer",
        company_name="JobsForce India (confidential client)",
        location_raw="Bengaluru, Karnataka, India",
        city="Bengaluru",
        is_remote=False,
        description_snippet="Looking for Docker and Python backend skills.",
        salary_min=600000.0,
        salary_max=900000.0,
        salary_currency="INR",
        salary_period="annual",
        salary_is_predicted=0,
        salary_verified=True,
        redirect_url="https://jobsforceindia.com/apply/jf-1",
        raw_payload_hash="h1",
    )
    priorities = classify_missing_skill_priorities(
        db_path,
        missing_essential=["SQL"],
        missing_optional=["Docker"],
        vacancies=[sample_vac],
    )
    assert priorities[0].priority == "High"
    cmp_rows = build_career_comparison_table(
        db_path, occupation_ids=[occ1, occ2], user_skills=["Python (computer programming)"]
    )
    assert len(cmp_rows) == 2

    imp = analyze_resume_improvements(resume_text=resume_txt, extraction=ext, target_rec=target_rec)
    assert 0.0 < imp.completeness_score <= 100.0
    assert "not an employer ats guarantee" in imp.disclaimer.lower()

    mkt_sk = summarize_market_skills([sample_vac], ["Python", "Docker", "Kubernetes"])
    assert dict(mkt_sk)["Docker"] == 1
    assert build_market_demand_skills_figure(mkt_sk) is not None
    assert build_work_mode_pie_figure([sample_vac]) is not None
    assert (
        build_skill_category_radar_figure(
            {"Programming Languages": 2, "Databases": 1, "Developer Tools": 1},
            {"Programming Languages": 2, "Databases": 2, "Developer Tools": 2},
        )
        is not None
    )


def test_ai_coach_consent_fallback_mocked_gemini_and_tracking_isolation(tmp_path: Path) -> None:
    """Verify AI Coach consent/unconfigured/mocked Gemini + Interview/Tracker/Notification IDOR."""
    db_path = tmp_path / "coach_track.db"
    init_database(db_path)
    occ1, _ = _seed_two_roles(db_path)

    owner = register_user(
        db_path, username="u_one", email="u1@example.in", full_name="U One", password="UserPass2026"
    )
    other = register_user(
        db_path, username="u_two", email="u2@example.in", full_name="U Two", password="UserPass2026"
    )

    # 1. Unconfigured fallback never simulates fake AI output
    cfg_none = load_settings(project_root=tmp_path, environ={})
    r_none = generate_coach_reply(
        settings=cfg_none,
        question="What should I learn next?",
        consent_external_ai=False,
        workspace_context={"target_category": "Python Development"},
    )
    assert r_none.status == "unconfigured"
    assert "not ai-generated output" in r_none.reply_text.lower()

    # 2. Key set & workspace sharing OFF -> general Gemini chat works without sending workspace data
    seen_bodies: list[str] = []

    def _gem_general(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(request.content.decode("utf-8", errors="ignore"))
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "Start with Python fundamentals and clean SQL."}]}}]
            },
        )

    cfg_key = load_settings(project_root=tmp_path, environ={"GEMINI_API_KEY": "secret-gem-1234"})
    r_noconsent = generate_coach_reply(
        settings=cfg_key,
        question="What next?",
        consent_external_ai=False,
        workspace_context={"top_role": "PRIVATE_ROLE_X", "extracted_skills": ["PRIVATE_SK_Y"]},
        transport=httpx.MockTransport(_gem_general),
    )
    assert r_noconsent.status == "live_ai"
    assert r_noconsent.used_context_summary == {}
    assert "PRIVATE_ROLE_X" not in seen_bodies[0]
    assert "PRIVATE_SK_Y" not in seen_bodies[0]

    # 3. Consent ON + Mocked Gemini HTTP 200 & Error fallback (never leaks API key)
    def _gem_ok(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-goog-api-key"] == "secret-gem-1234"
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "Focus on SQL and Docker next."}]}}]
            },
        )

    r_live = generate_coach_reply(
        settings=cfg_key,
        question="What next?",
        consent_external_ai=True,
        workspace_context={"top_role": "Python Backend Developer"},
        transport=httpx.MockTransport(_gem_ok),
    )
    assert r_live.status == "live_ai"
    assert "SQL and Docker" in r_live.reply_text

    r_err = generate_coach_reply(
        settings=cfg_key,
        question="What next?",
        consent_external_ai=True,
        workspace_context={},
        transport=httpx.MockTransport(lambda _: httpx.Response(503)),
    )
    assert r_err.status == "provider_error"
    assert "secret-gem-1234" not in r_err.reply_text

    # 4. Persistence & IDOR isolation across Chat, Tracker, Readiness, Notifications & Interview
    append_ai_coach_message(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        role="user",
        provider_name="user",
        message_text="Hi",
    )
    assert len(list_ai_coach_messages(db_path, actor=owner, target_user_id=owner.id)) == 1
    with pytest.raises(AuthorizationError):
        list_ai_coach_messages(db_path, actor=other, target_user_id=owner.id)
    assert clear_ai_coach_messages(db_path, actor=owner, target_user_id=owner.id) == 1

    saved = save_user_job(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        provider_name="jobsforce",
        external_job_id="id-1",
        dedup_hash="dh-1",
        title="Python Intern",
        company_name="JobsForce India (confidential client)",
        location_raw="Pune, India",
        is_remote=False,
        category_tag="IT",
        redirect_url="https://jobsforceindia.com/apply/id-1",
        salary_text="INR 180,000 - 240,000 (annual, verified)",
        skill_match_pct=75.0,
    )
    assert len(list_saved_jobs(db_path, actor=owner, target_user_id=owner.id)) == 1
    apps = list_job_applications(db_path, actor=owner, target_user_id=owner.id)
    assert apps[0]["status"] == "Saved"
    upd = update_job_application_status(
        db_path,
        actor=owner,
        application_id=int(apps[0]["id"]),
        status="Interview scheduled",
        notes="Round 1 technical booked",
    )
    assert upd["status"] == "Interview scheduled"
    with pytest.raises(AuthorizationError):
        update_job_application_status(
            db_path, actor=other, application_id=int(apps[0]["id"]), status="Rejected"
        )
    assert remove_saved_job(db_path, actor=owner, saved_job_id=int(saved["id"])) is True

    save_readiness_snapshot(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        resume_id=None,
        occupation_id=occ1,
        readiness_score=72.5,
        required_cov=0.8,
        optional_cov=0.5,
        project_score=1.0,
        experience_score=0.5,
        completeness_score=0.8,
        explanation={"note": "test"},
    )
    assert len(list_readiness_history(db_path, actor=owner, target_user_id=owner.id)) == 1

    pack = generate_interview_prep_pack(
        role_title="Python Backend Developer",
        matched_skills=["Python"],
        missing_skills=["Docker"],
        opportunity_mode="Internship",
    )
    assert len(pack) >= 4
    log_interview_practice(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        occupation_id=occ1,
        role_title="Python Backend Developer",
        question_type=pack[0].question_type,
        question_text=pack[0].question,
        confidence_rating=4,
    )
    assert len(list_interview_practice_logs(db_path, actor=owner, target_user_id=owner.id)) == 1

    notifs = sync_user_notifications(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        notifications=[
            {"notif_key": "k1", "title": "Goal", "message": "Set goal", "severity": "info"}
        ],
    )
    assert notifs[0]["is_read"] == 0
    assert (
        mark_notification_read(db_path, actor=owner, notification_id=int(notifs[0]["id"])) is True
    )
    assert list_user_notifications(db_path, actor=owner, target_user_id=owner.id)[0]["is_read"] == 1
    assert list_user_activity(db_path, actor=owner, target_user_id=owner.id)

    update_privacy_preferences(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        consent_resume_storage=True,
        consent_analytics_aggregation=True,
        consent_external_ai=True,
        retention_days=90,
    )
    exported = export_user_data(db_path, actor=owner, target_user_id=owner.id)
    assert exported["privacy_preferences"]["consent_external_ai"] is True
    assert len(exported["readiness_history"]) == 1
    assert len(exported["interview_practice_logs"]) == 1


def test_phase6_new_views_apptest_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise Dashboard, AI Coach, Interview Prep & Privacy AI Consent via Streamlit AppTest."""
    db_path = tmp_path / "app_p6.db"
    uploads_dir = tmp_path / "uploads"
    backups_dir = tmp_path / "backups"
    uploads_dir.mkdir()
    backups_dir.mkdir()
    init_database(db_path)
    _seed_two_roles(db_path)

    user = register_user(
        db_path,
        username="kavya.it",
        email="kavya@example.in",
        full_name="Kavya Iyer",
        password="KavyaPass2026",
    )
    process_and_store_resume(
        db_path,
        uploads_dir,
        actor=user,
        filename="kavya_cv.txt",
        content=(
            b"Kavya Iyer\nSkills: Python, SQL, Git\n"
            b"Projects:\n- Built FastAPI analytics tracker with SQLite.\n"
            b"Education: B.Tech Computer Science 2025\n"
        ),
    )

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(uploads_dir))
    monkeypatch.setenv("CAREERLENS_BACKUPS_DIR", str(backups_dir))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    view_dir = Path(__file__).resolve().parents[2] / "views"

    # 1. Dashboard renders with Readiness Gauge & Notification Mark Read
    at_dash = AppTest.from_file(str(view_dir / "dashboard_view.py"), default_timeout=15)
    at_dash.session_state["careerlens_user_id"] = user.id
    at_dash.run()
    assert not at_dash.exception
    assert any("Welcome back" in md.value for md in at_dash.markdown)
    assert all("Kavya Iyer" not in md.value for md in at_dash.markdown)

    # 2. AI Coach runs safely unconfigured without exception
    at_coach = AppTest.from_file(str(view_dir / "coach_view.py"), default_timeout=15)
    at_coach.session_state["careerlens_user_id"] = user.id
    at_coach.run()
    assert not at_coach.exception
    [b for b in at_coach.button if b.label == "What skills should I learn next?"][0].click().run()
    assert not at_coach.exception
    assert any("Local Workspace Summary" in md.value for md in at_coach.markdown)

    # 3. Interview Prep logs question
    at_int = AppTest.from_file(str(view_dir / "interview_view.py"), default_timeout=15)
    at_int.session_state["careerlens_user_id"] = user.id
    at_int.session_state["cl_interview_active_tab"] = "Question Bank (6 Categories)"
    at_int.run()
    assert not at_int.exception
    [b for b in at_int.button if b.label == "Mark Practiced"][0].click().run()
    assert not at_int.exception
    assert any("Logged practice progress" in s.value for s in at_int.success)
