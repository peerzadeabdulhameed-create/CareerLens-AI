"""Unit & integration tests for AI Career Coach Visual Intelligence & strict safety."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import (
    append_ai_coach_message,
    list_ai_coach_messages,
    list_learning_roadmap_items,
    save_learning_roadmap_items,
    save_readiness_snapshot,
    update_ai_coach_message_visual_payload,
    update_roadmap_item_progress,
    upsert_user_career_profile,
)
from careerlens.db.schema import init_database
from careerlens.nlp.ai_coach import stream_coach_reply
from careerlens.nlp.coach_visuals import (
    ChecklistItemSpec,
    ChecklistSpec,
    DiagramEdgeSpec,
    DiagramNodeSpec,
    DiagramSpec,
    ErAttributeSpec,
    ErEntitySpec,
    ErRelationSpec,
    RoadmapPhaseSpec,
    RoadmapVisualSpec,
    build_diagram_mermaid_export,
    build_diagram_svg,
    build_roadmap_overview_svg,
    plan_coach_response_intent,
    roadmap_to_db_items,
    svg_to_data_uri,
    validate_and_coerce_visual_payload,
)
from careerlens.providers.base import JobSearchQuery, NormalizedVacancy, ProviderSearchResponse
from careerlens.providers.manager import JobSearchManager
from careerlens.security.auth import AuthorizationError, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_response_intent_planner_selects_expected_visual_formats() -> None:
    """Planner chooses appropriate visuals only when warranted and avoids over-forcing."""
    assert plan_coach_response_intent("Create a 90-day backend developer roadmap.").preferred_format == "roadmap"
    assert plan_coach_response_intent("Explain how REST APIs work using a diagram.").preferred_format == "sequence"
    assert plan_coach_response_intent("Compare Python and Java for backend development.").preferred_format == "comparison_table"
    assert plan_coach_response_intent("Create a full stack developer learning timeline.").preferred_format == "timeline"
    assert plan_coach_response_intent("Explain microservices architecture visually.").preferred_format == "architecture"
    assert plan_coach_response_intent("Analyze my existing career skill gaps.").preferred_format == "skill_gap_chart"
    assert plan_coach_response_intent("Create a machine learning roadmap.").preferred_format == "roadmap"
    assert plan_coach_response_intent("Explain database relationships using an ER diagram.").preferred_format == "er_diagram"
    assert plan_coach_response_intent("Create a cybersecurity interview checklist.").preferred_format == "checklist"
    assert plan_coach_response_intent("Explain Git and GitHub using a flowchart.").preferred_format == "flowchart"
    assert plan_coach_response_intent("Find suitable internships in Bengaluru.").preferred_format == "job_cards"

    casual = plan_coach_response_intent("Hello! Thank you for the guidance.")
    assert casual.preferred_format == "none"
    assert casual.should_request_visual is False


def test_malformed_diagrams_and_script_injection_are_rejected_safely() -> None:
    """Invalid diagram references, broken JSON, and XSS/JS injections never pass through."""
    plan = plan_coach_response_intent("Explain Git and GitHub using a flowchart.")

    # 1. Malformed JSON string must not leak raw JSON
    bad_json = validate_and_coerce_visual_payload("{not: valid json <script>alert(1)</script>", plan=plan)
    assert bad_json.visualization_type == "none"
    assert bad_json.validation_fallback_reason == "structured_parse_failed"
    assert "<script" not in bad_json.explanation_markdown.lower()

    # 2. Broken diagram edge referencing non-existent node -> rejected safely
    dangling_edge = validate_and_coerce_visual_payload(
        {
            "title": "Broken Flow",
            "explanation_markdown": "Git tracks versions safely.",
            "visualization_type": "flowchart",
            "diagram": {
                "diagram_kind": "flowchart",
                "title": "Broken",
                "nodes": [
                    {"id": "a", "label": "Start"},
                    {"id": "b", "label": "Commit"},
                ],
                "edges": [{"source": "a", "target": "non_existent_node", "label": "next"}],
            },
        },
        plan=plan,
    )
    assert dangling_edge.visualization_type == "none"
    assert dangling_edge.diagram is None
    assert "Git tracks versions" in dangling_edge.explanation_markdown
    assert dangling_edge.validation_fallback_reason is not None

    # 3. XSS/Script injection attempt in node label -> rejected cleanly
    xss_attempt = validate_and_coerce_visual_payload(
        {
            "title": "Attack",
            "explanation_markdown": "Safe summary text <script>alert(99)</script> stays clean.",
            "visualization_type": "flowchart",
            "diagram": {
                "diagram_kind": "flowchart",
                "title": "XSS",
                "nodes": [
                    {"id": "n1", "label": "<script>alert(1)</script>Working Tree"},
                    {"id": "n2", "label": "Staging Area"},
                ],
                "edges": [{"source": "n1", "target": "n2", "label": "git add"}],
            },
        },
        plan=plan,
    )
    assert xss_attempt.visualization_type == "none"
    assert "<script" not in xss_attempt.explanation_markdown.lower()

    # 4. Checklist never starts pre-checked even if model returned checked=True
    ck = ChecklistSpec(
        category="Cybersecurity Interview Prep",
        items=[
            ChecklistItemSpec(id="i1", label="Review OWASP Top 10", priority="High", checked=True),
            ChecklistItemSpec(id="i2", label="Practice TLS handshake", priority="Core", checked=True),
        ],
    )
    assert all(item.checked is False for item in ck.items)


def test_svg_renderers_produce_clean_valid_vector_markup() -> None:
    """Flowchart, architecture, decision tree, sequence, ER, and roadmap SVGs render cleanly."""
    flow = DiagramSpec(
        diagram_kind="flowchart",
        title="Git & GitHub Flow",
        nodes=[
            DiagramNodeSpec(id="wt", label="Working Tree", tone="primary"),
            DiagramNodeSpec(id="st", label="Staging Area", tone="lavender"),
            DiagramNodeSpec(id="pr", label="PR Review?", shape="decision", tone="amber"),
            DiagramNodeSpec(id="mg", label="Merged Main", tone="emerald"),
        ],
        edges=[
            DiagramEdgeSpec(source="wt", target="st", label="git add"),
            DiagramEdgeSpec(source="st", target="pr", label="git push"),
            DiagramEdgeSpec(source="pr", target="mg", label="Approved"),
        ],
    )
    flow_svg = build_diagram_svg(flow)
    assert flow_svg.startswith("<svg") and "<script" not in flow_svg.lower()
    assert "Working Tree" in flow_svg and svg_to_data_uri(flow_svg).startswith("data:image/svg+xml;base64,")
    assert "flowchart" in build_diagram_mermaid_export(flow)

    arch = DiagramSpec(
        diagram_kind="architecture",
        title="Microservices Topology",
        nodes=[
            DiagramNodeSpec(id="web", label="Web Client", group="Edge", tone="slate"),
            DiagramNodeSpec(id="gw", label="API Gateway", group="Gateway", tone="primary"),
            DiagramNodeSpec(id="auth", label="Auth Service", group="Services", tone="lavender"),
            DiagramNodeSpec(id="pg", label="Orders DB", group="Data", shape="database", tone="emerald"),
        ],
        edges=[
            DiagramEdgeSpec(source="web", target="gw", label="HTTPS"),
            DiagramEdgeSpec(source="gw", target="auth", label="JWT"),
            DiagramEdgeSpec(source="auth", target="pg", label="SQL"),
        ],
    )
    arch_svg = build_diagram_svg(arch)
    assert "EDGE" in arch_svg and "SERVICES" in arch_svg

    seq = DiagramSpec(
        diagram_kind="sequence",
        title="REST API Request Flow",
        nodes=[
            DiagramNodeSpec(id="cli", label="Client App", tone="primary"),
            DiagramNodeSpec(id="api", label="FastAPI Server", tone="lavender"),
            DiagramNodeSpec(id="db", label="PostgreSQL", tone="emerald"),
        ],
        edges=[
            DiagramEdgeSpec(source="cli", target="api", label="GET /jobs JSON"),
            DiagramEdgeSpec(source="api", target="db", label="SELECT vacancies"),
            DiagramEdgeSpec(source="db", target="api", label="Rows", style="dashed"),
            DiagramEdgeSpec(source="api", target="cli", label="200 OK JSON", style="dashed"),
        ],
    )
    seq_svg = build_diagram_svg(seq)
    assert "200 OK JSON" in seq_svg

    er = DiagramSpec(
        diagram_kind="er_diagram",
        title="Users & Orders ER Diagram",
        entities=[
            ErEntitySpec(
                id="users",
                name="users",
                attributes=[
                    ErAttributeSpec(name="id", type_label="INT", key="PK"),
                    ErAttributeSpec(name="email", type_label="TEXT", key="UK"),
                ],
            ),
            ErEntitySpec(
                id="orders",
                name="orders",
                attributes=[
                    ErAttributeSpec(name="id", type_label="INT", key="PK"),
                    ErAttributeSpec(name="user_id", type_label="INT", key="FK"),
                ],
            ),
        ],
        relations=[ErRelationSpec(source="users", target="orders", cardinality="1:N", label="places")],
    )
    er_svg = build_diagram_svg(er)
    assert "1:N places" in er_svg and "erDiagram" in build_diagram_mermaid_export(er)

    rm = RoadmapVisualSpec(
        career_objective="Backend Developer Roadmap",
        current_level="Beginner",
        suggested_duration="90 Days (Suggested)",
        phases=[
            RoadmapPhaseSpec(
                phase_number=1,
                title="Python & SQL Core",
                duration_label="Days 1-30 (Suggested)",
                skills=["Python", "SQL"],
                technologies=["PostgreSQL"],
                exercises=["Write 15 SQL joins"],
                projects=["CLI Expense Tracker"],
                milestones=["Build REST CRUD API"],
            ),
            RoadmapPhaseSpec(
                phase_number=2,
                title="FastAPI & Deployment",
                duration_label="Days 31-90 (Suggested)",
                skills=["REST API", "Docker"],
                technologies=["FastAPI", "Pytest"],
                projects=["Job Board API"],
            ),
        ],
    )
    rm_svg = build_roadmap_overview_svg(rm)
    assert "Phase 1: Python" in rm_svg
    db_items = roadmap_to_db_items(rm, vocab_skills=["Python", "SQL", "Docker"])
    assert len(db_items) >= 3
    assert all(item["status"] == "not_started" for item in db_items)


def test_visual_payload_db_migration_persistence_and_coach_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify additive SQLite migration, structured streaming, checklist sync, and roadmap save."""
    db_path = tmp_path / "visual_coach.db"
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("CAREERLENS_BACKUPS_DIR", str(tmp_path / "backups"))
    init_database(db_path)

    # Confirm non-destructive additive migration works when visual_payload_json is absent
    raw_conn = sqlite3.connect(db_path)
    try:
        raw_conn.execute("ALTER TABLE ai_coach_messages DROP COLUMN visual_payload_json;")
        raw_conn.commit()
    finally:
        raw_conn.close()
    init_database(db_path)

    bundle = validate_and_deduplicate_bundle(
        dataset_name="Visual Coach Bundle",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-vis",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-be",
                "isco_group": "2512",
                "nco_2015_code": "2512.0101",
                "title": "Backend Developer",
                "alt_labels": ["Python Backend Engineer"],
                "description": "Python, SQL, REST APIs, FastAPI, Docker.",
                "category_name": "Backend Development",
                "source_attribution": "ESCO",
            }
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "alt_labels": ["Python 3"],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python programming",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-sql",
                "preferred_label": "SQL",
                "alt_labels": ["PostgreSQL"],
                "skill_type": "knowledge",
                "reuse_level": "sector-specific",
                "description": "Relational querying",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-be", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-be", "skill_code": "sk-sql", "relation_type": "essential"},
        ],
        strict_mode=True,
    )
    staged = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, staged.dataset_version_id)

    user = register_user(
        db_path,
        username="rohan.vis",
        email="rohan@example.in",
        full_name="Rohan Verma",
        password="VisualPass2026",
    )
    other = register_user(
        db_path,
        username="other.vis",
        email="other@example.in",
        full_name="Other User",
        password="OtherPass2026",
    )
    upsert_user_career_profile(
        db_path,
        actor=user,
        target_user_id=user.id,
        target_category_name="Backend Development",
        preferred_city="Bengaluru",
        remote_preference="hybrid",
        experience_level="fresher",
        weekly_study_hours=12,
        self_assessed_skills=["Python"],
    )
    save_readiness_snapshot(
        db_path,
        actor=user,
        target_user_id=user.id,
        resume_id=None,
        occupation_id=1,
        readiness_score=72.0,
        required_cov=0.5,
        optional_cov=0.5,
        project_score=0.8,
        experience_score=0.7,
        completeness_score=0.85,
        explanation={"note": "visual test"},
    )
    JobSearchManager(
        load_settings(project_root=PROJECT_ROOT, environ={})
    )._store_provider_response(
        db_path,
        "jobsforce",
        JobSearchQuery(keywords="Backend Python", location="Bengaluru"),
        ProviderSearchResponse(
            provider_name="jobsforce",
            total_available=1,
            page=1,
            vacancies=(
                NormalizedVacancy(
                    provider_name="jobsforce",
                    external_job_id="vis-job-1",
                    dedup_hash="vis-dedup-1",
                    title="Backend Intern (Python)",
                    company_name="FinStack Bengaluru",
                    location_raw="Bengaluru, Karnataka",
                    city="Bengaluru",
                    category_tag="Backend Development",
                    employment_type="internship",
                    work_mode="hybrid",
                    required_skills=("Python", "SQL"),
                    description_snippet="Build FastAPI backend APIs.",
                    redirect_url="https://example.in/jobs/vis-1",
                    raw_payload_hash="vis-raw-1",
                    apply_url="https://example.in/jobs/vis-1",
                ),
            ),
            attribution_text="JobsForce India",
            attribution_url="https://jobsforceindia.com/",
            http_status=200,
            latency_ms=42,
        ),
    )

    # Structured Gemini mocked response returns comparison table cleanly
    cfg = load_settings(
        project_root=PROJECT_ROOT,
        environ={"GEMINI_API_KEY": "mock-key-visual-123", "GEMINI_MODEL": "gemini-3.5-flash-lite"},
    )
    table_json = json.dumps(
        {
            "title": "Python vs Java Backend Comparison",
            "explanation_markdown": "Both Python and Java excel in India backend roles.",
            "visualization_type": "comparison_table",
            "table": {
                "columns": ["Dimension", "Python (FastAPI)", "Java (Spring Boot)"],
                "rows": [
                    ["Learning Curve", "Fast onboarding", "Steeper OOP + Maven/Gradle"],
                    ["Enterprise Adoption", "Startups & AI APIs", "Large FinTech & MNC systems"],
                ],
                "footnote": "Choice depends on target company tier.",
            },
            "follow_up_questions": ["Create a 90-day backend developer roadmap"],
            "related_actions": ["roadmap"],
        }
    )

    def _table_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": table_json}]}}]},
        )

    chunks, outcome = stream_coach_reply(
        settings=cfg,
        question="Compare Python and Java for backend development.",
        consent_external_ai=False,
        workspace_context={"top_role": "Backend Developer"},
        transport=httpx.MockTransport(_table_handler),
        db_path=db_path,
    )
    assert "Both Python and Java" in "".join(chunks)
    assert outcome["visual_payload"]["visualization_type"] == "comparison_table"

    saved_msg = append_ai_coach_message(
        db_path,
        actor=user,
        target_user_id=user.id,
        role="assistant",
        provider_name="Gemini",
        message_text=outcome["full_text"],
        visual_payload=outcome["visual_payload"],
        conversation_id="conv-vis",
    )
    reloaded = list_ai_coach_messages(
        db_path, actor=user, target_user_id=user.id, conversation_id="conv-vis"
    )
    assert reloaded[0]["visual_payload"]["table"]["columns"][0] == "Dimension"

    # IDOR guard on visual payload update
    with pytest.raises(AuthorizationError):
        update_ai_coach_message_visual_payload(
            db_path,
            actor=other,
            message_id=int(saved_msg["id"]),
            visual_payload={"checklist_checked_ids": ["x"]},
        )

    # Checklist persistence + Roadmap save flow stay unchecked until user action
    rm = RoadmapVisualSpec(
        career_objective="Backend Developer Roadmap",
        current_level="Fresher",
        suggested_duration="90 Days (Suggested)",
        phases=[
            RoadmapPhaseSpec(phase_number=1, title="Core Python", skills=["Python", "SQL"]),
            RoadmapPhaseSpec(phase_number=2, title="REST APIs", skills=["FastAPI"]),
        ],
    )
    items = save_learning_roadmap_items(
        db_path,
        actor=user,
        target_user_id=user.id,
        occupation_id=1,
        resume_id=None,
        items=roadmap_to_db_items(rm, vocab_skills=["Python", "SQL"]),
    )
    assert all(it["status"] == "not_started" for it in items)
    updated_item = update_roadmap_item_progress(
        db_path, actor=user, item_id=int(items[0]["id"]), status="completed"
    )
    assert updated_item["status"] == "completed"
    persisted_rm = list_learning_roadmap_items(db_path, actor=user, target_user_id=user.id)
    assert sum(1 for r in persisted_rm if r["status"] == "completed") == 1

    # Render inside Streamlit AppTest with persisted checklist + roadmap + diagram + job cards cleanly
    ck_msg = append_ai_coach_message(
        db_path,
        actor=user,
        target_user_id=user.id,
        role="assistant",
        provider_name="Gemini",
        message_text="Here is your cybersecurity interview prep checklist.",
        visual_payload={
            "title": "Cybersecurity Interview Checklist",
            "explanation_markdown": "Here is your cybersecurity interview prep checklist.",
            "visualization_type": "checklist",
            "checklist": {
                "category": "AppSec & Network Essentials",
                "items": [
                    {"id": "c1", "label": "Explain OWASP Top 10", "priority": "High"},
                    {"id": "c2", "label": "Explain TLS 1.3 handshake", "priority": "Core"},
                ],
            },
        },
        conversation_id="conv-ui",
    )
    assert ck_msg["visual_payload"]["visualization_type"] == "checklist"

    append_ai_coach_message(
        db_path,
        actor=user,
        target_user_id=user.id,
        role="assistant",
        provider_name="Gemini",
        message_text="Here are matching Bengaluru backend internships.",
        visual_payload={
            "title": "Bengaluru Internships",
            "explanation_markdown": "Here are matching Bengaluru backend internships.",
            "visualization_type": "job_cards",
            "job_filter": {"city_filter": "Bengaluru", "internship_only": True},
        },
        conversation_id="conv-ui",
    )

    at = AppTest.from_file(str(PROJECT_ROOT / "views" / "coach_view.py"), default_timeout=25.0)
    at.session_state["careerlens_user_id"] = user.id
    at.session_state["cl_coach_conv_id"] = "conv-ui"
    at.run()
    assert not at.exception
    assert any("Explain OWASP Top 10" in cb.label for cb in at.checkbox)
    assert any("Backend Intern (Python)" in md.value for md in at.markdown)
    # Ticking checklist item persists in SQLite across reruns
    owasp_cb = next(cb for cb in at.checkbox if "Explain OWASP Top 10" in cb.label)
    owasp_cb.check().run()
    assert not at.exception
    after_msgs = list_ai_coach_messages(
        db_path, actor=user, target_user_id=user.id, conversation_id="conv-ui"
    )
    assert after_msgs[0]["visual_payload"]["checklist_checked_ids"] == ["c1"]
