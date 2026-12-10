"""Integration tests for the CareerLens Modern IT Taxonomy v2.0.0 expansion."""

from __future__ import annotations

import sqlite3
from collections import Counter
from pathlib import Path

from careerlens.constants import IT_CATEGORY_NAMES
from careerlens.data_pipeline.esco_loader import load_and_validate_esco_snapshot
from careerlens.data_pipeline.ingestor import (
    activate_dataset_version,
    ensure_active_dataset_loaded,
    get_active_dataset_summary,
    load_processed_dataset_bundle,
    stage_dataset_bundle,
)
from careerlens.db.repositories import (
    get_occupation_detail,
    list_active_occupations,
    upsert_user_career_profile,
)
from careerlens.db.schema import init_database
from careerlens.nlp.matcher import CareerMatcher
from careerlens.nlp.roadmap import generate_roadmap_plan, load_skill_metadata_map
from careerlens.nlp.skill_extractor import (
    extract_resume_profile,
    extract_skills,
    load_active_skill_vocabulary,
    segment_resume_lines,
)
from careerlens.security.auth import register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROCESSED_V2 = PROJECT_ROOT / "data" / "processed" / "india_it_taxonomy_v2.json"
RAW_ESCO = PROJECT_ROOT / "data" / "raw" / "esco_v1_2_1_ict_raw.json"


def test_v2_dataset_integrity_and_provenance() -> None:
    """Verify v2 bundle counts, all 18 categories, origin tagging, and metadata completeness."""
    assert PROCESSED_V2.is_file()
    bundle = load_processed_dataset_bundle(PROCESSED_V2)

    assert bundle.version_tag == "v2.0.0"
    assert bundle.summary.accepted_occupations == 144
    assert bundle.summary.accepted_skills == 1076
    assert bundle.summary.accepted_relations == 6223
    assert bundle.summary.duplicate_occupations_removed == 0
    assert bundle.summary.duplicate_skills_removed == 0
    assert bundle.summary.orphan_relations_removed == 0
    assert bundle.summary.rejected_invalid_count == 0
    assert set(bundle.summary.covered_categories) == set(IT_CATEGORY_NAMES)
    assert not bundle.summary.missing_categories

    origins = Counter(occ.role_origin for occ in bundle.occupations)
    assert origins["official_occupation"] == 99
    assert origins["careerlens_specialization"] == 45

    for occ in bundle.occupations:
        assert occ.career_domain.strip() != ""
        meta = occ.profile_metadata
        assert meta.get("verification_date") == "2026-12-04"
        assert isinstance(meta.get("source_references"), list) and len(meta["source_references"]) >= 2
        assert isinstance(meta.get("suggested_learning_roadmap"), list) and len(meta["suggested_learning_roadmap"]) >= 2
        # Strict non-fabrication check: never store fake salary or fake demand metrics
        assert "salary" not in meta
        assert "average_salary" not in meta
        assert "demand_score" not in meta


def test_clean_deployment_bootstrap_and_migration_preserves_user_data(tmp_path: Path) -> None:
    """Verify clean bootstrap loads v2 and upgrading from v1 backs up and preserves user data."""
    clean_db = tmp_path / "clean_deploy.db"
    init_database(clean_db)
    boot_res = ensure_active_dataset_loaded(
        clean_db,
        processed_dir=PROJECT_ROOT / "data" / "processed",
        backups_dir=tmp_path / "clean_backups",
    )
    assert boot_res is not None
    assert boot_res.validation_status == "active"
    assert boot_res.already_existed is False
    summary = get_active_dataset_summary(clean_db)
    assert summary is not None
    assert summary["version_tag"] == "v2.0.0"
    assert summary["occupation_count"] == 144
    assert summary["skill_count"] == 1076
    assert summary["relation_count"] == 6223

    # Repeat call must be strictly idempotent
    repeat_res = ensure_active_dataset_loaded(
        clean_db,
        processed_dir=PROJECT_ROOT / "data" / "processed",
        backups_dir=tmp_path / "clean_backups",
    )
    assert repeat_res is not None
    assert repeat_res.already_existed is True

    # Simulate legacy v1.2.1 DB with active user, profile, and resume
    mig_db = tmp_path / "legacy_mig.db"
    backups_dir = tmp_path / "mig_backups"
    init_database(mig_db)
    v1_bundle = load_and_validate_esco_snapshot(RAW_ESCO, strict_mode=False)
    v1_stage = stage_dataset_bundle(mig_db, v1_bundle, actor_username="test_setup")
    activate_dataset_version(mig_db, v1_stage.dataset_version_id, actor_username="test_setup")

    actor = register_user(
        mig_db,
        username="test_student_mig",
        email="mig.student@example.com",
        password="StrongPassword!123",
        full_name="Test Student",
        role="user",
        require_manual_approval=False,
    )
    upsert_user_career_profile(
        mig_db,
        actor=actor,
        target_user_id=actor.id,
        target_category_name="Backend Development",
        preferred_city="Bengaluru",
        remote_preference="hybrid",
        experience_level="fresher",
        weekly_study_hours=12,
        self_assessed_skills=["Python", "SQL"],
        career_goal_note="Backend target",
    )

    mig_res = ensure_active_dataset_loaded(
        mig_db,
        processed_dir=PROJECT_ROOT / "data" / "processed",
        backups_dir=backups_dir,
    )
    assert mig_res is not None
    assert mig_res.already_existed is False
    assert list(backups_dir.glob("careerlens_backup_*.db")) != []

    conn = sqlite3.connect(mig_db)
    try:
        user_cnt = conn.execute("SELECT COUNT(*) FROM users;").fetchone()[0]
        prof_cnt = conn.execute("SELECT COUNT(*) FROM user_career_profiles;").fetchone()[0]
        versions = conn.execute(
            "SELECT version_tag, validation_status FROM dataset_versions ORDER BY id ASC;"
        ).fetchall()
    finally:
        conn.close()

    assert user_cnt == 1
    assert prof_cnt == 1
    assert versions == [("v1.2.1", "archived"), ("v2.0.0", "active")]

    occs = list_active_occupations(mig_db, search_query="Generative AI")
    assert any(o["title"] == "Generative AI & LLM Engineer" for o in occs)
    detail = get_occupation_detail(mig_db, int(occs[0]["id"]))
    assert detail is not None
    assert detail["role_origin"] == "careerlens_specialization"
    assert detail["profile_metadata"].get("programming_languages")


def test_expanded_skill_extraction_aliases_and_disambiguation(tmp_path: Path) -> None:
    """Verify modern alias normalization and strict boundaries on v2 active vocabulary."""
    db_path = tmp_path / "vocab.db"
    init_database(db_path)
    ensure_active_dataset_loaded(
        db_path,
        processed_dir=PROJECT_ROOT / "data" / "processed",
        backups_dir=None,
    )
    vocab = load_active_skill_vocabulary(db_path)

    resume_text = (
        "Summary\n"
        "Worked with R&D engineering teams to go to production fast.\n\n"
        "Technical Skills\n"
        "Languages: JavaScript, TypeScript, Python, Java, C++, Golang, C, Rust\n"
        "Frontend & Backend: ReactJS, Next.js, Three.js, FastAPI, NestJS, NodeJS\n"
        "Data & AI: Postgres, MongoDB, PyTorch, RAG, Embeddings, Vector Databases, Kafka, Airflow, Apache Spark\n"
        "Cloud & QA: K8s, Docker, Terraform, GitHub Actions, Playwright, Pytest, OWASP, SIEM\n"
    )
    res = extract_skills(segment_resume_lines(resume_text), vocab)
    by_display = {s.display_name.casefold(): s for s in res}
    canon_labels = {s.canonical_label.casefold() for s in res}

    for expected in (
        "javascript",
        "typescript",
        "python",
        "java",
        "c++",
        "c",
        "rust",
        "react",
        "next.js",
        "three.js",
        "fastapi",
        "nestjs",
        "node.js",
        "postgresql",
        "mongodb",
        "pytorch",
        "rag",
        "embeddings",
        "vector databases",
        "kafka",
        "airflow",
        "apache spark",
        "kubernetes",
        "docker",
        "terraform",
        "playwright",
        "pytest",
        "owasp",
        "siem",
    ):
        assert expected in canon_labels or expected in by_display, f"Missing extracted skill: {expected}"

    # Ensure "JavaScript" didn't false-trigger "C#" and "R&D" didn't false-trigger "R"
    assert "c#" not in canon_labels
    assert "r" not in canon_labels

    # Prose-only text must not extract Java from JavaScript or Go/R/C from plain words
    prose_only = "Summary\nSenior JavaScript UI engineer helping teams go to market cleanly with R&D."
    prose_res = extract_skills(segment_resume_lines(prose_only), vocab)
    prose_canon = {s.canonical_label.casefold() for s in prose_res}
    assert "java (computer programming)" not in prose_canon
    assert "go" not in prose_canon
    assert "r" not in prose_canon
    assert "c" not in prose_canon


def test_multi_profile_career_matching_and_roadmaps(tmp_path: Path) -> None:
    """Audit CareerMatcher top-3 rankings, explainability, and roadmaps across 13 IT profiles."""
    db_path = tmp_path / "matcher_v2.db"
    init_database(db_path)
    ensure_active_dataset_loaded(
        db_path,
        processed_dir=PROJECT_ROOT / "data" / "processed",
        backups_dir=None,
    )
    vocab = load_active_skill_vocabulary(db_path)
    matcher = CareerMatcher.from_database(db_path)
    skill_meta = load_skill_metadata_map(db_path)

    profiles: list[tuple[str, str, set[str]]] = [
        (
            "Frontend React/Next.js",
            "Technical Skills\nReact, Next.js, TypeScript, JavaScript, Tailwind CSS, HTML, CSS, Git, Playwright",
            {"Frontend Development", "Web Development", "Full Stack Development"},
        ),
        (
            "3D Interactive Web",
            "Technical Skills\nThree.js, WebGL, React Three Fiber, GSAP, React, TypeScript, CSS, Figma",
            {"Frontend Development", "Web Development", "UI/UX Design"},
        ),
        (
            "Backend Python/FastAPI",
            "Technical Skills\nPython, FastAPI, PostgreSQL, Redis, Docker, REST APIs, Pytest, Git, SQL",
            {"Backend Development", "Python Development", "Software Development"},
        ),
        (
            "Full Stack MERN",
            "Technical Skills\nMongoDB, Express.js, React, Node.js, JavaScript, TypeScript, REST APIs, Docker, Git",
            {"Full Stack Development", "Web Development", "Backend Development", "Frontend Development"},
        ),
        (
            "GenAI / LLM Engineer",
            "Technical Skills\nPython, LLMs, RAG, Embeddings, Vector Databases, AI Agents, FastAPI, Model Evaluation, Docker",
            {"Artificial Intelligence", "Machine Learning", "Python Development"},
        ),
        (
            "Machine Learning Engineer",
            "Technical Skills\nPython, PyTorch, TensorFlow, Scikit-learn, Model Evaluation, MLOps, Docker, Git",
            {"Machine Learning", "Artificial Intelligence", "Data Science"},
        ),
        (
            "Data Scientist",
            "Technical Skills\nPython, Pandas, NumPy, Scikit-learn, SQL, Data Science, Machine Learning",
            {"Data Science", "Machine Learning", "Data Analytics"},
        ),
        (
            "Data Engineer",
            "Technical Skills\nPython, SQL, Apache Spark, Kafka, Airflow, ETL, Data Warehouses, Distributed Processing, AWS",
            {"Data Science", "Database Administration", "Data Analytics"},
        ),
        (
            "BI / Data Analyst",
            "Technical Skills\nSQL, Power BI, Tableau, Data Analytics, Business Intelligence, ETL, PostgreSQL",
            {"Data Analytics", "Database Administration", "Data Science"},
        ),
        (
            "Cybersecurity Analyst",
            "Technical Skills\nNetwork Security, OWASP, Vulnerability Assessment, SIEM, Incident Response, Linux, Cryptography",
            {"Cybersecurity", "Networking"},
        ),
        (
            "Cloud / DevOps / SRE",
            "Technical Skills\nAWS, Kubernetes, Docker, Terraform, CI/CD, GitHub Actions, Linux, Monitoring, Python",
            {"DevOps", "Cloud Computing"},
        ),
        (
            "Mobile Developer",
            "Technical Skills\nFlutter, Dart, Kotlin, Swift, React Native, REST APIs, Git, Firebase",
            {"Software Development", "Frontend Development"},
        ),
        (
            "QA / SDET Engineer",
            "Technical Skills\nPlaywright, Selenium, Pytest, API Testing, Postman, Integration Testing, CI/CD, Python, Git",
            {"Software Testing and QA", "Software Development"},
        ),
    ]

    for label, text, expected_cats in profiles:
        extraction = extract_resume_profile(text, vocab)
        assert extraction.skills, f"No skills extracted for {label}"
        recs = matcher.recommend(resume_text=text, extraction=extraction, top_k=5)
        assert len(recs) == 5, f"Insufficient recommendations for {label}"

        top_cats = {r.category_name for r in recs[:3]}
        assert top_cats & expected_cats, (
            f"{label}: expected any of {expected_cats} in top 3 categories, got {[(r.title, r.category_name, r.overall_match_score) for r in recs[:3]]}"
        )

        top = recs[0]
        assert top.matched_skills, f"{label}: expected matched skills on top recommendation"
        breakdown = top.explanation["score_breakdown"]
        reconstructed = (
            float(breakdown["essential_component"])
            + float(breakdown["optional_component"])
            + float(breakdown["tfidf_component"])
        )
        assert abs(reconstructed - top.overall_match_score) <= 0.15

        roadmap = generate_roadmap_plan(target_gap=top, skill_metadata=skill_meta)
        assert roadmap.occupation_id == top.occupation_id
        assert roadmap.total_hours >= 0
