"""Tests for JobsForce India adapter, skill assessment, skill confirmation & taxonomy quality."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import (
    get_taxonomy_quality_summary,
    list_skill_assessments,
    save_skill_assessment,
    update_resume_extracted_skills,
)
from careerlens.db.schema import init_database
from careerlens.nlp.assessment import evaluate_skill_assessment
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.nlp.roadmap import lookup_official_learning_resource
from careerlens.providers.base import JobSearchQuery, ProviderRateLimitError, ProviderResponseError
from careerlens.providers.jobsforce import JobsForceIndiaProvider
from careerlens.providers.manager import JobSearchManager
from careerlens.security.auth import register_user


def test_jobsforce_provider_normalization_confidential_client_and_errors(tmp_path: Path) -> None:
    """JobsForce adapter handles confidential agencies, verified INR conversion, and errors."""
    settings = load_settings(project_root=tmp_path, environ={})

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["category"] == "IT"
        assert request.url.params["city"] == "Pune"
        assert request.url.params["work_mode"] == "remote"
        return httpx.Response(
            200,
            json={
                "total": 1,
                "results": [
                    {
                        "id": "python-dev-pune",
                        "title": "Python Backend Engineer",
                        "hiring": {
                            "type": "agency",
                            "name": "JobsForce India",
                            "employer": "confidential",
                            "display": "JobsForce India (recruiting for a confidential client)",
                        },
                        "location": {
                            "city": "Pune",
                            "state": "Maharashtra",
                            "country": "India",
                            "remote": True,
                        },
                        "work_mode": "remote",
                        "job_type": "full-time",
                        "salary": {
                            "min": 50000,
                            "max": 80000,
                            "currency": "INR",
                            "period": "monthly",
                        },
                        "summary": "<p>Build FastAPI and PostgreSQL microservices.</p>",
                        "posted_date": "2026-11-30",
                        "apply_url": "https://jobsforceindia.com/apply/python-dev-pune",
                    }
                ],
            },
        )

    prov = JobsForceIndiaProvider(settings, transport=httpx.MockTransport(_ok_handler))
    assert prov.is_configured() is True
    resp = prov.search(JobSearchQuery(keywords="Python", location="Pune", remote_only=True))
    assert resp.provider_name == "jobsforce"
    assert len(resp.vacancies) == 1
    vac = resp.vacancies[0]
    assert "confidential client" in vac.company_name.lower()
    assert vac.city == "Pune"
    assert vac.is_remote is True
    assert vac.salary_verified is True
    assert vac.salary_is_predicted == 0
    assert vac.salary_min == 600000.0
    assert vac.salary_max == 960000.0

    # HTTP 429 & malformed JSON
    err_429 = JobsForceIndiaProvider(
        settings, transport=httpx.MockTransport(lambda _: httpx.Response(429))
    )
    with pytest.raises(ProviderRateLimitError):
        err_429.search(JobSearchQuery(keywords="Python"))

    err_json = JobsForceIndiaProvider(
        settings, transport=httpx.MockTransport(lambda _: httpx.Response(200, text="{bad-json"))
    )
    with pytest.raises(ProviderResponseError):
        err_json.search(JobSearchQuery(keywords="Python"))

    # Also test JobSearchManager integration with JobsForce provider_mode="jobsforce"
    db_path = tmp_path / "jf.db"
    init_database(db_path)
    mgr = JobSearchManager(settings, providers={"jobsforce": prov})
    out = mgr.search_jobs(
        db_path,
        JobSearchQuery(keywords="Python", location="Pune", remote_only=True),
        provider_mode="jobsforce",
    )
    assert out.status == "live"
    assert len(out.vacancies) == 1
    cached_out = mgr.search_jobs(
        db_path,
        JobSearchQuery(keywords="Python", location="Pune", remote_only=True),
        provider_mode="jobsforce",
    )
    assert cached_out.status == "cached"
    assert cached_out.cache_hit is True


def test_assessment_skill_confirmation_learning_links_and_taxonomy_quality(
    tmp_path: Path,
) -> None:
    """Assessments persist history, skill confirmation updates DB, and quality metrics run."""
    db_path = tmp_path / "assess.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    init_database(db_path)

    bundle = validate_and_deduplicate_bundle(
        dataset_name="Test Taxonomy",
        source_name="ESCO",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-t",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-1",
                "isco_group": "2512",
                "nco_2015_code": "2512.01",
                "title": "Python Developer",
                "alt_labels": ["Backend Developer"],
                "description": "Python and SQL engineering",
                "category_name": "Python Development",
                "source_attribution": "ESCO",
            }
        ],
        raw_skills=[
            {
                "skill_code": "sk-1",
                "preferred_label": "Python (computer programming)",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python language",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-2",
                "preferred_label": "Docker",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-1", "skill_code": "sk-1", "relation_type": "essential"},
            {"occupation_code": "occ-1", "skill_code": "sk-2", "relation_type": "optional"},
        ],
        strict_mode=True,
    )
    res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res.dataset_version_id)

    quality = get_taxonomy_quality_summary(db_path)
    assert quality["occupations_count"] == 1
    assert quality["skills_count"] == 2
    assert quality["duplicate_occupation_titles"] == 0
    assert quality["missing_skill_description"] == 1

    user = register_user(
        db_path,
        username="meera.dev",
        email="meera@example.in",
        full_name="Meera Joshi",
        password="MeeraPass2026",
    )

    ev = evaluate_skill_assessment(
        "Python & Backend Engineering",
        {"py_lang": 5, "py_sql": 4, "py_git": 3, "py_debug": 2, "py_patterns": 1},
    )
    assert ev.average_score == 3.0
    assert "Python (computer programming)" in ev.strengths
    assert "use software design patterns" in ev.improvement_areas

    saved = save_skill_assessment(
        db_path,
        actor=user,
        target_user_id=user.id,
        category_name=ev.category_name,
        responses=ev.responses,
        average_score=ev.average_score,
        strengths=ev.strengths,
        improvement_areas=ev.improvement_areas,
        assessed_skills=ev.assessed_skills,
        disclaimer_note=ev.disclaimer_note,
    )
    assert saved["average_score"] == 3.0
    assert len(list_skill_assessments(db_path, actor=user, target_user_id=user.id)) == 1

    proc = process_and_store_resume(
        db_path,
        uploads,
        actor=user,
        filename="meera_cv.txt",
        content=(
            b"Meera Joshi\nSummary: Backend Python Developer.\n"
            b"Skills: Python\nExperience: 2 years building Python web services."
        ),
    )
    updated = update_resume_extracted_skills(
        db_path,
        actor=user,
        resume_id=proc.resume_id,
        confirmed_skills=[
            {"canonical_label": "Python (computer programming)", "display_name": "Python"},
            {"canonical_label": "Docker", "display_name": "Docker"},
        ],
    )
    assert updated is not None
    assert len(updated["extracted_skills"]) == 2
    assert lookup_official_learning_resource("Docker") is not None
