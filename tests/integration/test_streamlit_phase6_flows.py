"""AppTest integration tests for Phase 6 Profile, Learning Roadmap, Graph & Job Skill Overlap."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import (
    list_learning_roadmap_items,
    upsert_user_career_profile,
)
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.providers.adzuna import AdzunaIndiaProvider
from careerlens.providers.manager import JobSearchManager
from careerlens.security.auth import register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown]
    parts.extend(i.value for i in at.info)
    parts.extend(w.value for w in at.warning)
    parts.extend(e.value for e in at.error)
    parts.extend(s.value for s in at.success)
    parts.extend(c.value for c in at.caption)
    return "\n".join(parts)


def test_phase6_profile_roadmap_graph_and_job_overlap_apptest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Career Profile, Learning Roadmap progress, Knowledge Graph, and Job Match UI."""
    db_path = tmp_path / "phase6_ui.db"
    uploads_dir = tmp_path / "uploads"
    backups_dir = tmp_path / "backups"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    backups_dir.mkdir(parents=True, exist_ok=True)
    init_database(db_path)

    bundle = validate_and_deduplicate_bundle(
        dataset_name="ESCO ICT + India IT Phase6",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-p6",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py",
                "isco_group": "2512",
                "nco_2015_code": "2512.01",
                "title": "Python Backend Developer",
                "alt_labels": ["Python API Engineer"],
                "description": "Python FastAPI and SQL microservices.",
                "category_name": "Python Development",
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
                "description": "Python language",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-sql",
                "preferred_label": "SQL",
                "alt_labels": ["PostgreSQL"],
                "skill_type": "knowledge",
                "reuse_level": "sector-specific",
                "description": "Structured Query Language for relational databases.",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-docker",
                "preferred_label": "Docker",
                "alt_labels": [],
                "skill_type": "skill/competence",
                "reuse_level": "sector-specific",
                "description": "Container virtualization runtime.",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-py", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-sql", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-docker", "relation_type": "optional"},
        ],
        strict_mode=True,
    )
    res_ing = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res_ing.dataset_version_id)

    user = register_user(
        db_path,
        username="tanvi.p",
        email="tanvi@example.in",
        full_name="Tanvi Patel",
        password="TanviUser2026",
    )
    process_and_store_resume(
        db_path,
        uploads_dir,
        actor=user,
        filename="tanvi_cv.txt",
        content=(
            b"Tanvi Patel\nSummary: Backend Python Developer.\n"
            b"Skills: Python\nExperience: 1 year building Python backend scripting utilities."
        ),
    )

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(uploads_dir))
    monkeypatch.setenv("CAREERLENS_BACKUPS_DIR", str(backups_dir))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    # 1. Profile & Roadmap view: update career profile & generate roadmap
    at_rm = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.roadmap_view import render_roadmap_page
render_roadmap_page()
""",
        default_timeout=20,
    )
    at_rm.session_state["careerlens_user_id"] = user.id
    at_rm.run()
    assert len(at_rm.exception) == 0

    at_rm.selectbox(key="cl_prof_cat").set_value("Python Development")
    at_rm.selectbox(key="cl_prof_city").set_value("Pune")
    at_rm.number_input(key="cl_prof_hours").set_value(12)
    at_rm.session_state["cl_roadmap_active_tab"] = "Personalized Learning Roadmap"
    at_rm.run()
    assert len(at_rm.exception) == 0
    at_rm.button(key="cl_roadmap_generate_btn").click().run()
    assert len(at_rm.exception) == 0
    assert any("Saved" in s.value for s in at_rm.success)

    items = list_learning_roadmap_items(db_path, actor=user, target_user_id=user.id)
    assert {it["skill_name"] for it in items} == {"SQL", "Docker"}
    sql_item = next(it for it in items if it["skill_name"] == "SQL")

    # Mark SQL milestone completed via UI
    at_rm.selectbox(key=f"cl_rm_st_{sql_item['id']}").set_value("completed")
    at_rm.text_input(key=f"cl_rm_note_{sql_item['id']}").set_value("Completed SQL joins")
    at_rm.button(key=f"cl_rm_save_{sql_item['id']}").click().run()
    assert len(at_rm.exception) == 0
    assert any("Updated 'SQL' -> Completed" in s.value for s in at_rm.success)

    # 2. Save self-assessed Docker skill & test blended Recommendations view
    upsert_user_career_profile(
        db_path,
        actor=user,
        target_user_id=user.id,
        target_category_name="Python Development",
        preferred_city="Pune",
        remote_preference="hybrid",
        experience_level="fresher",
        weekly_study_hours=12,
        self_assessed_skills=["Docker"],
    )
    at_rec = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.recommendations_view import render_recommendations_page
render_recommendations_page()
""",
        default_timeout=20,
    )
    at_rec.session_state["careerlens_user_id"] = user.id
    at_rec.run()
    assert len(at_rec.exception) == 0
    at_rec.checkbox(key="cl_rec_blend_profile").set_value(True).run()
    assert len(at_rec.exception) == 0
    assert "Python Backend Developer" in _text(at_rec)

    # 3. Job Hunter view: candidate skill overlap & cached repeat search
    prov_settings = load_settings(
        project_root=tmp_path,
        environ={"ADZUNA_APP_ID": "p6_id", "ADZUNA_APP_KEY": "p6_key"},
    )
    adzuna_calls = {"count": 0}

    def _adzuna_handler(request: httpx.Request) -> httpx.Response:
        del request
        adzuna_calls["count"] += 1
        return httpx.Response(
            200,
            json={
                "count": 1,
                "results": [
                    {
                        "id": "p6-ad-1",
                        "title": "Python & Docker Developer",
                        "description": "Build Python backend services with SQL and Docker.",
                        "redirect_url": "https://www.adzuna.in/land/ad/p6-1",
                        "company": {"display_name": "Pune Cloud Tech"},
                        "location": {"display_name": "Pune, Maharashtra"},
                        "salary_is_predicted": 0,
                        "salary_min": 900000.0,
                        "salary_max": 1300000.0,
                    }
                ],
            },
        )

    import views.jobs_view as jobs_view_mod

    monkeypatch.setattr(
        jobs_view_mod,
        "_get_job_search_manager",
        lambda _settings: JobSearchManager(
            prov_settings,
            providers={
                "adzuna": AdzunaIndiaProvider(
                    prov_settings,
                    transport=httpx.MockTransport(_adzuna_handler),
                )
            },
        ),
    )

    at_jobs = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.jobs_view import render_jobs_page
render_jobs_page()
""",
        default_timeout=20,
    )
    at_jobs.session_state["careerlens_user_id"] = user.id
    at_jobs.run()
    assert len(at_jobs.exception) == 0
    [b for b in at_jobs.button if b.label == "Search Jobs"][0].click().run()
    assert len(at_jobs.exception) == 0
    jobs_txt = _text(at_jobs)
    first_count = adzuna_calls["count"]
    assert first_count >= 1
    assert "Pune Cloud Tech" in jobs_txt
    assert "Docker Developer" in jobs_txt
    assert "Updated " in jobs_txt
    assert "Last Checked:" in jobs_txt
    assert "Required skills:" in jobs_txt
    assert "Your matched skills:" in jobs_txt
    assert "Python" in jobs_txt

    # Repeat same search -> served from local cache without additional HTTP requests
    [b for b in at_jobs.button if b.label == "Search Jobs"][0].click().run()
    assert adzuna_calls["count"] == first_count
    assert "Last Checked:" in _text(at_jobs)
