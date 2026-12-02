"""Integration and unit tests for dataset validation, deduplication, and staged ingestion."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from careerlens.constants import IT_CATEGORY_NAMES
from careerlens.data_pipeline.esco_loader import load_and_validate_esco_snapshot
from careerlens.data_pipeline.ingestor import (
    DatasetIngestionError,
    activate_dataset_version,
    get_active_dataset_summary,
    list_dataset_versions,
    stage_dataset_bundle,
)
from careerlens.data_pipeline.validators import (
    DatasetValidationError,
    is_allowed_it_isco,
    validate_and_deduplicate_bundle,
)
from careerlens.db.connection import get_connection
from careerlens.db.schema import init_database


def test_isco_it_allowlist_rejects_unrelated_industries() -> None:
    """Only ICT ISCO groups (133x, 25xx, 35xx, 2166) pass validation."""
    assert is_allowed_it_isco("2512") is True
    assert is_allowed_it_isco("3512") is True
    assert is_allowed_it_isco("1330") is True
    assert is_allowed_it_isco("2166") is True
    assert is_allowed_it_isco("2211") is False  # Medical doctors
    assert is_allowed_it_isco("5223") is False  # Shop sales assistants
    assert is_allowed_it_isco("abc") is False


def test_validate_and_deduplicate_filters_non_it_and_duplicates() -> None:
    """Validator rejects non-IT categories/ISCO codes and removes duplicate/orphan rows."""
    raw_occs = [
        {
            "occupation_code": "occ-1",
            "isco_group": "2512",
            "nco_2015_code": "2512",
            "title": "Software Developer",
            "alt_labels": ["Application Developer", "application developer"],
            "description": "Builds software applications and services.",
            "category_name": "Software Development",
            "source_attribution": "ESCO v1.2.1 (CC BY 4.0)",
        },
        # Duplicate occupation (same code)
        {
            "occupation_code": "occ-1",
            "isco_group": "2512",
            "title": "Software Developer",
            "description": "Duplicate occupation row should be deduplicated.",
            "category_name": "Software Development",
            "source_attribution": "ESCO v1.2.1",
        },
        # Non-IT occupation (Medical doctor) -> must be rejected
        {
            "occupation_code": "occ-bad-isco",
            "isco_group": "2211",
            "title": "General Medical Practitioner",
            "description": "Provides medical diagnosis and treatment.",
            "category_name": "Software Development",
            "source_attribution": "Test",
        },
        # Invalid non-IT category -> must be rejected
        {
            "occupation_code": "occ-bad-cat",
            "isco_group": "2512",
            "title": "Hospital IT Clerk",
            "description": "Hospital administration unrelated category test.",
            "category_name": "Healthcare Services",
            "source_attribution": "Test",
        },
    ]
    raw_skills = [
        {
            "skill_code": "sk-1",
            "preferred_label": "Python",
            "alt_labels": ["Python 3"],
            "skill_type": "knowledge",
            "source_attribution": "ESCO v1.2.1",
        },
        # Duplicate preferred_label with different code -> merged & remapped
        {
            "skill_code": "sk-1-dup",
            "preferred_label": "python",
            "alt_labels": ["CPython"],
            "skill_type": "knowledge",
            "source_attribution": "ESCO v1.2.1",
        },
    ]
    raw_rels = [
        {"occupation_code": "occ-1", "skill_code": "sk-1", "relation_type": "optional"},
        # Duplicate pair with essential overrides optional
        {"occupation_code": "occ-1", "skill_code": "sk-1-dup", "relation_type": "essential"},
        # Orphan relation pointing to rejected occupation -> dropped
        {"occupation_code": "occ-bad-isco", "skill_code": "sk-1", "relation_type": "essential"},
    ]

    bundle = validate_and_deduplicate_bundle(
        dataset_name="Test IT Dataset",
        source_name="Test",
        source_url="https://esco.ec.europa.eu",
        license_name="CC BY 4.0",
        version_tag="v1.0",
        published_at="2026-01-01",
        raw_occupations=raw_occs,
        raw_skills=raw_skills,
        raw_relations=raw_rels,
        strict_mode=False,
    )

    assert bundle.summary.accepted_occupations == 1
    assert bundle.summary.duplicate_occupations_removed == 1
    assert bundle.summary.rejected_invalid_count == 2
    assert bundle.summary.accepted_skills == 1
    assert bundle.summary.duplicate_skills_removed == 1
    assert bundle.skills[0].alt_labels == ["Python 3", "CPython"]
    assert bundle.summary.accepted_relations == 1
    assert bundle.summary.duplicate_relations_removed == 1
    assert bundle.summary.orphan_relations_removed == 1
    assert bundle.relations[0].relation_type == "essential"

    with pytest.raises(DatasetValidationError):
        validate_and_deduplicate_bundle(
            dataset_name="Strict Fail",
            source_name="Test",
            source_url="https://esco.ec.europa.eu",
            license_name="CC BY 4.0",
            version_tag="v1.0",
            published_at=None,
            raw_occupations=raw_occs,
            raw_skills=raw_skills,
            raw_relations=raw_rels,
            strict_mode=True,
        )


def test_staged_ingestion_activation_and_archival_lifecycle(tmp_path: Path) -> None:
    """Staging keeps prior active dataset untouched until explicit activation archives old one."""
    db_path = tmp_path / "ingest.db"
    init_database(db_path)

    def _make_bundle(version_tag: str, occ_title: str) -> object:
        return validate_and_deduplicate_bundle(
            dataset_name="ESCO India IT",
            source_name="ESCO",
            source_url="https://esco.ec.europa.eu",
            license_name="CC BY 4.0",
            version_tag=version_tag,
            published_at="2025-12-01",
            raw_occupations=[
                {
                    "occupation_code": f"occ-{version_tag}",
                    "isco_group": "2512",
                    "nco_2015_code": "2512",
                    "title": occ_title,
                    "description": "Software engineering role in India IT sector.",
                    "category_name": "Software Development",
                    "source_attribution": "ESCO v1.2.1 (CC BY 4.0)",
                }
            ],
            raw_skills=[
                {
                    "skill_code": "sk-py",
                    "preferred_label": "Python",
                    "skill_type": "knowledge",
                    "source_attribution": "ESCO v1.2.1",
                }
            ],
            raw_relations=[
                {
                    "occupation_code": f"occ-{version_tag}",
                    "skill_code": "sk-py",
                    "relation_type": "essential",
                }
            ],
        )

    b1 = _make_bundle("v1", "Software Developer")
    res1 = stage_dataset_bundle(db_path, b1, actor_username="admin")
    assert res1.validation_status == "staged"
    assert get_active_dataset_summary(db_path) is None

    # Idempotent re-stage with identical checksum returns same ID
    res1_dup = stage_dataset_bundle(db_path, b1, actor_username="admin")
    assert res1_dup.already_existed is True
    assert res1_dup.dataset_version_id == res1.dataset_version_id

    activate_dataset_version(db_path, res1.dataset_version_id, actor_username="admin")
    active1 = get_active_dataset_summary(db_path)
    assert active1 is not None
    assert active1["version_tag"] == "v1"
    assert active1["occupation_count"] == 1

    # Stage v2 -> v1 remains active until v2 is activated
    b2 = _make_bundle("v2", "Senior Software Developer")
    res2 = stage_dataset_bundle(db_path, b2, actor_username="admin")
    assert get_active_dataset_summary(db_path)["version_tag"] == "v1"

    activate_dataset_version(db_path, res2.dataset_version_id, actor_username="admin")
    active2 = get_active_dataset_summary(db_path)
    assert active2 is not None
    assert active2["version_tag"] == "v2"

    versions = list_dataset_versions(db_path)
    statuses = {v["version_tag"]: v["validation_status"] for v in versions}
    assert statuses == {"v2": "active", "v1": "archived"}

    with pytest.raises(DatasetIngestionError):
        activate_dataset_version(db_path, 999999)


def test_real_esco_raw_snapshot_covers_all_eighteen_categories(tmp_path: Path) -> None:
    """Verify the immutable raw ESCO v1.2.1 snapshot parses cleanly across all 18 categories."""
    project_root = Path(__file__).resolve().parents[2]
    raw_snapshot = project_root / "data" / "raw" / "esco_v1_2_1_ict_raw.json"
    assert raw_snapshot.is_file()

    before_bytes = raw_snapshot.read_bytes()
    processed_out = tmp_path / "processed.json"
    bundle = load_and_validate_esco_snapshot(raw_snapshot, processed_out_path=processed_out)

    # Raw immutable file must never be altered
    assert raw_snapshot.read_bytes() == before_bytes
    assert processed_out.is_file()
    assert bundle.summary.missing_categories == []
    assert set(bundle.summary.covered_categories) == set(IT_CATEGORY_NAMES)
    assert bundle.summary.accepted_occupations >= 60
    assert bundle.summary.accepted_skills >= 200

    # Verify ingested DB keeps job_vacancies completely separate (empty)
    db_path = tmp_path / "esco_check.db"
    init_database(db_path)
    res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res.dataset_version_id)

    conn = get_connection(db_path, read_only=True)
    try:
        occ_count = conn.execute(
            "SELECT COUNT(*) FROM occupations WHERE is_active = 1;"
        ).fetchone()[0]
        vacancy_count = conn.execute("SELECT COUNT(*) FROM job_vacancies;").fetchone()[0]
        assert occ_count == bundle.summary.accepted_occupations
        assert vacancy_count == 0
        # Ensure valid JSON stored in processed file
        parsed_proc = json.loads(processed_out.read_text(encoding="utf-8"))
        assert parsed_proc["bundle"]["version_tag"] == bundle.version_tag
    finally:
        conn.close()
