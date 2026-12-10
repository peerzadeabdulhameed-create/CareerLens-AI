"""Integration AppTest suite for Modules 3-7 (Resume, Skills, Recommendations, Gap, Jobs)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import get_resume_text, list_user_resumes
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.providers.adzuna import AdzunaIndiaProvider
from careerlens.providers.manager import JobSearchManager
from careerlens.security.auth import AuthenticatedUser, AuthorizationError, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_test_db(tmp_path: Path) -> tuple[Path, Path, AuthenticatedUser, AuthenticatedUser]:
    db_path = tmp_path / "task2_ui.db"
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    init_database(db_path)

    bundle = validate_and_deduplicate_bundle(
        dataset_name="ESCO ICT + India IT Task2",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-t2",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py",
                "isco_group": "2512",
                "nco_2015_code": "2512.0101",
                "title": "Python Backend Developer",
                "alt_labels": ["Python API Engineer"],
                "description": "Develop Python FastAPI microservices and PostgreSQL databases.",
                "category_name": "Python Development",
                "source_attribution": "ESCO + India IT",
            },
            {
                "occupation_code": "occ-cloud",
                "isco_group": "2523",
                "nco_2015_code": "2523.0101",
                "title": "Cloud DevOps Engineer",
                "alt_labels": ["Site Reliability Engineer"],
                "description": "Manage Docker Kubernetes AWS CI/CD infrastructure.",
                "category_name": "DevOps",
                "source_attribution": "ESCO + India IT",
            },
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "alt_labels": ["Python 3"],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python programming language",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-pg",
                "preferred_label": "PostgreSQL",
                "alt_labels": ["Postgres"],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "PostgreSQL relational database",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-docker",
                "preferred_label": "Docker",
                "alt_labels": ["Docker Engine"],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Container runtime",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-py", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-pg", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-docker", "relation_type": "optional"},
            {
                "occupation_code": "occ-cloud",
                "skill_code": "sk-docker",
                "relation_type": "essential",
            },
        ],
        strict_mode=True,
    )
    ingest_res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, ingest_res.dataset_version_id)

    owner = register_user(
        db_path,
        username="meera.k",
        email="meera@example.in",
        full_name="Meera Krishnan",
        password="MeeraUser2026",
    )
    other = register_user(
        db_path,
        username="arjun.s",
        email="arjun@example.in",
        full_name="Arjun Singh",
        password="ArjunUser2026",
    )
    return db_path, uploads_dir, owner, other


def _all_text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown]
    parts.extend(i.value for i in at.info)
    parts.extend(w.value for w in at.warning)
    parts.extend(e.value for e in at.error)
    parts.extend(s.value for s in at.success)
    parts.extend(c.value for c in at.caption)
    return "\n".join(parts)


def test_resume_and_recommendations_views_and_idor_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Resume review, scanned PDF honest warning, Skill Gap comparison, and deletion."""
    db_path, uploads_dir, owner, other = _seed_test_db(tmp_path)
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    # 1. Process 1 valid TXT resume and 1 empty/scanned PDF
    res_ok = process_and_store_resume(
        db_path,
        uploads_dir,
        actor=owner,
        filename="meera_backend.txt",
        content=(
            b"Meera Krishnan\nEducation: B.Tech Computer Science\n"
            b"Experience: 3 years Python and FastAPI backend services on PostgreSQL."
        ),
    )
    blank_pdf = (
        b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >> endobj\n"
        b"xref\n0 4\n0000000000 65535 f \ntrailer << /Size 4 /Root 1 0 R >>\nstartxref\n"
        b"0\n%%EOF"
    )
    res_scanned = process_and_store_resume(
        db_path,
        uploads_dir,
        actor=owner,
        filename="meera_scanned.pdf",
        content=blank_pdf,
    )

    # Verify IDOR protection on get_resume_text
    assert "FastAPI" in (get_resume_text(db_path, actor=owner, resume_id=res_ok.resume_id) or "")
    with pytest.raises(AuthorizationError):
        get_resume_text(db_path, actor=other, resume_id=res_ok.resume_id)

    # 2. Render Module 3 & 4 Resume page selecting scanned vs valid resumes + deletion
    at_res = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.resume_view import render_resume_page
render_resume_page()
""",
        default_timeout=15,
    )
    at_res.session_state["careerlens_user_id"] = owner.id
    at_res.session_state["careerlens_selected_resume_id"] = res_ok.resume_id
    at_res.run()
    assert len(at_res.exception) == 0
    txt_res = _all_text(at_res)
    assert "Your Skills" in txt_res
    assert "Resume Completeness" in txt_res
    assert "B.Tech" in txt_res

    # Switch history selector to scanned PDF -> explicit OCR-disabled warning
    at_res.selectbox(key="cl_resume_history_select").set_value(res_scanned.resume_id).run()
    assert len(at_res.exception) == 0
    assert any("image-only / scanned resume" in w.value for w in at_res.warning)

    # Delete scanned PDF via button
    at_res.button(key="cl_delete_resume_btn").click().run()
    assert len(at_res.exception) == 0
    remaining = list_user_resumes(db_path, actor=owner, target_user_id=owner.id)
    assert len(remaining) == 1
    assert remaining[0]["id"] == res_ok.resume_id

    # 3. Render Module 5 & 6 Career Recommendations + Skill Gap Analysis
    at_rec = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.recommendations_view import render_recommendations_page
render_recommendations_page()
""",
        default_timeout=15,
    )
    at_rec.session_state["careerlens_user_id"] = owner.id
    at_rec.session_state["careerlens_selected_resume_id"] = res_ok.resume_id
    at_rec.run()
    assert len(at_rec.exception) == 0
    rec_text = _all_text(at_rec)
    assert "Python Backend Developer" in rec_text
    assert "Priority Missing Essential" in rec_text or "Missing Optional" in rec_text
    assert "not hiring probability" in rec_text


def test_jobs_view_unconfigured_fallback_and_mocked_live_search(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify simplified student Job Hunter hides API warnings & renders live matched jobs."""
    db_path, _uploads_dir, owner, _other = _seed_test_db(tmp_path)
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    import views.jobs_view as jobs_view_mod

    prov_settings = load_settings(
        project_root=tmp_path,
        environ={"ADZUNA_APP_ID": "ui_id", "ADZUNA_APP_KEY": "ui_key"},
    )

    # 1. When all providers fail/unavailable -> clean user-friendly message (no technical API key UI)
    monkeypatch.setattr(
        jobs_view_mod,
        "_get_job_search_manager",
        lambda _settings: JobSearchManager(prov_settings, providers={}),
    )

    at_jobs = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.jobs_view import render_jobs_page
render_jobs_page()
""",
        default_timeout=15,
    )
    at_jobs.session_state["careerlens_user_id"] = owner.id
    at_jobs.run()
    assert len(at_jobs.exception) == 0
    initial_txt = _all_text(at_jobs)
    assert "API Keys Unset" not in initial_txt
    assert "Ready (Zero-Key)" not in initial_txt
    assert not any(sb.key == "cl_job_provider" for sb in at_jobs.selectbox)
    assert not any(cb.key == "cl_job_bypass_cache" for cb in at_jobs.checkbox)

    at_jobs.text_input(key="cl_job_keywords").set_value("Python")
    [b for b in at_jobs.button if b.label == "Search Jobs"][0].click().run()
    assert len(at_jobs.exception) == 0
    assert any("temporarily unavailable" in i.value.lower() for i in at_jobs.info)

    # 2. Inject mocked Adzuna manager -> automatic search works cleanly without Provider Mode UI
    def _adzuna_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            json={
                "count": 2,
                "results": [
                    {
                        "id": "t2-ad-1",
                        "title": "Senior Python API Engineer",
                        "description": "FastAPI PostgreSQL Bengaluru",
                        "redirect_url": "https://www.adzuna.in/land/ad/t2-1",
                        "company": {"display_name": "Bengaluru Fintech"},
                        "location": {"display_name": "Bengaluru, Karnataka"},
                        "salary_min": 1500000.0,
                        "salary_max": 2200000.0,
                        "salary_is_predicted": 0,
                    },
                    {
                        "id": "t2-ad-2",
                        "title": "Junior Python Trainee",
                        "description": "Python training",
                        "redirect_url": "https://www.adzuna.in/land/ad/t2-2",
                        "company": {"display_name": "Noida Co"},
                        "location": {"display_name": "Noida, Uttar Pradesh"},
                        "salary_min": 400000.0,
                        "salary_max": 500000.0,
                        "salary_is_predicted": 1,
                    },
                ],
            },
        )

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

    [b for b in at_jobs.button if b.label == "Search Jobs"][0].click().run()
    assert len(at_jobs.exception) == 0
    jobs_text = _all_text(at_jobs)
    assert "Senior Python API Engineer" in jobs_text
    assert "INR 1,500,000 - 2,200,000 (annual, verified)" in jobs_text
    assert "400,000" not in jobs_text
    assert "Salary not verified / omitted" in jobs_text
    assert "Jobs by Adzuna" in jobs_text
