"""Unit tests for TF-IDF/cosine validation, roadmap generation, knowledge graph & job overlap."""

from __future__ import annotations

import math
from pathlib import Path

from careerlens.analytics.charts import build_career_knowledge_graph_figure
from careerlens.nlp.matcher import CareerMatcher, OccupationRecommendation
from careerlens.nlp.roadmap import generate_roadmap_plan, load_skill_metadata_map
from careerlens.nlp.skill_extractor import (
    extract_resume_profile,
    load_active_skill_vocabulary,
    merge_self_assessed_skills,
)
from careerlens.providers.base import NormalizedVacancy
from careerlens.providers.manager import score_vacancy_skill_overlap

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _get_or_seed_esco_db(tmp_path: Path) -> Path:
    db_path = PROJECT_ROOT / "data" / "careerlens.db"
    if db_path.is_file():
        return db_path
    from careerlens.data_pipeline.esco_loader import load_and_validate_esco_snapshot
    from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
    from careerlens.db.schema import init_database

    seeded = tmp_path / "esco_tfidf.db"
    init_database(seeded)
    raw_path = PROJECT_ROOT / "data" / "raw" / "esco_v1_2_1_ict_raw.json"
    bundle = load_and_validate_esco_snapshot(raw_path, strict_mode=False)
    staged = stage_dataset_bundle(seeded, bundle, actor_username="test_seed")
    activate_dataset_version(seeded, staged.dataset_version_id, actor_username="test_seed")
    return seeded


def test_tfidf_and_cosine_mathematical_invariants_on_live_esco(tmp_path: Path) -> None:
    """Validate L2 unit norms, IDF>=1, symmetry, self-similarity, and pairwise cosine bounds."""
    db_path = _get_or_seed_esco_db(tmp_path)
    matcher = CareerMatcher.from_database(db_path)

    report = matcher.validate_tfidf_and_cosine_invariants()
    assert report["passed"] is True
    assert report["profile_count"] == 88
    assert report["vocab_size"] > 500
    assert report["max_l2_norm_deviation"] <= 1e-5
    assert report["min_idf"] >= 1.0
    assert report["min_self_similarity"] >= 0.999
    assert report["symmetry_max_error"] <= 1e-6
    assert report["empty_text_similarity"] == 0.0

    sim_same = matcher.compute_pairwise_cosine_similarity(
        "Python developer FastAPI SQL backend",
        "Python developer FastAPI SQL backend",
    )
    sim_diff = matcher.compute_pairwise_cosine_similarity(
        "Python developer FastAPI SQL backend",
        "Figma wireframe UI UX accessibility prototype",
    )
    assert sim_same >= 0.999
    assert 0.0 <= sim_diff < sim_same
    assert matcher.compute_pairwise_cosine_similarity("", "Python developer") == 0.0


def test_improved_aliases_self_assessment_merge_and_roadmap(tmp_path: Path) -> None:
    """Verify expanded IT aliases, safe self-assessment blending, and phased roadmap math."""
    db_path = _get_or_seed_esco_db(tmp_path)
    vocab = load_active_skill_vocabulary(db_path)
    skill_meta = load_skill_metadata_map(db_path)

    text = (
        "Technical Skills: Python, SDLC, RDBMS, Debugging, Design Patterns, "
        "PyCharm, Generative AI, LLM, PySpark, Airflow, Microservices.\n"
        "Experience: 2 years backend data engineering."
    )
    ext = extract_resume_profile(text, vocab)
    canonical_low = {s.canonical_label.casefold() for s in ext.skills}
    assert "python (computer programming)" in canonical_low
    assert "systems development life-cycle" in canonical_low
    assert "database management systems" in canonical_low
    assert "debug software" in canonical_low
    assert "use software design patterns" in canonical_low
    assert "principles of artificial intelligence" in canonical_low
    assert "integrated development environment software" in canonical_low
    assert "data extraction, transformation and loading tools" in canonical_low
    assert "data science" in canonical_low

    merged = merge_self_assessed_skills(ext, ["Docker", "Python (computer programming)"], vocab)
    # Existing Python must not duplicate; Docker added via self-assessment
    python_count = sum(
        1 for s in merged.skills if s.canonical_label.casefold() == "python (computer programming)"
    )
    assert python_count == 1
    assert any(s.section == "self_assessment" for s in merged.skills)

    gap = OccupationRecommendation(
        occupation_id=10,
        occupation_code="occ-py",
        title="Python Developer (India IT Track)",
        category_name="Python Development",
        isco_group="2512",
        nco_2015_code="2512.01",
        source_attribution="ESCO",
        tfidf_similarity=0.5,
        essential_coverage=0.5,
        optional_coverage=0.0,
        overall_match_score=40.0,
        matched_skills=("Python (computer programming)",),
        matched_essential_count=1,
        total_essential_count=3,
        matched_optional_count=0,
        total_optional_count=1,
        missing_essential_skills=("SQL", "debug software"),
        missing_optional_skills=("cloud technologies",),
        explanation={},
    )
    plan = generate_roadmap_plan(
        target_gap=gap,
        skill_metadata=skill_meta,
        experience_level="fresher",
        weekly_study_hours=10,
        already_known_skills=("debug software",),
    )
    assert plan.essential_count == 1
    assert plan.optional_count == 1
    assert [it.skill_name for it in plan.items] == ["SQL", "cloud technologies"]
    assert plan.items[0].phase_order == 1
    assert plan.items[1].phase_order == 2
    assert plan.estimated_weeks == math.ceil(plan.total_hours / 10)


def test_knowledge_graph_figure_and_vacancy_skill_overlap() -> None:
    """Validate interactive Career Knowledge Graph traces and boundary-safe job skill overlap."""
    assert build_career_knowledge_graph_figure(None) is None

    occ_detail = {
        "title": "Python Developer (India IT Track)",
        "category_name": "Python Development",
        "isco_group": "2512",
        "nco_2015_code": "2512",
        "essential_skills": [
            {"preferred_label": "Python", "skill_type": "knowledge", "description": "Python"},
            {"preferred_label": "SQL", "skill_type": "knowledge", "description": "SQL queries"},
            {"preferred_label": "Debugging", "skill_type": "skill/competence", "description": ""},
        ],
        "optional_skills": [
            {"preferred_label": "Docker", "skill_type": "skill/competence", "description": ""},
            {"preferred_label": "Redis", "skill_type": "knowledge", "description": ""},
        ],
    }
    fig = build_career_knowledge_graph_figure(
        occ_detail,
        matched_skills=["Python"],
        in_progress_skills=["SQL"],
        completed_skills=[],
    )
    assert fig is not None
    trace_names = [t.name for t in fig.data]
    assert "Target Role" in trace_names
    assert "IT Category" in trace_names
    assert "Matched / Completed" in trace_names
    assert "In Progress" in trace_names
    assert "Missing Essential" in trace_names
    assert "Missing Optional" in trace_names

    # Coordinates must all be finite (excluding edge None separators)
    for trace in fig.data:
        for val in list(trace.x) + list(trace.y):
            if val is not None:
                assert math.isfinite(float(val))

    vac = NormalizedVacancy(
        provider_name="adzuna",
        external_job_id="ov-1",
        dedup_hash="h1",
        title="Backend Developer (Python / PostgreSQL)",
        company_name="Bengaluru Labs",
        location_raw="Bengaluru",
        city="Bengaluru",
        description_snippet="Good communication, React UI, and Docker containers needed.",
        redirect_url="https://www.adzuna.in/land/ad/1",
        raw_payload_hash="p1",
    )
    matched = score_vacancy_skill_overlap(
        vac,
        ["Python (computer programming)", "PostgreSQL", "Docker", "Go", "C"],
    )
    assert matched == ("Docker", "PostgreSQL", "Python (computer programming)")
