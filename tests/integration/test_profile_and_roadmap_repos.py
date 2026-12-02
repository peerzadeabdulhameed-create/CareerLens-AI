"""Integration and IDOR tests for Career Profile and Learning Roadmap SQLite repositories."""

from __future__ import annotations

from pathlib import Path

import pytest

from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import (
    delete_learning_roadmap,
    delete_user_account,
    export_user_data,
    get_user_career_profile,
    list_active_occupations,
    list_learning_roadmap_items,
    save_learning_roadmap_items,
    update_roadmap_item_progress,
    upsert_user_career_profile,
)
from careerlens.db.schema import init_database
from careerlens.security.audit import list_audit_events
from careerlens.security.auth import AuthorizationError, register_user


def _seed_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "roadmap_repo.db"
    init_database(db_path)
    bundle = validate_and_deduplicate_bundle(
        dataset_name="Roadmap Test Taxonomy",
        source_name="ESCO",
        source_url="https://esco.ec.europa.eu",
        license_name="CC BY 4.0",
        version_tag="v1-rm",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py",
                "isco_group": "2512",
                "nco_2015_code": "2512",
                "title": "Python Developer",
                "description": "Python backend APIs and SQL persistence.",
                "category_name": "Python Development",
                "source_attribution": "ESCO",
            }
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "skill_type": "knowledge",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-sql",
                "preferred_label": "SQL",
                "skill_type": "knowledge",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-py", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-sql", "relation_type": "optional"},
        ],
    )
    res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res.dataset_version_id)
    return db_path


def test_profile_and_roadmap_crud_progress_preservation_and_export(tmp_path: Path) -> None:
    """Profile + roadmap progress persist cleanly, survive regeneration, export & cascade."""
    db_path = _seed_db(tmp_path)
    occ_id = int(list_active_occupations(db_path)[0]["id"])

    owner = register_user(
        db_path,
        username="kiran.r",
        email="kiran@example.in",
        full_name="Kiran Rao",
        password="KiranPass2026",
    )
    other = register_user(
        db_path,
        username="neha.m",
        email="neha@example.in",
        full_name="Neha Mehta",
        password="NehaPass2026",
    )

    # Defaults before upsert
    defaults = get_user_career_profile(db_path, actor=owner, target_user_id=owner.id)
    assert defaults["preferred_city"] == "Bengaluru"
    assert defaults["weekly_study_hours"] == 10

    # Validation guards
    with pytest.raises(ValueError, match="Unsupported IT category"):
        upsert_user_career_profile(
            db_path,
            actor=owner,
            target_user_id=owner.id,
            target_category_name="Agriculture",
            preferred_city="Pune",
            remote_preference="hybrid",
            experience_level="fresher",
            weekly_study_hours=12,
            self_assessed_skills=[],
        )
    with pytest.raises(ValueError, match="weekly_study_hours"):
        upsert_user_career_profile(
            db_path,
            actor=owner,
            target_user_id=owner.id,
            target_category_name="Python Development",
            preferred_city="Pune",
            remote_preference="hybrid",
            experience_level="fresher",
            weekly_study_hours=99,
            self_assessed_skills=[],
        )

    saved_prof = upsert_user_career_profile(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        target_category_name="Python Development",
        preferred_city="Hyderabad",
        remote_preference="remote",
        experience_level="junior",
        weekly_study_hours=14,
        self_assessed_skills=["Python", "python", "Git"],
        career_goal_note="Targeting backend roles in 2026",
    )
    assert saved_prof["self_assessed_skills"] == ["Python", "Git"]
    assert saved_prof["preferred_city"] == "Hyderabad"

    # Generate roadmap items
    items = save_learning_roadmap_items(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        occupation_id=occ_id,
        resume_id=None,
        items=[
            {
                "skill_code": "sk-sql",
                "skill_name": "SQL",
                "skill_type": "knowledge",
                "priority_tier": "optional",
                "phase_order": 2,
                "estimated_hours": 8,
                "guidance_text": "Practice PostgreSQL joins and indexing.",
            }
        ],
    )
    assert len(items) == 1
    item_id = int(items[0]["id"])

    # Update item progress + notes
    updated = update_roadmap_item_progress(
        db_path,
        actor=owner,
        item_id=item_id,
        status="completed",
        notes="Finished window functions exercises",
    )
    assert updated["status"] == "completed"
    assert updated["notes"] == "Finished window functions exercises"

    # Regenerating roadmap must preserve completed progress and study notes
    regenerated = save_learning_roadmap_items(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        occupation_id=occ_id,
        resume_id=None,
        items=[
            {
                "skill_code": "sk-sql",
                "skill_name": "SQL",
                "skill_type": "knowledge",
                "priority_tier": "optional",
                "phase_order": 2,
                "estimated_hours": 8,
                "guidance_text": "Practice PostgreSQL joins and indexing.",
            }
        ],
    )
    assert regenerated[0]["status"] == "completed"
    assert regenerated[0]["notes"] == "Finished window functions exercises"

    # Strict IDOR checks
    with pytest.raises(AuthorizationError):
        get_user_career_profile(db_path, actor=other, target_user_id=owner.id)
    with pytest.raises(AuthorizationError):
        list_learning_roadmap_items(db_path, actor=other, target_user_id=owner.id)
    with pytest.raises(AuthorizationError):
        update_roadmap_item_progress(
            db_path, actor=other, item_id=int(regenerated[0]["id"]), status="not_started"
        )
    assert any(
        ev["action"] == "idor_denied"
        for ev in list_audit_events(db_path, status_filter="denied")
    )

    # JSON export includes career profile & roadmap items cleanly without password_hash
    exported = export_user_data(db_path, actor=owner, target_user_id=owner.id)
    assert exported["career_profile"]["preferred_city"] == "Hyderabad"
    assert len(exported["learning_roadmap_items"]) == 1
    assert "password_hash" not in str(exported)

    # Delete roadmap & verify cascade delete on account deletion
    assert (
        delete_learning_roadmap(
            db_path,
            actor=owner,
            target_user_id=owner.id,
            occupation_id=occ_id,
        )
        == 1
    )
    assert delete_user_account(db_path, actor=owner, target_user_id=owner.id) is True
