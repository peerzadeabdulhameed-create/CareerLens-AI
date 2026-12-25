"""Comprehensive tests for all 6 upgraded Interview Preparation features & security guarantees."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import (
    compute_interview_performance_summary,
    create_interview_session,
    get_interview_session,
    list_coding_submissions,
    list_interview_turns,
    log_coding_submission,
    log_interview_practice,
    record_interview_turn,
    update_interview_session_state,
)
from careerlens.db.schema import init_database
from careerlens.nlp.coding_practice import (
    evaluate_coding_submission,
    get_coding_problem,
    list_coding_problems,
)
from careerlens.nlp.interview_prep import (
    INTERVIEW_CATEGORIES,
    build_candidate_interview_context,
    build_session_final_report,
    evaluate_interview_answer,
    generate_interview_prep_pack,
    generate_mock_interview_question,
)
from careerlens.security.auth import AuthorizationError, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_interview_env(tmp_path: Path):
    db_path = tmp_path / "interview_upgrade.db"
    init_database(db_path)
    bundle = validate_and_deduplicate_bundle(
        dataset_name="Interview Studio Test",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-int",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-be",
                "isco_group": "2512",
                "nco_2015_code": "2512.0101",
                "title": "Python Backend Developer",
                "alt_labels": ["Backend Engineer"],
                "description": "Python FastAPI and PostgreSQL APIs.",
                "category_name": "Python Development",
                "source_attribution": "ESCO + India IT",
            }
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "alt_labels": [],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python programming",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-sql",
                "preferred_label": "SQL",
                "alt_labels": [],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "SQL queries",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-be", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-be", "skill_code": "sk-sql", "relation_type": "optional"},
        ],
        strict_mode=True,
    )
    res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res.dataset_version_id)

    u1 = register_user(
        db_path,
        username="stu.interview1",
        email="stu.int1@example.com",
        full_name="Aarav Verma",
        password="InterviewPass2026!",
    )
    u2 = register_user(
        db_path,
        username="stu.interview2",
        email="stu.int2@example.com",
        full_name="Neha Gupta",
        password="InterviewPass2026!",
    )
    return db_path, u1, u2


def test_ai_mock_question_evaluation_gemini_and_honest_rubric(tmp_path: Path) -> None:
    """Mock interview AI uses consented Gemini cleanly and never fabricates empty/error scores."""
    db_path, u1, _ = _seed_interview_env(tmp_path)
    cand_ctx = build_candidate_interview_context(
        role_title="Python Backend Developer",
        profile={
            "experience_level": "fresher",
            "matched_skills": ["Python"],
            "self_assessed_skills": ["Python"],
        },
        recommendation={"missing_essential_skills": ["PostgreSQL", "Docker"]},
        experience_override="Internship",
    )

    # 1. Consent disabled -> never invokes HTTP transport
    settings_live = load_settings(
        project_root=tmp_path,
        environ={
            "GEMINI_API_KEY": "AIzaFakeKey1234567890",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
        },
    )

    def _forbidden_transport(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Should not call Gemini without consent: {request.url}")

    q_priv = generate_mock_interview_question(
        settings=settings_live,
        consent_external_ai=False,
        allow_external_ai=False,
        candidate_ctx=cand_ctx,
        category="technical",
        turn_index=1,
        transport=httpx.MockTransport(_forbidden_transport),
    )
    assert q_priv.used_ai is False
    assert "Python" in q_priv.question_text or "Backend" in q_priv.question_text

    # Without resume consent, live AI still works but personal skills/gaps/projects stay stripped
    captured_payloads: list[str] = []

    def _capture_gemini(request: httpx.Request) -> httpx.Response:
        captured_payloads.append(request.content.decode("utf-8", errors="ignore"))
        return _ok_gemini(request)

    # 2. Live Gemini consented question + evaluation
    def _ok_gemini(request: httpx.Request) -> httpx.Response:
        body_txt = request.content.decode("utf-8", errors="ignore")
        if "candidate_submitted_answer" in body_txt:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": (
                                            '{"score": 84, "technical_accuracy": 86, '
                                            '"relevance_score": 88, "clarity_score": 80, '
                                            '"strengths": ["Clear FastAPI validation notes"], '
                                            '"missing_points": ["Mention pool timeouts"], '
                                            '"suggested_answer": "Validate payloads cleanly.", '
                                            '"improvement_tips": ["Add latency metrics."]}'
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": (
                                        '{"question_text": "How do you prevent SQL injection '
                                        "and N+1 queries in a Python FastAPI endpoint "
                                        'backed by PostgreSQL?", '
                                        '"focus_topic": "PostgreSQL & API Security", '
                                        '"difficulty": "medium", '
                                        '"expected_concepts": '
                                        '["Parameterized queries", "Eager loading", "Indexing"]}'
                                    )
                                }
                            ]
                        }
                    }
                ]
            },
        )

    q_privacy_ai = generate_mock_interview_question(
        settings=settings_live,
        consent_external_ai=False,
        allow_external_ai=True,
        candidate_ctx=cand_ctx,
        category="technical",
        turn_index=1,
        db_path=db_path,
        transport=httpx.MockTransport(_capture_gemini),
    )
    assert q_privacy_ai.used_ai is True
    assert "PostgreSQL" not in captured_payloads[0]

    q_ai = generate_mock_interview_question(
        settings=settings_live,
        consent_external_ai=True,
        candidate_ctx=cand_ctx,
        category="technical",
        turn_index=1,
        db_path=db_path,
        transport=httpx.MockTransport(_ok_gemini),
    )
    assert q_ai.used_ai is True
    assert "SQL injection" in q_ai.question_text

    ev_ai = evaluate_interview_answer(
        settings=settings_live,
        consent_external_ai=True,
        role_title="Python Backend Developer",
        experience_level="Internship",
        category="technical",
        question_text=q_ai.question_text,
        answer_text=(
            "We always use parameterized SQL queries to block injection attacks and load related "
            "records via joins in PostgreSQL rather than loops, and test endpoints with pytest."
        ),
        expected_concepts=q_ai.expected_concepts,
        db_path=db_path,
        transport=httpx.MockTransport(_ok_gemini),
    )
    assert ev_ai.evaluation_source == "gemini"
    assert ev_ai.score == 84.0
    assert ev_ai.technical_accuracy == 86.0
    assert "pool timeouts" in ev_ai.missing_points[0]

    # 3. Gemini 503 failure -> graceful local rubric fallback & short answer stays low
    def _fail_503(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": {"message": "high demand"}})

    ev_empty = evaluate_interview_answer(
        settings=settings_live,
        consent_external_ai=True,
        role_title="Python Backend Developer",
        experience_level="Internship",
        category="technical",
        question_text=q_ai.question_text,
        answer_text="idk",
        expected_concepts=q_ai.expected_concepts,
        db_path=db_path,
        transport=httpx.MockTransport(_fail_503),
    )
    assert ev_empty.evaluation_source == "local_rubric"
    assert ev_empty.score <= 20.0

    ev_solid_local = evaluate_interview_answer(
        settings=settings_live,
        consent_external_ai=True,
        role_title="Python Backend Developer",
        experience_level="Internship",
        category="technical",
        question_text=q_ai.question_text,
        answer_text=(
            "Because concatenating raw input risks SQL injection, I use parameterized queries, "
            "verify query plans with indexes, eager load to avoid N+1 latency, and write pytest."
        ),
        expected_concepts=q_ai.expected_concepts,
        db_path=db_path,
        transport=httpx.MockTransport(_fail_503),
    )
    assert ev_solid_local.evaluation_source == "local_rubric"
    assert ev_solid_local.score > ev_empty.score + 35.0


def test_coding_sandbox_sql_security_and_honest_unavailable(tmp_path: Path) -> None:
    """SQL executes safely read-only; Python/Java never exec locally when sandbox unset."""
    settings_no_sb = load_settings(project_root=tmp_path, environ={})
    sql_prob = get_coding_problem("sql-city-openings")
    assert sql_prob is not None

    # Correct SQL solution passes both run & submit
    rep_ok = evaluate_coding_submission(
        settings=settings_no_sb,
        problem=sql_prob,
        submitted_code=sql_prob.starter_code,
        action_type="submit",
    )
    assert rep_ok.execution_status == "passed"
    assert rep_ok.passed_tests == 2
    assert rep_ok.total_tests == 2

    # Destructive SQL statement rejected by readonly authorizer / multi-statement guard
    rep_drop = evaluate_coding_submission(
        settings=settings_no_sb,
        problem=sql_prob,
        submitted_code="DROP TABLE internships;",
        action_type="run",
    )
    assert rep_drop.execution_status == "error"
    assert rep_drop.passed_tests == 0

    # Python without sandbox returns unavailable (NEVER fakes passed=True or executes locally)
    py_prob = get_coding_problem("py-unique-skills-norm")
    assert py_prob is not None
    rep_py = evaluate_coding_submission(
        settings=settings_no_sb,
        problem=py_prob,
        submitted_code="def normalize_skills(skills):\n    return []\n",
        action_type="submit",
    )
    assert rep_py.execution_status == "unavailable"
    assert rep_py.syntax_valid is True
    assert rep_py.passed_tests == 0

    # Broken Python syntax caught safely by AST parser
    rep_py_err = evaluate_coding_submission(
        settings=settings_no_sb,
        problem=py_prob,
        submitted_code="def broken(:",
        action_type="run",
    )
    assert rep_py_err.execution_status == "error"
    assert rep_py_err.syntax_valid is False

    # Configured remote sandbox mock returns genuine pass result
    settings_with_sb = load_settings(
        project_root=tmp_path,
        environ={"CODE_SANDBOX_URL": "https://sandbox.example.invalid/execute"},
    )

    def _mock_sandbox(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "run": {
                    "code": 0,
                    "stdout": "__CL_OUT__tc1__\"['python', 'sql', 'fastapi']\"\n",
                    "stderr": "",
                }
            },
        )

    rep_remote = evaluate_coding_submission(
        settings=settings_with_sb,
        problem=py_prob,
        submitted_code=py_prob.starter_code,
        action_type="run",
        transport=httpx.MockTransport(_mock_sandbox),
    )
    assert rep_remote.execution_status == "passed"
    assert rep_remote.passed_tests == 1

    # Judge0 endpoint protocol parses compile/runtime/stdout markers cleanly
    settings_judge0 = load_settings(
        project_root=tmp_path,
        environ={"CODE_SANDBOX_URL": "https://ce.judge0.com/submissions"},
    )

    def _mock_judge0(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": {"id": 3, "description": "Accepted"},
                "stdout": "__CL_OUT__tc1__true\n",
                "stderr": None,
                "compile_output": None,
            },
        )

    java_prob = get_coding_problem("java-valid-anagram")
    assert java_prob is not None
    rep_j0 = evaluate_coding_submission(
        settings=settings_judge0,
        problem=java_prob,
        submitted_code=java_prob.starter_code,
        action_type="run",
        transport=httpx.MockTransport(_mock_judge0),
    )
    assert rep_j0.execution_status == "passed"
    assert rep_j0.passed_tests == 1

    # Verify all 4 coding tracks & 3 difficulties are present
    for lang in ("python", "java", "sql", "dsa"):
        for diff in ("easy", "medium", "hard"):
            assert len(list_coding_problems(language=lang, difficulty=diff)) >= 1


def test_interview_db_isolation_categories_and_performance_report(tmp_path: Path) -> None:
    """Verify 6 categories, IDOR isolation, and authentic DB-computed performance reports."""
    db_path, u1, u2 = _seed_interview_env(tmp_path)

    # All 6 categories generated with explicit unofficial company disclaimer
    pack = generate_interview_prep_pack(
        role_title="Python Backend Developer",
        matched_skills=["Python", "SQL"],
        missing_skills=["Docker"],
        experience_level="Student",
        projects=["CareerLens API Tracker"],
    )
    cats_present = {q.question_type for q in pack}
    assert cats_present == {slug for slug, _ in INTERVIEW_CATEGORIES}
    company_items = [q for q in pack if q.question_type == "company"]
    assert company_items and "Unofficial" in company_items[0].source_label

    sess = create_interview_session(
        db_path,
        actor=u1,
        target_user_id=u1.id,
        occupation_id=None,
        role_title="Python Backend Developer",
        experience_level="Student",
        category="behavioral",
        question_limit_seconds=120,
        total_questions=3,
    )
    sid = int(sess["id"])

    # IDOR checks block u2 from reading/updating/recording on u1's session
    with pytest.raises(AuthorizationError):
        get_interview_session(db_path, actor=u2, session_id=sid)
    with pytest.raises(AuthorizationError):
        update_interview_session_state(db_path, actor=u2, session_id=sid, status="paused")
    with pytest.raises(AuthorizationError):
        compute_interview_performance_summary(db_path, actor=u2, target_user_id=u1.id)

    record_interview_turn(
        db_path,
        actor=u1,
        session_id=sid,
        turn_index=1,
        category="behavioral",
        focus_topic="Ownership",
        difficulty="medium",
        question_text="Tell me about a time you resolved a difficult bug.",
        answer_text=(
            "In Situation X we hit timeout errors; I profiled queries and added a proper index."
        ),
        input_mode="voice",
        time_spent_seconds=75,
        timed_out=False,
        score=82.0,
        technical_accuracy=80.0,
        relevance_score=85.0,
        clarity_score=82.0,
        strengths=["Used STAR clarity"],
        missing_points=["Include exact latency improvement metric"],
        suggested_answer="State latency before/after fix.",
        improvement_tips=["Quantify results"],
        evaluation_source="local_rubric",
    )
    turns = list_interview_turns(db_path, actor=u1, session_id=sid)
    rep = build_session_final_report(session=sess, turns=turns)
    assert rep["overall_score"] == 82.0
    update_interview_session_state(
        db_path,
        actor=u1,
        session_id=sid,
        status="ended",
        elapsed_seconds=75,
        final_report=rep,
    )

    # Second session genuinely completes all 1/1 questions -> counts toward completed_sessions
    sess_full = create_interview_session(
        db_path,
        actor=u1,
        target_user_id=u1.id,
        occupation_id=None,
        role_title="Python Backend Developer",
        experience_level="Student",
        category="technical",
        question_limit_seconds=120,
        total_questions=1,
    )
    sid_full = int(sess_full["id"])
    record_interview_turn(
        db_path,
        actor=u1,
        session_id=sid_full,
        turn_index=1,
        category="technical",
        focus_topic="Python",
        difficulty="medium",
        question_text="Explain list vs tuple tradeoffs.",
        answer_text=(
            "Lists are mutable whereas tuples are immutable and hashable when elements are."
        ),
        input_mode="text",
        time_spent_seconds=45,
        timed_out=False,
        score=88.0,
        technical_accuracy=90.0,
        relevance_score=86.0,
        clarity_score=88.0,
        strengths=["Accurate immutability explanation"],
        missing_points=[],
        suggested_answer="Compare mutability and memory overhead.",
        improvement_tips=[],
        evaluation_source="local_rubric",
    )
    update_interview_session_state(
        db_path,
        actor=u1,
        session_id=sid_full,
        status="completed",
        elapsed_seconds=45,
        final_report=build_session_final_report(
            session=sess_full,
            turns=list_interview_turns(db_path, actor=u1, session_id=sid_full),
        ),
    )

    log_interview_practice(
        db_path,
        actor=u1,
        target_user_id=u1.id,
        occupation_id=None,
        role_title="Python Backend Developer",
        question_type="company",
        question_text="Curated scale scenario",
        confidence_rating=4,
    )
    log_coding_submission(
        db_path,
        actor=u1,
        target_user_id=u1.id,
        problem_id="sql-city-openings",
        language="sql",
        difficulty="easy",
        title="Active Paid Internships in Bengaluru",
        action_type="submit",
        submitted_code="SELECT company, stipend_inr FROM internships;",
        execution_status="passed",
        passed_tests=2,
        total_tests=2,
    )

    perf_u1 = compute_interview_performance_summary(db_path, actor=u1, target_user_id=u1.id)
    assert perf_u1["total_sessions"] == 2
    assert perf_u1["completed_sessions"] == 1
    assert perf_u1["ended_early_sessions"] == 1
    assert perf_u1["total_mock_answers"] == 2
    assert perf_u1["total_bank_practiced"] == 1
    assert perf_u1["total_questions_practiced"] == 3
    assert perf_u1["avg_mock_score"] == 85.0
    assert perf_u1["avg_confidence"] == 4.0
    assert perf_u1["coding_passed"] == 1
    assert [s["session_number"] for s in perf_u1["recent_sessions"]] == [2, 1]
    assert len(list_coding_submissions(db_path, actor=u1, target_user_id=u1.id)) == 1

    # User 2 remains clean with zero leaked stats from u1
    perf_u2 = compute_interview_performance_summary(db_path, actor=u2, target_user_id=u2.id)
    assert perf_u2["completed_sessions"] == 0
    assert perf_u2["total_questions_practiced"] == 0


def test_upgraded_interview_view_apptest_workflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise Mock Interview, Answer Submit, SQL Coding Practice, Bank & Report via AppTest."""
    db_path, u1, _ = _seed_interview_env(tmp_path)
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    monkeypatch.setattr(
        "careerlens.config.AppSettings.has_code_sandbox", property(lambda _s: False)
    )
    monkeypatch.setattr(
        "careerlens.config.AppSettings.has_gemini_credentials", property(lambda _s: False)
    )

    view_path = PROJECT_ROOT / "views" / "interview_view.py"
    at = AppTest.from_file(str(view_path), default_timeout=20)
    at.session_state["careerlens_user_id"] = u1.id
    at.run()
    assert not at.exception

    # 1. Start a mock interview
    next(b for b in at.button if b.label == "Start Mock Interview").click().run()
    assert not at.exception
    assert any("Question 1 of" in m.value for m in at.markdown)

    # 2. Submit a real answer in the mock text_area
    ans_ta = next(t for t in at.text_area if "cl_mock_ans_" in str(t.key or ""))
    ans_ta.set_value(
        "I validate API payloads with Pydantic, use parameterized SQL queries in PostgreSQL, "
        "and write pytest integration tests for edge cases like empty inputs."
    )
    next(b for b in at.button if b.label == "Submit Answer & Evaluate").click().run()
    assert not at.exception
    assert any("AI Answer Evaluation" in m.value for m in at.markdown)

    # 3. End session & view final report
    next(b for b in at.button if b.label == "End & View Report").click().run()
    assert not at.exception
    assert any("Final Mock Interview Report" in m.value for m in at.markdown)

    # 4. Question bank "Mark Practiced" works cleanly (switch lazy tab first)
    at.session_state["cl_interview_active_tab"] = "Question Bank (6 Categories)"
    at.run()
    assert not at.exception
    next(b for b in at.button if b.label == "Mark Practiced").click().run()
    assert not at.exception
    assert any("Logged practice progress" in s.value for s in at.success)

    # 5. Coding practice default Python returns honest unavailable state without crash
    at.session_state["cl_interview_active_tab"] = "Coding Practice"
    at.run()
    assert not at.exception
    next(b for b in at.button if b.label == "Run Code").click().run()
    assert not at.exception
    assert any("sandbox service is not configured" in w.value.lower() for w in at.warning)
