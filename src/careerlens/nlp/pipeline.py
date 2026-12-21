"""End-to-end resume upload, parsing, extraction, matching, and persistence pipeline."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from careerlens.db.connection import (
    DbContext,
    DbTarget,
    is_postgres_target,
    transaction,
)
from careerlens.nlp.matcher import CareerMatcher, OccupationRecommendation
from careerlens.nlp.resume_parser import ParsedResumeResult, parse_resume_bytes
from careerlens.nlp.skill_extractor import (
    ResumeExtractionResult,
    SkillMatchRule,
    extract_resume_profile,
    load_active_skill_vocabulary,
)
from careerlens.security.audit import record_audit_event, utc_now_iso
from careerlens.security.auth import AuthenticatedUser, require_owner_or_admin
from careerlens.security.upload_guard import save_validated_upload, validate_resume_upload
from careerlens.storage import build_resume_storage


class ResumeAnalysisPipelineResult(BaseModel):
    """Complete outcome of processing and storing a user's uploaded resume."""

    model_config = ConfigDict(frozen=True)

    resume_id: int
    original_filename: str
    stored_filename: str
    extraction_status: str
    word_count: int
    extractor_used: str
    parse_warnings: tuple[str, ...]
    error_message: str | None = None
    extraction: ResumeExtractionResult | None = None
    recommendations: tuple[OccupationRecommendation, ...] = ()


def process_and_store_resume(
    db_path: DbTarget,
    uploads_dir: Path | None,
    *,
    actor: AuthenticatedUser,
    filename: str,
    content: bytes,
    top_k: int = 15,
    matcher: CareerMatcher | None = None,
    vocabulary: tuple[SkillMatchRule, ...] | None = None,
    persist_file: bool = True,
) -> ResumeAnalysisPipelineResult:
    """Validate, store, parse, extract, match, and persist resume analysis atomically."""
    require_owner_or_admin(actor, actor.id, db_path=db_path, resource="resume_upload")

    validated = validate_resume_upload(filename, content, user_id=actor.id)
    parsed: ParsedResumeResult = parse_resume_bytes(
        validated.raw_bytes,
        file_ext=validated.file_ext,
    )

    storage_backend = (
        build_resume_storage(
            db_path if is_postgres_target(db_path) or not isinstance(db_path, Path) else None,
            uploads_dir=uploads_dir,
        )
        if persist_file
        else None
    )
    storage_bucket: str | None = None
    storage_object_key: str | None = None
    if persist_file:
        if storage_backend is not None:
            storage_backend.store_resume_bytes(
                validated.stored_filename,
                validated.raw_bytes,
                validated.mime_type,
            )
            storage_bucket = getattr(storage_backend, "bucket_name", None)
            storage_object_key = validated.stored_filename
        elif uploads_dir is not None:
            save_validated_upload(validated, uploads_dir)
            storage_bucket = "local"
            storage_object_key = validated.stored_filename

    now_iso = utc_now_iso()
    warnings_list = list(parsed.warnings)
    if parsed.error_message:
        warnings_list.append(parsed.error_message)

    extraction: ResumeExtractionResult | None = None
    recommendations: tuple[OccupationRecommendation, ...] = ()

    if parsed.extraction_status == "success":
        active_vocab = (
            vocabulary if vocabulary is not None else load_active_skill_vocabulary(db_path)
        )
        extraction = extract_resume_profile(parsed.extracted_text, active_vocab)
        active_matcher = matcher or CareerMatcher.from_database(db_path)
        recommendations = active_matcher.recommend(
            resume_text=parsed.extracted_text,
            extraction=extraction,
            top_k=top_k,
        )

    try:
        with transaction(
            db_path,
            context=DbContext(user_id=actor.id, role=actor.role),
        ) as conn:
            r_row = conn.execute(
                """
                INSERT INTO resumes (
                    user_id, original_filename, stored_filename, storage_bucket,
                    storage_object_key, file_ext, mime_type, file_size_bytes,
                    sha256_hash, extracted_text, word_count, extraction_status,
                    extraction_warnings_json, uploaded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id;
                """,
                (
                    actor.id,
                    validated.original_filename,
                    validated.stored_filename,
                    storage_bucket,
                    storage_object_key,
                    validated.file_ext,
                    validated.mime_type,
                    validated.file_size_bytes,
                    validated.sha256_hash,
                    parsed.extracted_text if parsed.extraction_status == "success" else None,
                    parsed.word_count,
                    parsed.extraction_status,
                    json.dumps(warnings_list, ensure_ascii=False),
                    now_iso,
                ),
            ).fetchone()
            assert r_row is not None
            resume_id = int(r_row["id"])

            if extraction is not None:
                conn.execute(
                    """
                    INSERT INTO resume_extractions (
                        resume_id, user_id, extracted_skills_json, experience_years_min,
                        experience_years_max, experience_snippets_json, education_json,
                        overall_confidence, extractor_version, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        resume_id,
                        actor.id,
                        json.dumps([s.model_dump() for s in extraction.skills], ensure_ascii=False),
                        extraction.experience.years_min,
                        extraction.experience.years_max,
                        json.dumps(list(extraction.experience.snippets), ensure_ascii=False),
                        json.dumps(
                            [e.model_dump() for e in extraction.education],
                            ensure_ascii=False,
                        ),
                        extraction.overall_confidence,
                        extraction.extractor_version,
                        now_iso,
                    ),
                )

            if recommendations:
                conn.executemany(
                    """
                    INSERT INTO career_recommendations (
                        resume_id, user_id, occupation_id, tfidf_similarity,
                        essential_coverage, optional_coverage, overall_match_score,
                        matched_skills_json, missing_essential_skills_json,
                        missing_optional_skills_json, explanation_json, model_version, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    [
                        (
                            resume_id,
                            actor.id,
                            rec.occupation_id,
                            rec.tfidf_similarity,
                            rec.essential_coverage,
                            rec.optional_coverage,
                            rec.overall_match_score,
                            json.dumps(list(rec.matched_skills), ensure_ascii=False),
                            json.dumps(list(rec.missing_essential_skills), ensure_ascii=False),
                            json.dumps(list(rec.missing_optional_skills), ensure_ascii=False),
                            json.dumps(rec.explanation, ensure_ascii=False),
                            rec.model_version,
                            now_iso,
                        )
                        for rec in recommendations
                    ],
                )

            record_audit_event(
                conn,
                user_id=actor.id,
                actor_username=actor.username,
                action="resume_analyze" if parsed.extraction_status == "success" else "resume_upload",
                resource_type="resume",
                resource_id=str(resume_id),
                status="success",
                details={
                    "extraction_status": parsed.extraction_status,
                    "word_count": parsed.word_count,
                    "skills_count": len(extraction.skills) if extraction else 0,
                    "recommendations_count": len(recommendations),
                },
            )
    except Exception:
        if persist_file and storage_backend is not None:
            try:
                storage_backend.delete_resume_object(validated.stored_filename)
            except Exception as cleanup_exc:
                logging.getLogger(__name__).warning(
                    "Compensating resume blob cleanup failed (%s) for key=%s",
                    type(cleanup_exc).__name__,
                    validated.stored_filename,
                )
                try:
                    record_audit_event(
                        db_path,
                        user_id=actor.id,
                        actor_username=actor.username,
                        action="resume_blob_delete_failed",
                        resource_type="resume_storage",
                        resource_id=validated.stored_filename,
                        status="failure",
                        details={
                            "storage_bucket": storage_bucket or "unknown",
                            "storage_object_key": validated.stored_filename,
                            "stored_filename": validated.stored_filename,
                            "phase": "upload_rollback",
                            "error": type(cleanup_exc).__name__,
                        },
                        context=DbContext(user_id=actor.id, role=actor.role),
                    )
                except Exception as audit_exc:
                    logging.getLogger(__name__).debug(
                        "Rollback orphan audit record skipped (%s)",
                        type(audit_exc).__name__,
                    )
        raise

    return ResumeAnalysisPipelineResult(
        resume_id=resume_id,
        original_filename=validated.original_filename,
        stored_filename=validated.stored_filename,
        extraction_status=parsed.extraction_status,
        word_count=parsed.word_count,
        extractor_used=parsed.extractor_used,
        parse_warnings=tuple(warnings_list),
        error_message=parsed.error_message,
        extraction=extraction,
        recommendations=recommendations,
    )


def recalculate_recommendations_for_resume(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    resume_id: int,
    top_k: int = 15,
    matcher: CareerMatcher | None = None,
    vocabulary: tuple[SkillMatchRule, ...] | None = None,
) -> tuple[OccupationRecommendation, ...]:
    """Re-score and persist career recommendations after user skill confirmation."""
    from careerlens.db.repositories import (
        get_resume_extraction,
        get_resume_text,
    )
    from careerlens.nlp.skill_extractor import (
        ExtractedEducation,
        ExtractedExperience,
        ExtractedSkill,
        extract_certifications_and_projects,
        extract_contact_signals,
        extract_experience,
        extract_structured_projects,
        segment_resume_lines,
    )

    ext = get_resume_extraction(db_path, actor=actor, resume_id=resume_id)
    if ext is None:
        return ()

    owner_id = int(ext["user_id"])
    require_owner_or_admin(actor, owner_id, db_path=db_path, resource=f"resume:{resume_id}")
    resume_text = get_resume_text(db_path, actor=actor, resume_id=resume_id) or ""

    active_vocab = (
        vocabulary if vocabulary is not None else load_active_skill_vocabulary(db_path)
    )
    vocab_by_label: dict[str, SkillMatchRule] = {}
    for rule in active_vocab:
        vocab_by_label.setdefault(rule.canonical_label.casefold(), rule)
        vocab_by_label.setdefault(rule.display_name.casefold(), rule)

    rebuilt_skills: list[ExtractedSkill] = []
    for raw in ext.get("extracted_skills", []):
        canon = str(raw.get("canonical_label") or "").strip()
        disp = str(raw.get("display_name") or canon).strip()
        rule = vocab_by_label.get(canon.casefold()) or vocab_by_label.get(disp.casefold())
        item_dict = dict(raw)
        if rule is not None and (
            not item_dict.get("skill_code")
            or str(item_dict.get("skill_code")).startswith("user:")
        ):
            item_dict["skill_code"] = rule.skill_code
            item_dict["canonical_label"] = rule.canonical_label
            item_dict["skill_type"] = rule.skill_type
        rebuilt_skills.append(ExtractedSkill.model_validate(item_dict))

    tagged = segment_resume_lines(resume_text) if resume_text.strip() else []
    sections_detected = tuple(dict.fromkeys(sec for sec, _ in tagged))
    certs, projects = extract_certifications_and_projects(tagged) if tagged else ((), ())
    structured_projs = extract_structured_projects(tagged) if tagged else ()
    exp = extract_experience(tagged) if tagged else ExtractedExperience(
        years_min=ext.get("experience_years_min"),
        years_max=ext.get("experience_years_max"),
        snippets=tuple(str(s) for s in ext.get("experience_snippets", [])),
        confidence=str(ext.get("overall_confidence") or "none"),  # type: ignore[arg-type]
    )
    education = tuple(ExtractedEducation.model_validate(ed) for ed in ext.get("education", []))
    conf = str(ext.get("overall_confidence") or "medium")
    if conf not in {"high", "medium", "low", "none"}:
        conf = "medium"

    extraction_model = ResumeExtractionResult(
        skills=tuple(rebuilt_skills),
        experience=exp,
        education=education,
        overall_confidence=conf,  # type: ignore[arg-type]
        sections_detected=sections_detected,
        certifications=certs,
        projects=projects,
        structured_projects=structured_projs,
        contact_signals=extract_contact_signals(resume_text) if resume_text.strip() else None,
        extractor_version=str(ext.get("extractor_version") or "careerlens-extractor-v1.0"),
    )

    active_matcher = matcher or CareerMatcher.from_database(db_path)
    recommendations = active_matcher.recommend(
        resume_text=resume_text,
        extraction=extraction_model,
        top_k=top_k,
    )

    now_iso = utc_now_iso()
    with transaction(
        db_path,
        context=DbContext(user_id=actor.id, role=actor.role),
    ) as conn:
        conn.execute("DELETE FROM career_recommendations WHERE resume_id = ?;", (int(resume_id),))
        if recommendations:
            conn.executemany(
                """
                INSERT INTO career_recommendations (
                    resume_id, user_id, occupation_id, tfidf_similarity,
                    essential_coverage, optional_coverage, overall_match_score,
                    matched_skills_json, missing_essential_skills_json,
                    missing_optional_skills_json, explanation_json, model_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                [
                    (
                        int(resume_id),
                        owner_id,
                        rec.occupation_id,
                        rec.tfidf_similarity,
                        rec.essential_coverage,
                        rec.optional_coverage,
                        rec.overall_match_score,
                        json.dumps(list(rec.matched_skills), ensure_ascii=False),
                        json.dumps(list(rec.missing_essential_skills), ensure_ascii=False),
                        json.dumps(list(rec.missing_optional_skills), ensure_ascii=False),
                        json.dumps(rec.explanation, ensure_ascii=False),
                        rec.model_version,
                        now_iso,
                    )
                    for rec in recommendations
                ],
            )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="career_recommendations_recalculate",
            resource_type="resume",
            resource_id=str(resume_id),
            status="success",
            details={
                "skills_count": len(rebuilt_skills),
                "recommendations_count": len(recommendations),
            },
        )

    return recommendations
