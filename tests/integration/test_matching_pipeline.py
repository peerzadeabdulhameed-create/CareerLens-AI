"""Integration and benchmark tests for TF-IDF matcher, explainability, and resume pipeline."""

from __future__ import annotations

import io
from pathlib import Path

from pypdf import PdfWriter

from careerlens.db.connection import get_connection
from careerlens.db.repositories import list_user_recommendations, list_user_resumes
from careerlens.db.schema import init_database
from careerlens.nlp.matcher import (
    MODEL_VERSION,
    SCORE_DISCLAIMER,
    CareerMatcher,
    OccupationProfile,
    SkillRef,
)
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.nlp.skill_extractor import (
    ExtractedSkill,
    ResumeExtractionResult,
    build_skill_vocabulary_from_records,
    extract_resume_profile,
    load_active_skill_vocabulary,
)
from careerlens.security.auth import register_user


def _build_pdf_with_text(lines: list[str]) -> bytes:
    ops = []
    y = 750
    for line in lines:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"BT /F1 12 Tf 50 {y} Td ({safe}) Tj ET")
        y -= 18
    stream = "\n".join(ops).encode("latin-1")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream\nendobj\n"
        ),
    ]
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offs = [0]
    for obj in objs:
        offs.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offs[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
        .encode("ascii")
    )
    return buf.getvalue()


def _copy_active_taxonomy_to_temp_db(source_db: Path, target_db: Path) -> None:
    """Copy active DB snapshot or seed from shipped taxonomy JSON on a clean clone."""
    import sqlite3

    if source_db.is_file():
        src = sqlite3.connect(f"{source_db.resolve().as_uri()}?mode=ro", uri=True)
        dst = sqlite3.connect(target_db.resolve())
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
            src.close()
        return

    from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded

    processed_dir = source_db.resolve().parents[1] / "data" / "processed"
    init_database(target_db)
    res = ensure_active_dataset_loaded(
        target_db,
        processed_dir=processed_dir,
        actor_username="test_seed",
    )
    if res is None:
        from careerlens.data_pipeline.esco_loader import load_and_validate_esco_snapshot
        from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle

        raw_path = source_db.resolve().parents[1] / "data" / "raw" / "esco_v1_2_1_ict_raw.json"
        bundle = load_and_validate_esco_snapshot(raw_path, strict_mode=False)
        staged = stage_dataset_bundle(target_db, bundle, actor_username="test_seed")
        activate_dataset_version(target_db, staged.dataset_version_id, actor_username="test_seed")


def test_matcher_scoring_separation_and_explainability() -> None:
    """Matcher separates essential vs optional gaps, explains math, and avoids hiring claims."""
    profiles = (
        OccupationProfile(
            occupation_id=1,
            occupation_code="occ:py",
            isco_group="2512",
            nco_2015_code="2512",
            title="Python Developer",
            category_name="Python Development",
            description="Builds REST APIs and backend services in Python and SQL.",
            source_attribution="ESCO v1.2.1",
            essential_skills=(
                SkillRef(skill_code="sk:py", preferred_label="Python", skill_type="knowledge"),
                SkillRef(skill_code="sk:sql", preferred_label="SQL", skill_type="knowledge"),
            ),
            optional_skills=(
                SkillRef(
                    skill_code="sk:docker", preferred_label="Docker", skill_type="skill/competence"
                ),
            ),
        ),
        OccupationProfile(
            occupation_id=2,
            occupation_code="occ:ui",
            isco_group="2513",
            nco_2015_code="2513",
            title="UI Designer",
            category_name="UI/UX Design",
            description="Creates wireframes and user interface prototypes.",
            source_attribution="ESCO v1.2.1",
            essential_skills=(
                SkillRef(skill_code="sk:figma", preferred_label="Figma", skill_type="tool_tech"),
            ),
            optional_skills=(),
        ),
    )

    matcher = CareerMatcher(profiles)
    extraction = ResumeExtractionResult(
        skills=(
            ExtractedSkill(
                skill_code="sk:py",
                canonical_label="Python",
                display_name="Python",
                skill_type="knowledge",
                match_type="exact",
                confidence="high",
                section="skills",
                evidence_snippet="Skills: Python, Docker",
            ),
            ExtractedSkill(
                skill_code="sk:docker",
                canonical_label="Docker",
                display_name="Docker",
                skill_type="skill/competence",
                match_type="exact",
                confidence="high",
                section="skills",
                evidence_snippet="Skills: Python, Docker",
            ),
        ),
        experience={"confidence": "none"},
        education=(),
        overall_confidence="medium",
    )

    recs = matcher.recommend(
        resume_text="Technical Skills: Python, Docker. Backend API developer.",
        extraction=extraction,
        top_k=5,
    )
    assert len(recs) == 2
    top = recs[0]
    assert top.title == "Python Developer"
    assert top.model_version == MODEL_VERSION
    assert top.essential_coverage == 0.5  # 1/2 essential matched (Python)
    assert top.optional_coverage == 1.0  # 1/1 optional matched (Docker)
    assert top.matched_skills == ("Python", "Docker")
    assert top.missing_essential_skills == ("SQL",)
    assert top.missing_optional_skills == ()
    assert top.explanation["disclaimer"] == SCORE_DISCLAIMER
    assert "hiring probability" in SCORE_DISCLAIMER.lower()
    expected_score = round(
        100.0 * (0.55 * 0.5 + 0.20 * 1.0 + 0.25 * top.tfidf_similarity), 2
    )
    assert abs(top.overall_match_score - expected_score) <= 0.05

    # Category filter & direct skill-gap target lookup
    ui_only = matcher.recommend(
        resume_text="Python developer",
        extraction=extraction,
        category_filter="UI/UX Design",
    )
    assert len(ui_only) == 1
    assert ui_only[0].title == "UI Designer"

    gap = matcher.analyze_skill_gap(
        occupation_id=2, resume_text="Python developer", extraction=extraction
    )
    assert gap is not None
    assert gap.missing_essential_skills == ("Figma",)
    assert (
        matcher.analyze_skill_gap(occupation_id=999, resume_text="x", extraction=extraction)
        is None
    )

    # Empty text returns no recommendations
    assert matcher.recommend(resume_text="   ", extraction=extraction) == ()


def test_live_esco_taxonomy_benchmark_across_five_india_it_personas(tmp_path: Path) -> None:
    """Verify Top-3/Top-5 recommendation relevance on 5 Indian IT profiles vs active IT roles."""
    project_root = Path(__file__).resolve().parents[2]
    source_db = project_root / "data" / "careerlens.db"
    if source_db.is_file():
        db_path = source_db
    else:
        db_path = tmp_path / "bench_taxonomy.db"
        _copy_active_taxonomy_to_temp_db(source_db, db_path)
    assert db_path.is_file()

    vocab = load_active_skill_vocabulary(db_path)
    matcher = CareerMatcher.from_database(db_path)
    assert len(matcher.profiles) >= 144

    personas = [
        (
            "Python Backend",
            "Technical Skills: Python, Django, FastAPI, SQL, Git, Docker, REST API, Linux\n"
            "Experience: 2 years Backend Software Developer building Python web APIs.",
            {"Python Development", "Backend Development", "Software Development"},
        ),
        (
            "ML Engineer",
            "Technical Skills: Python, Machine Learning, Deep Learning, NLP, TensorFlow, SQL\n"
            "Experience: 2 years Machine Learning Engineer developing predictive models.",
            {"Machine Learning", "Artificial Intelligence", "Data Science"},
        ),
        (
            "Cloud DevOps",
            "Technical Skills: AWS, Docker, Kubernetes, Terraform, Linux, CI/CD, Git\n"
            "Experience: 3 years Cloud Engineer managing cloud infrastructure and deployment.",
            {"Cloud Computing", "DevOps"},
        ),
        (
            "Cybersecurity",
            "Technical Skills: Cybersecurity, Penetration Testing, Ethical Hacking, OWASP, Nmap\n"
            "Experience: 2 years Cybersecurity Analyst conducting vulnerability assessments.",
            {"Cybersecurity"},
        ),
        (
            "UI/UX Designer",
            "Technical Skills: UI/UX Design, Figma, Wireframing, Prototyping, HTML, CSS\n"
            "Experience: 2 years User Interface Designer creating interactive prototypes.",
            {"UI/UX Design", "Frontend Development", "Web Development"},
        ),
    ]

    for label, text, expected_categories in personas:
        extraction = extract_resume_profile(text, vocab)
        recs = matcher.recommend(resume_text=text, extraction=extraction, top_k=5)
        assert len(recs) == 5, f"No recommendations returned for {label}"
        top3_categories = {r.category_name for r in recs[:3]}
        assert top3_categories & expected_categories, (
            f"Persona {label} expected one of {expected_categories} in Top-3, "
            f"got {[(r.title, r.category_name, r.overall_match_score) for r in recs[:5]]}"
        )


def test_end_to_end_resume_pipeline_persistence_and_scanned_pdf_handling(tmp_path: Path) -> None:
    """Full pipeline persists PDF/TXT analyses cleanly and rejects faking scanned PDFs."""
    project_root = Path(__file__).resolve().parents[2]
    source_db = project_root / "data" / "careerlens.db"
    db_path = tmp_path / "pipeline.db"
    uploads_dir = tmp_path / "uploads"
    _copy_active_taxonomy_to_temp_db(source_db, db_path)
    init_database(db_path)  # Ensure clean schema check

    user = register_user(
        db_path,
        username="kavya_dev",
        email="kavya@example.com",
        full_name="Kavya Menon",
        password="KavyaPass1",
    )
    matcher = CareerMatcher.from_database(db_path)

    # 1. Valid PDF resume end-to-end
    pdf_bytes = _build_pdf_with_text(
        [
            "Kavya Menon - Python Backend Developer in Bengaluru",
            "Technical Skills: Python, Django, PostgreSQL, SQL, Docker, Git, REST API",
            "Experience: 2.5 years Software Developer",
            "Education: B.Tech Computer Science 2022",
        ]
    )
    pdf_result = process_and_store_resume(
        db_path,
        uploads_dir,
        actor=user,
        filename="kavya_resume.pdf",
        content=pdf_bytes,
        top_k=10,
        matcher=matcher,
    )
    assert pdf_result.extraction_status == "success"
    assert pdf_result.extraction is not None
    assert pdf_result.extraction.overall_confidence == "high"
    assert len(pdf_result.recommendations) == 10
    assert (uploads_dir / pdf_result.stored_filename).is_file()

    stored_resumes = list_user_resumes(db_path, actor=user, target_user_id=user.id)
    assert len(stored_resumes) == 1
    stored_recs = list_user_recommendations(db_path, actor=user, resume_id=pdf_result.resume_id)
    assert len(stored_recs) == 10
    assert (
        stored_recs[0]["overall_match_score"]
        == pdf_result.recommendations[0].overall_match_score
    )

    # 2. Blank/scanned PDF must store warning status with ZERO fabricated extractions/recs
    blank_writer = PdfWriter()
    blank_writer.add_blank_page(612, 792)
    blank_buf = io.BytesIO()
    blank_writer.write(blank_buf)

    scanned_result = process_and_store_resume(
        db_path,
        uploads_dir,
        actor=user,
        filename="scanned.pdf",
        content=blank_buf.getvalue(),
        matcher=matcher,
    )
    assert scanned_result.extraction_status == "empty_or_scanned"
    assert scanned_result.extraction is None
    assert scanned_result.recommendations == ()

    conn = get_connection(db_path, read_only=True)
    try:
        ext_count = conn.execute(
            "SELECT COUNT(*) FROM resume_extractions WHERE resume_id = ?;",
            (scanned_result.resume_id,),
        ).fetchone()[0]
        rec_count = conn.execute(
            "SELECT COUNT(*) FROM career_recommendations WHERE resume_id = ?;",
            (scanned_result.resume_id,),
        ).fetchone()[0]
        assert ext_count == 0
        assert rec_count == 0
    finally:
        conn.close()

    # Keep build_skill_vocabulary_from_records imported/exercised cleanly
    assert len(build_skill_vocabulary_from_records([])) == 0
