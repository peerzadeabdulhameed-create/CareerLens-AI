"""Comprehensive unit and integration tests for Resume & Skills Intelligence upgrade."""

from __future__ import annotations

import sys
from pathlib import Path

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import (
    list_user_recommendations,
    list_user_resumes,
    update_resume_extracted_skills,
)
from careerlens.db.schema import init_database
from careerlens.nlp.intelligence import (
    analyze_resume_improvements,
    compare_resume_against_job_description,
    generate_ai_resume_rewrite,
)
from careerlens.nlp.matcher import CareerMatcher
from careerlens.nlp.pipeline import (
    process_and_store_resume,
    recalculate_recommendations_for_resume,
)
from careerlens.nlp.resume_parser import count_words, parse_resume_bytes
from careerlens.nlp.skill_extractor import (
    SkillMatchRule,
    _compile_term_pattern,
    classify_resume_skill_category,
    extract_resume_profile,
)
from careerlens.security.auth import register_user


def _build_two_column_pdf(left_lines: list[str], right_lines: list[str]) -> bytes:
    """Build a minimal valid 1-page two-column PDF using standard Helvetica type1 font."""
    stream_ops: list[str] = ["BT", "/F1 11 Tf"]
    y = 740
    for ln in left_lines:
        esc_ln = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream_ops.append(f"1 0 0 1 48 {y} Tm ({esc_ln}) Tj")
        y -= 18
    y = 740
    for ln in right_lines:
        esc_ln = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream_ops.append(f"1 0 0 1 340 {y} Tm ({esc_ln}) Tj")
        y -= 18
    stream_ops.append("ET")
    content = "\n".join(stream_ops).encode("latin-1")

    objs: list[bytes] = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(content)} >>\nstream\n".encode("latin-1")
        + content
        + b"\nendstream\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "latin-1"
        )
    )
    return bytes(out)


def _make_rule(code: str, canon: str, disp: str, stype: str, term: str) -> SkillMatchRule:
    return SkillMatchRule(
        skill_code=code,
        canonical_label=canon,
        display_name=disp,
        skill_type=stype,
        match_type="exact",
        pattern=_compile_term_pattern(term, case_sensitive=False),
        case_sensitive=False,
    )


def _sample_vocab() -> tuple[SkillMatchRule, ...]:
    return (
        _make_rule("sk-py", "Python", "Python", "tool_tech", "python"),
        _make_rule(
            "sk-prog", "computer programming", "Computer Programming",
            "skill/competence", "computer programming",
        ),
        _make_rule("sk-pg", "PostgreSQL", "PostgreSQL", "tool_tech", "postgresql"),
        _make_rule(
            "sk-dbms", "database management systems", "Database Management Systems",
            "knowledge", "database management systems",
        ),
        _make_rule("sk-react", "React", "React", "tool_tech", "react"),
        _make_rule("sk-docker", "Docker", "Docker", "tool_tech", "docker"),
        _make_rule(
            "sk-ml", "machine learning", "Machine Learning", "knowledge", "machine learning"
        ),
        _make_rule("sk-git", "Git", "Git", "tool_tech", "git"),
    )


def test_word_count_consistency_and_multicolumn_pdf_ordering() -> None:
    """Word count uses one canonical counter and multi-column PDF reads left then right column."""
    left_col = [
        "EDUCATION",
        "B.Tech Computer Science 2021 - 2025",
        "CGPA 8.7",
        "SKILLS",
        "Python, PostgreSQL, Git",
    ]
    right_col = [
        "ACADEMIC PROJECTS",
        "Smart Campus Tracker | Python",
        "- Built FastAPI backend with 12 tests",
        "CERTIFICATIONS",
        "AWS Cloud Practitioner | NPTEL Python",
    ]
    pdf_bytes = _build_two_column_pdf(left_col, right_col)
    parsed = parse_resume_bytes(pdf_bytes, file_ext="pdf")
    assert parsed.extraction_status == "success"
    assert parsed.word_count == count_words(parsed.extracted_text)

    # Multi-column reconstruction places EDUCATION before ACADEMIC PROJECTS without garbling lines
    edu_pos = parsed.extracted_text.find("EDUCATION")
    proj_pos = parsed.extracted_text.find("ACADEMIC PROJECTS")
    assert 0 <= edu_pos < proj_pos

    ext = extract_resume_profile(parsed.extracted_text, _sample_vocab())
    report = analyze_resume_improvements(resume_text=parsed.extracted_text, extraction=ext)
    assert report.word_count == parsed.word_count
    assert "Education" not in report.missing_sections
    assert "Skills" not in report.missing_sections
    assert "Projects" not in report.missing_sections


def test_experience_separation_overlap_cert_splitting_and_projects() -> None:
    """College/project/internship dates never inflate full-time years; certs split cleanly."""
    fresher_resume = """
    Riya Sharma
    riya@example.in | github.com/riyasharma

    ## Career Objective
    Final-year CSE student passionate about Python backend and data workflows.

    ## Education
    B.Tech in Computer Science & Engineering, ABC Institute, 2021 - 2025

    ## Internships
    Software Engineering Intern, FinTech Labs (May 2024 - Jul 2024)
    - Built REST APIs in Python and PostgreSQL.

    ## Academic & Personal Projects
    Career Analytics Engine | Python, React (Jan 2024 - Apr 2024)
    - Processed 5,000 rows of placement records and improved query latency by 35%.
    TaskFlow Board | Docker, Git
    - Built containerized Kanban board with 18 automated tests.

    ## Training & Certifications
    AWS Certified Cloud Practitioner | NPTEL Programming in Python · Coursera SQL
    """
    ext = extract_resume_profile(fresher_resume, _sample_vocab())
    assert ext.experience.full_time_months == 0
    assert (ext.experience.internship_months or 0) == 2
    assert len(ext.certifications) == 3
    assert any("AWS" in c for c in ext.certifications)
    assert any("NPTEL" in c for c in ext.certifications)
    assert any("Coursera" in c for c in ext.certifications)
    assert len(ext.structured_projects) >= 2
    assert ext.structured_projects[0].has_metrics is True
    assert ext.contact_signals is not None
    assert ext.contact_signals.has_email is True
    assert ext.contact_signals.has_github is True

    # Fresher checklist marks full-time experience Optional rather than penalizing students
    report = analyze_resume_improvements(
        resume_text=fresher_resume,
        extraction=ext,
        experience_level="fresher",
    )
    exp_chk = next(c for c in report.checklist if c.key == "chk_experience")
    assert exp_chk.status in {"Complete", "Optional"}
    assert "Experience" not in report.missing_sections

    # Now test overlapping full-time work history merges intervals properly
    overlap_resume = """
    ## Experience
    Backend Engineer, AlphaCorp (Jan 2022 - Jan 2024)
    Part-time API Consultant, BetaSoft (Jun 2023 - Jun 2024)
    """
    overlap_ext = extract_resume_profile(overlap_resume, _sample_vocab())
    # Jan 2022 (24265) to Jun 2024 (24294) = 29 months -> ~2.4 yrs (never 24 + 12 = 36!)
    assert overlap_ext.experience.full_time_months is not None
    assert overlap_ext.experience.full_time_months < 32
    assert (overlap_ext.experience.years_max or 0.0) <= 2.6


def test_skill_hierarchy_and_student_categories_and_rebuild(tmp_path: Path) -> None:
    """Computer programming is satisfied when Python is detected; rebuild keeps sections."""
    assert classify_resume_skill_category("Python", "Python") == "Programming Languages"
    assert classify_resume_skill_category("PostgreSQL", "PostgreSQL") == "Databases"
    assert classify_resume_skill_category("React", "React") == "Frontend Development"
    assert classify_resume_skill_category("Docker", "Docker") == "Cloud and DevOps"
    assert classify_resume_skill_category("Machine Learning", "machine learning") == (
        "AI and Machine Learning"
    )

    db_path = tmp_path / "hier.db"
    init_database(db_path)
    bundle = validate_and_deduplicate_bundle(
        dataset_name="Hierarchy Test",
        source_name="ESCO",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1-hier",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-swe",
                "isco_group": "2512",
                "nco_2015_code": "2512.0101",
                "title": "Software Developer",
                "alt_labels": ["Python Engineer"],
                "description": "Computer programming with Python and database management systems.",
                "category_name": "Software Development",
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
                "description": "Python",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-prog",
                "preferred_label": "computer programming",
                "alt_labels": [],
                "skill_type": "skill/competence",
                "reuse_level": "sector-specific",
                "description": "Computer programming",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-pg",
                "preferred_label": "PostgreSQL",
                "alt_labels": [],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "PostgreSQL",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-dbms",
                "preferred_label": "database management systems",
                "alt_labels": [],
                "skill_type": "knowledge",
                "reuse_level": "sector-specific",
                "description": "DBMS",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-swe", "skill_code": "sk-prog", "relation_type": "essential"},
            {"occupation_code": "occ-swe", "skill_code": "sk-dbms", "relation_type": "essential"},
            {"occupation_code": "occ-swe", "skill_code": "sk-py", "relation_type": "optional"},
        ],
        strict_mode=True,
    )
    ing = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, ing.dataset_version_id)

    resume_txt = "Skills: Python, PostgreSQL\nEducation: B.Tech CS 2024\nProjects: API Builder"
    ext = extract_resume_profile(resume_txt, _sample_vocab())
    matcher = CareerMatcher.from_database(db_path)
    recs = matcher.recommend(resume_text=resume_txt, extraction=ext, top_k=5)
    assert recs
    assert "computer programming" not in [s.lower() for s in recs[0].missing_essential_skills]
    assert "database management systems" not in [
        s.lower() for s in recs[0].missing_essential_skills
    ]

    # _rebuild_extraction_model with resume_text restores sections and projects accurately
    project_root = str(Path(__file__).resolve().parents[2])
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    from views.recommendations_view import _rebuild_extraction_model

    rebuilt = _rebuild_extraction_model(
        {
            "extracted_skills": [s.model_dump() for s in ext.skills],
            "education": [e.model_dump() for e in ext.education],
            "overall_confidence": ext.overall_confidence,
            "experience_years_min": ext.experience.years_min,
            "experience_years_max": ext.experience.years_max,
            "experience_snippets": list(ext.experience.snippets),
        },
        resume_text=resume_txt,
    )
    assert "skills" in rebuilt.sections_detected
    assert "education" in rebuilt.sections_detected
    assert "projects" in rebuilt.sections_detected


def test_skill_confirmation_recalculates_recs_jd_check_and_ai_fallback(tmp_path: Path) -> None:
    """Confirming added skills updates SQLite recommendations; JD check stays separate."""
    db_path = tmp_path / "confirm.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    init_database(db_path)
    bundle = validate_and_deduplicate_bundle(
        dataset_name="Confirm Test",
        source_name="ESCO",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1-conf",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py",
                "isco_group": "2512",
                "nco_2015_code": "2512.0101",
                "title": "Python Backend Developer",
                "alt_labels": [],
                "description": "Python and PostgreSQL web APIs.",
                "category_name": "Python Development",
                "source_attribution": "ESCO",
            },
            {
                "occupation_code": "occ-react",
                "isco_group": "2513",
                "nco_2015_code": "2513.0101",
                "title": "Frontend React Developer",
                "alt_labels": [],
                "description": "Build SPA interfaces using React and Docker.",
                "category_name": "Web Development",
                "source_attribution": "ESCO",
            },
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "alt_labels": [],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-pg",
                "preferred_label": "PostgreSQL",
                "alt_labels": [],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "PostgreSQL",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-react",
                "preferred_label": "React",
                "alt_labels": [],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "React",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-py", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-pg", "relation_type": "essential"},
            {
                "occupation_code": "occ-react",
                "skill_code": "sk-react",
                "relation_type": "essential",
            },
        ],
        strict_mode=True,
    )
    ing = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, ing.dataset_version_id)
    user = register_user(
        db_path,
        username="dev.student",
        email="dev@example.in",
        full_name="Dev Student",
        password="DevPassword2026",
    )

    res = process_and_store_resume(
        db_path,
        uploads,
        actor=user,
        filename="dev.txt",
        content=(
            b"Dev Student\n"
            b"Education: B.Tech Computer Science & Engineering, 2021 - 2025\n"
            b"Skills: Python\n"
            b"Projects:\n"
            b"Campus Notes API - Built clean REST backend endpoints using Python."
        ),
    )
    assert res.extraction_status == "success"
    resumes = list_user_resumes(db_path, actor=user, target_user_id=user.id)
    assert resumes[0]["word_count"] == res.word_count

    # User confirms React on My Skills -> career recommendations recalculate cleanly
    update_resume_extracted_skills(
        db_path,
        actor=user,
        resume_id=res.resume_id,
        confirmed_skills=[
            {"canonical_label": "React", "display_name": "React", "match_type": "user_confirmed"}
        ],
    )
    recalculated = recalculate_recommendations_for_resume(
        db_path,
        actor=user,
        resume_id=res.resume_id,
        vocabulary=_sample_vocab(),
    )
    assert recalculated[0].title == "Frontend React Developer"
    stored_recs = list_user_recommendations(
        db_path, actor=user, resume_id=res.resume_id
    )
    assert stored_recs[0]["occupation_title"] == "Frontend React Developer"

    # Secondary JD comparison reports matched & missing accurately without altering DB
    jd_report = compare_resume_against_job_description(
        resume_text="Skills: Python",
        extraction=res.extraction,
        job_description="Looking for Frontend Engineer with Python, React, and Docker.",
        vocabulary=_sample_vocab(),
    )
    assert "Python" in jd_report.matched_skills
    assert "React" in jd_report.missing_skills
    assert "Docker" in jd_report.missing_skills

    # Unconsented AI rewrite returns honest local pattern fallback without fabricating facts
    settings = load_settings(env_file=None)
    reply = generate_ai_resume_rewrite(
        settings=settings,
        consent_external_ai=False,
        snippet="Built a CRUD dashboard app.",
        target_role="Python Backend Developer",
        skills=["Python"],
    )
    assert "Local" in reply.provider_label
    assert "Built a CRUD dashboard app." in reply.reply_text
