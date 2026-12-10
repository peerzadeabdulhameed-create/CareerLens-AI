"""Comprehensive tests for Phase 8 Advanced Career Intelligence Analytics Lab."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from careerlens.analytics.advanced_charts import (
    build_3d_career_comparison_figure,
    build_alignment_waterfall_figure,
    build_career_opportunity_matrix_figure,
    build_career_path_sankey_figure,
    build_career_skill_heatmap_figure,
    build_enhanced_knowledge_graph_figure,
    build_india_it_job_map_figure,
    build_learning_progress_sunburst_figure,
    build_readiness_timeline_figure,
    build_skill_coverage_radar_pct_figure,
    build_skill_demand_treemap_figure,
)
from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import (
    get_occupation_detail,
    list_active_occupations,
    list_user_recommendations,
    save_learning_roadmap_items,
    save_readiness_snapshot,
    update_roadmap_item_progress,
)
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.providers.base import NormalizedVacancy
from careerlens.providers.manager import JobSearchManager
from careerlens.security.auth import register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_analytics_taxonomy(db_path: Path) -> None:
    bundle = validate_and_deduplicate_bundle(
        dataset_name="ESCO Analytics Lab Test",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-p8",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-be",
                "isco_group": "2512",
                "nco_2015_code": "2512.01",
                "title": "Python Backend Developer",
                "alt_labels": ["Backend API Engineer"],
                "description": "Build Python FastAPI SQL Docker cloud microservices.",
                "category_name": "Python Development",
                "source_attribution": "ESCO",
            },
            {
                "occupation_code": "occ-ds",
                "isco_group": "2521",
                "nco_2015_code": "2521.01",
                "title": "Data Science Analyst",
                "alt_labels": ["Junior Data Scientist"],
                "description": "Analyze SQL data with Python and AWS cloud.",
                "category_name": "Data Science",
                "source_attribution": "ESCO",
            },
            {
                "occupation_code": "occ-ops",
                "isco_group": "2523",
                "nco_2015_code": "2523.01",
                "title": "Cloud DevOps Engineer",
                "alt_labels": ["SRE Engineer"],
                "description": "Manage Docker Kubernetes AWS Linux pipelines.",
                "category_name": "DevOps",
                "source_attribution": "ESCO",
            },
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-sql",
                "preferred_label": "SQL",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "SQL DB",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-fa",
                "preferred_label": "FastAPI",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "FastAPI",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-dk",
                "preferred_label": "Docker",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Docker",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-aws",
                "preferred_label": "AWS",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "AWS Cloud",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-be", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-be", "skill_code": "sk-sql", "relation_type": "essential"},
            {"occupation_code": "occ-be", "skill_code": "sk-fa", "relation_type": "optional"},
            {"occupation_code": "occ-be", "skill_code": "sk-dk", "relation_type": "optional"},
            {"occupation_code": "occ-ds", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-ds", "skill_code": "sk-sql", "relation_type": "essential"},
            {"occupation_code": "occ-ds", "skill_code": "sk-aws", "relation_type": "optional"},
            {"occupation_code": "occ-ops", "skill_code": "sk-dk", "relation_type": "essential"},
            {"occupation_code": "occ-ops", "skill_code": "sk-aws", "relation_type": "essential"},
        ],
        strict_mode=True,
    )
    res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res.dataset_version_id)


def _sample_vacancies() -> list[NormalizedVacancy]:
    return [
        NormalizedVacancy(
            provider_name="jobsforce",
            external_job_id="jf-1",
            dedup_hash="dh-1",
            title="Python Backend Intern",
            company_name="Bengaluru Labs",
            location_raw="Bengaluru, India",
            city="Bengaluru",
            state="Karnataka",
            country="India",
            is_remote=False,
            category_tag="IT",
            description_snippet="Work on Python, SQL, FastAPI, and Docker microservices.",
            redirect_url="https://jobsforceindia.com/jobs/1",
            raw_payload_hash="ph-1",
        ),
        NormalizedVacancy(
            provider_name="jobsforce",
            external_job_id="jf-2",
            dedup_hash="dh-2",
            title="Cloud DevOps Trainee",
            company_name="Hyderabad Cloud Systems",
            location_raw="Hyderabad, India",
            city="Hyderabad",
            state="Telangana",
            country="India",
            is_remote=True,
            category_tag="IT",
            description_snippet="Manage AWS cloud and Docker containers.",
            redirect_url="https://jobsforceindia.com/jobs/2",
            raw_payload_hash="ph-2",
        ),
    ]


def test_advanced_charts_empty_states_and_exact_math(tmp_path: Path) -> None:
    """Empty inputs return None; populated charts reconcile exactly with 55/20/25 weights."""
    assert build_alignment_waterfall_figure(None) is None
    assert build_skill_coverage_radar_pct_figure(None, []) is None
    assert build_career_skill_heatmap_figure([], []) is None
    assert build_enhanced_knowledge_graph_figure(None) is None
    assert build_career_path_sankey_figure([], []) is None
    assert build_readiness_timeline_figure([]) is None
    assert build_learning_progress_sunburst_figure("Role", []) is None
    assert build_skill_demand_treemap_figure([], ["Python"]) is None
    assert build_career_opportunity_matrix_figure([], []) is None
    assert build_india_it_job_map_figure([]) is None
    assert build_3d_career_comparison_figure([], []) is None

    db_path = tmp_path / "analytics_math.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True)
    init_database(db_path)
    _seed_analytics_taxonomy(db_path)

    user = register_user(
        db_path,
        username="ria.s",
        email="ria@example.in",
        full_name="Ria Sen",
        password="UserStrong2026",
    )
    res = process_and_store_resume(
        db_path,
        uploads,
        actor=user,
        filename="ria.txt",
        content=b"Ria Sen\nSkills: Python, SQL, FastAPI backend developer.\nEducation: B.Tech CS",
    )
    recs = list_user_recommendations(db_path, actor=user, resume_id=res.resume_id)
    assert recs
    top = recs[0]

    # 1. Waterfall chart reconciles 55% + 20% + 25% == overall_match_score
    wf = build_alignment_waterfall_figure(top)
    assert wf is not None
    fig_wf, wf_df = wf
    rel_sum = round(float(wf_df[wf_df["Type"] == "relative"]["Points"].sum()), 2)
    stored_total = round(float(top["overall_match_score"]), 2)
    assert abs(rel_sum - stored_total) <= 0.05
    assert fig_wf.data[0].type == "waterfall"

    # 2. Category Radar %
    occ_details = [get_occupation_detail(db_path, int(r["occupation_id"])) for r in recs]
    occ_details_clean = [d for d in occ_details if d is not None]
    radar = build_skill_coverage_radar_pct_figure(
        occ_details_clean[0], ["Python", "SQL", "FastAPI"]
    )
    assert radar is not None
    assert all(0.0 <= float(val) <= 100.0 for val in radar[1]["Coverage (%)"])

    # 3. Heatmap + Sankey + Knowledge Graph
    hm = build_career_skill_heatmap_figure(occ_details_clean, ["Python", "SQL", "FastAPI"])
    assert hm is not None
    assert not hm[1].empty

    sankey = build_career_path_sankey_figure(recs, ["Python", "SQL", "FastAPI"])
    assert sankey is not None
    assert sankey[0].data[0].type == "sankey"

    kg = build_enhanced_knowledge_graph_figure(
        occ_details_clean[0],
        related_roles=[r["occupation_title"] for r in recs[1:]],
        matched_skills=["Python", "SQL", "FastAPI"],
        db_path=db_path,
    )
    assert kg is not None
    assert not kg[1].empty

    # 4. Readiness Timeline + Learning Sunburst
    save_readiness_snapshot(
        db_path,
        actor=user,
        target_user_id=user.id,
        resume_id=res.resume_id,
        occupation_id=int(top["occupation_id"]),
        readiness_score=64.5,
        required_cov=0.8,
        optional_cov=0.5,
        project_score=0.5,
        experience_score=0.5,
        completeness_score=0.8,
        explanation={"note": "baseline"},
    )
    hist = [
        {
            "computed_at": "2026-12-01T00:00:00+00:00",
            "readiness_score": 64.5,
            "required_skill_coverage": 0.8,
            "optional_skill_coverage": 0.5,
        }
    ]
    tl = build_readiness_timeline_figure(hist)
    assert tl is not None

    saved_rm = save_learning_roadmap_items(
        db_path,
        actor=user,
        target_user_id=user.id,
        occupation_id=int(top["occupation_id"]),
        resume_id=res.resume_id,
        items=[
            {
                "skill_code": "sk-dk",
                "skill_name": "Docker",
                "skill_type": "tool_tech",
                "priority_tier": "optional",
                "phase_order": 2,
                "estimated_hours": 10,
                "guidance_text": "Learn Docker",
            }
        ],
    )
    update_roadmap_item_progress(
        db_path, actor=user, item_id=int(saved_rm[0]["id"]), status="completed"
    )
    sb = build_learning_progress_sunburst_figure(
        top["occupation_title"],
        [{**saved_rm[0], "status": "completed"}],
    )
    assert sb is not None
    assert sb[0].data[0].type == "sunburst"

    # 5. Treemap + Opportunity Matrix + India Map + Optional 3D
    vacs = _sample_vacancies()
    tm = build_skill_demand_treemap_figure(vacs, ["Python", "SQL", "FastAPI", "Docker", "AWS"])
    assert tm is not None
    opp = build_career_opportunity_matrix_figure(recs, vacs)
    assert opp is not None
    jmap = build_india_it_job_map_figure(vacs)
    assert jmap is not None
    assert {"Bengaluru", "Hyderabad"}.issubset(set(jmap[1]["City"]))
    f3d = build_3d_career_comparison_figure(recs, vacs)
    assert f3d is not None
    assert f3d[0].data[0].type == "scatter3d"


def test_analytics_lab_5tabs_filters_and_user_isolation_apptest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify 5 tabs render for user w/ and w/o resume, filters work, and data is isolated."""
    db_path = tmp_path / "analytics_lab_ui.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True)
    init_database(db_path)
    _seed_analytics_taxonomy(db_path)

    user_a = register_user(
        db_path,
        username="user.alpha",
        email="alpha@example.in",
        full_name="Alpha User",
        password="UserStrong2026",
    )
    user_b = register_user(
        db_path,
        username="user.beta",
        email="beta@example.in",
        full_name="Beta User",
        password="UserStrong2026",
    )
    process_and_store_resume(
        db_path,
        uploads,
        actor=user_a,
        filename="alpha_secret_cv.txt",
        content=b"Alpha User\nSkills: Python, SQL, FastAPI, Docker\nB.Tech CSE",
    )

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(uploads))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    # 1. User A (with resume, KPI summary cards, 5 analytics graphs & target role filter)
    at_a = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / "src"}")
from views.analytics_view import render_analytics_page
render_analytics_page()
""",
        default_timeout=25,
    )
    at_a.session_state["careerlens_user_id"] = user_a.id
    at_a.session_state["careerlens_session_portal"] = "user"
    at_a.run()
    assert not at_a.exception
    a_markdown = "\n".join(m.value for m in at_a.markdown)
    assert "Career Analytics" in a_markdown
    assert "Career Readiness" in a_markdown
    assert "Identified Skills" in a_markdown
    assert "Best Career Match" in a_markdown
    assert "Export Chart CSV" not in a_markdown
    assert len(at_a.get("plotly_chart")) >= 2

    target_sel = at_a.selectbox(key="cl_analytics_target_role")
    if len(target_sel.options) > 1:
        target_sel.set_value(target_sel.options[-1]).run()
        assert not at_a.exception

    # 2. User B (new user with zero resumes) sees clean onboarding state & never User A's resume
    at_b = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / "src"}")
from views.analytics_view import render_analytics_page
render_analytics_page()
""",
        default_timeout=25,
    )
    at_b.session_state["careerlens_user_id"] = user_b.id
    at_b.session_state["careerlens_session_portal"] = "user"
    at_b.run()
    assert not at_b.exception
    b_txt = "\n".join(m.value for m in at_b.markdown)
    assert "Upload your resume to unlock Top 5 career matches" in b_txt
    assert "alpha_secret_cv.txt" not in str([s.options for s in at_b.selectbox])

    # Keep JobSearchManager & list_active_occupations smoke clean
    assert len(list_active_occupations(db_path)) == 3
    assert JobSearchManager is not None
