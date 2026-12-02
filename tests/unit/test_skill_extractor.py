"""Unit and DB-backed tests for skill, experience, and education extraction."""

from __future__ import annotations

from pathlib import Path

from careerlens.nlp.skill_extractor import (
    EXTRACTOR_VERSION,
    build_skill_vocabulary_from_records,
    extract_resume_profile,
    load_active_skill_vocabulary,
)


def _sample_vocab():
    return build_skill_vocabulary_from_records(
        [
            {
                "skill_code": "sk:python",
                "preferred_label": "Python (computer programming)",
                "alt_labels": ["Python 3"],
                "skill_type": "knowledge",
            },
            {
                "skill_code": "sk:java",
                "preferred_label": "Java (computer programming)",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
            {
                "skill_code": "sk:js",
                "preferred_label": "JavaScript",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
            {
                "skill_code": "sk:jsfw",
                "preferred_label": "JavaScript Framework",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
            {
                "skill_code": "sk:sql",
                "preferred_label": "SQL",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
            {
                "skill_code": "sk:postgres",
                "preferred_label": "PostgreSQL",
                "alt_labels": ["Postgres"],
                "skill_type": "tool_tech",
            },
            {
                "skill_code": "sk:git",
                "preferred_label": "tools for software configuration management",
                "alt_labels": ["source control", "NOC"],
                "skill_type": "skill/competence",
            },
            {
                "skill_code": "sk:container",
                "preferred_label": "manage ICT virtualisation environments",
                "alt_labels": ["manage containerization"],
                "skill_type": "skill/competence",
            },
            {
                "skill_code": "sk:cloud",
                "preferred_label": "cloud technologies",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
            {
                "skill_code": "sk:ml",
                "preferred_label": "machine learning",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
            {
                "skill_code": "sk:stdml",
                "preferred_label": "ML (computer programming)",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
            {
                "skill_code": "sk:r",
                "preferred_label": "R",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
            {
                "skill_code": "sk:cpp",
                "preferred_label": "C++",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
            {
                "skill_code": "sk:go",
                "preferred_label": "Go (computer programming)",
                "alt_labels": [],
                "skill_type": "knowledge",
            },
        ]
    )


def test_extracts_skills_experience_and_education_with_confidence() -> None:
    """Extractor accurately identifies skills, aliases, work years, and Indian IT degree."""
    resume = """
    Rohan Verma
    Bengaluru, India

    Summary
    Backend engineer focused on scalable Python APIs and cloud deployments.

    Technical Skills
    Python, Django, FastAPI, PostgreSQL, Docker, Kubernetes, AWS, Git, SQL, React

    Work Experience
    Software Engineer — FinTech Bengaluru (3.5 years experience)
    - Built REST microservices in Python and FastAPI backed by PostgreSQL.
    - Containerized workloads using Docker and managed deployments on AWS.

    Education
    B.Tech in Computer Science and Engineering — VTU, 2021
    """
    result = extract_resume_profile(resume, _sample_vocab())

    assert result.extractor_version == EXTRACTOR_VERSION
    assert result.overall_confidence == "high"
    assert "skills" in result.sections_detected
    assert "experience" in result.sections_detected
    assert "education" in result.sections_detected

    by_code = {s.skill_code: s for s in result.skills}
    assert "sk:python" in by_code
    assert by_code["sk:python"].confidence == "high"
    assert set(by_code["sk:python"].matched_terms) >= {"Python", "Django", "FastAPI"}
    assert "sk:postgres" in by_code
    assert "sk:container" in by_code
    assert "sk:cloud" in by_code
    assert "sk:git" in by_code
    assert "sk:jsfw" in by_code  # React alias

    assert result.experience.years_min == 3.5
    assert result.experience.years_max == 3.5
    assert result.experience.confidence == "high"

    assert len(result.education) == 1
    assert result.education[0].degree == "B.Tech"
    assert result.education[0].year == 2021
    assert result.education[0].field_of_study is not None
    assert "Computer Science" in result.education[0].field_of_study


def test_false_positive_guards_for_short_tokens_and_prose() -> None:
    """Short skills (R, Go, ML, C++) and degree names (B.E.) avoid prose false positives."""
    resume = """
    Summary
    Aspiring engineer looking to be part of a collaborative team and go live with projects.
    Completed 4 years B.Tech degree and learned React, C++, and ML algorithms.

    Experience
    Data Science Intern (Jan 2024 - Jul 2024)
    - Built ML classification pipelines and evaluated models.
    """
    result = extract_resume_profile(resume, _sample_vocab())
    codes = {s.skill_code for s in result.skills}

    assert "sk:cpp" in codes
    assert "sk:jsfw" in codes  # React
    assert "sk:ml" in codes  # ML maps to Machine Learning
    assert "sk:stdml" not in codes  # Must NOT map ML to Standard ML
    assert "sk:r" not in codes  # Must NOT extract R from React or prose
    assert "sk:go" not in codes  # Must NOT extract Go from "go live"

    # Must NOT extract B.E. from "to be"
    degrees = {ed.degree for ed in result.education}
    assert "B.E." not in degrees
    assert "B.Tech" in degrees

    # Must NOT treat "4 years B.Tech" as 4 years work experience; instead computes internship range
    assert result.experience.years_min is not None
    assert result.experience.years_min < 1.0
    assert result.experience.is_fresher_or_intern_only is True


def test_empty_and_non_it_resume_reports_honest_low_none_confidence() -> None:
    """Empty text or non-IT content returns none confidence without fabricating skills."""
    empty_res = extract_resume_profile("   \n ", _sample_vocab())
    assert empty_res.overall_confidence == "none"
    assert empty_res.skills == ()

    non_it = (
        "Experienced retail store manager handling cash registers, inventory audits, "
        "and floor merchandising in Mumbai."
    )
    non_it_res = extract_resume_profile(non_it, _sample_vocab())
    assert non_it_res.overall_confidence == "none"
    assert non_it_res.skills == ()
    assert non_it_res.experience.years_min is None
    assert len(non_it_res.warnings) >= 1


def test_extract_against_live_active_esco_database(tmp_path: Path) -> None:
    """Active SQLite ESCO vocabulary loads cleanly and excludes unlinked search noise."""
    project_root = Path(__file__).resolve().parents[2]
    db_path = project_root / "data" / "careerlens.db"
    if not db_path.is_file():
        from careerlens.data_pipeline.esco_loader import load_and_validate_esco_snapshot
        from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
        from careerlens.db.schema import init_database

        db_path = tmp_path / "esco_unit.db"
        init_database(db_path)
        raw_path = project_root / "data" / "raw" / "esco_v1_2_1_ict_raw.json"
        bundle = load_and_validate_esco_snapshot(raw_path, strict_mode=False)
        staged = stage_dataset_bundle(db_path, bundle, actor_username="test_seed")
        activate_dataset_version(db_path, staged.dataset_version_id, actor_username="test_seed")
    assert db_path.is_file()

    vocab = load_active_skill_vocabulary(db_path)
    assert len(vocab) > 500

    # Ensure unlinked non-IT ESCO search noise never enters active extractor vocabulary
    labels = {rule.canonical_label.lower() for rule in vocab}
    assert "coil metal" not in labels
    assert "clinical immunology" not in labels

    sample_resume = """
    Sneha Iyer
    Technical Skills: Python, Machine Learning, Deep Learning, SQL, PostgreSQL, Docker, AWS, Git
    Experience: 2 years as Data Scientist in Hyderabad
    Education: MCA, 2022
    """
    res = extract_resume_profile(sample_resume, vocab)
    assert res.overall_confidence == "high"
    extracted_names = {s.display_name.casefold() for s in res.skills}
    expected_lower = {
        "python",
        "machine learning",
        "deep learning",
        "sql",
        "postgresql",
        "docker",
        "aws",
    }
    assert expected_lower <= extracted_names
    all_matched_terms = {t.casefold() for s in res.skills for t in s.matched_terms}
    assert "git" in all_matched_terms
    assert res.experience.years_min == 2.0
    assert res.education[0].degree == "MCA"
