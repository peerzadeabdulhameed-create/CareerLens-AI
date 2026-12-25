"""Integration and security tests for user-scoped, taxonomy, and admin repositories."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.connection import transaction
from careerlens.db.repositories import (
    delete_user_account,
    delete_user_resume,
    export_user_data,
    get_admin_system_stats,
    get_occupation_detail,
    get_privacy_preferences,
    list_active_occupations,
    list_active_skills,
    list_it_categories,
    list_user_recommendations,
    list_user_resumes,
    list_users_admin,
    set_user_active_status,
    update_privacy_preferences,
)
from careerlens.db.schema import init_database
from careerlens.security.auth import (
    AuthenticationError,
    AuthorizationError,
    authenticate_user,
    register_user,
)


def _seed_sample_taxonomy(db_path: Path) -> int:
    bundle = validate_and_deduplicate_bundle(
        dataset_name="Test Taxonomy",
        source_name="ESCO",
        source_url="https://esco.ec.europa.eu",
        license_name="CC BY 4.0",
        version_tag="v1",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py",
                "isco_group": "2512",
                "nco_2015_code": "2512",
                "title": "Python Developer",
                "alt_labels": ["Python Engineer"],
                "description": "Builds backend web APIs and automation tools in Python.",
                "category_name": "Python Development",
                "source_attribution": "ESCO v1.2.1 (CC BY 4.0)",
            },
            {
                "occupation_code": "occ-sec",
                "isco_group": "2529",
                "nco_2015_code": "2529",
                "title": "Cyber Incident Responder",
                "description": "Monitors and mitigates cybersecurity incidents.",
                "category_name": "Cybersecurity",
                "source_attribution": "ESCO v1.2.1 (CC BY 4.0)",
            },
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "alt_labels": ["Python 3"],
                "skill_type": "knowledge",
                "source_attribution": "ESCO v1.2.1",
            },
            {
                "skill_code": "sk-docker",
                "preferred_label": "Docker",
                "skill_type": "skill/competence",
                "source_attribution": "ESCO v1.2.1",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-py", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-docker", "relation_type": "optional"},
            {"occupation_code": "occ-sec", "skill_code": "sk-docker", "relation_type": "essential"},
        ],
    )
    res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res.dataset_version_id)
    return res.dataset_version_id


def test_taxonomy_explorer_queries(tmp_path: Path) -> None:
    """Explorer queries return active IT categories, occupations, and separate skills."""
    db_path = tmp_path / "repo_tax.db"
    init_database(db_path)
    _seed_sample_taxonomy(db_path)

    categories = list_it_categories(db_path)
    assert len(categories) == 18

    all_occs = list_active_occupations(db_path)
    assert len(all_occs) == 2

    py_occs = list_active_occupations(
        db_path, category_name="Python Development", search_query="api"
    )
    assert len(py_occs) == 1
    assert py_occs[0]["title"] == "Python Developer"
    assert py_occs[0]["essential_skill_count"] == 1
    assert py_occs[0]["optional_skill_count"] == 1

    detail = get_occupation_detail(db_path, py_occs[0]["id"])
    assert detail is not None
    assert [s["preferred_label"] for s in detail["essential_skills"]] == ["Python"]
    assert [s["preferred_label"] for s in detail["optional_skills"]] == ["Docker"]
    assert get_occupation_detail(db_path, 999999) is None

    knowledge_skills = list_active_skills(db_path, skill_type="knowledge", search_query="py")
    assert [s["preferred_label"] for s in knowledge_skills] == ["Python"]


def test_user_privacy_export_delete_and_idor_guards(tmp_path: Path) -> None:
    """Users manage/export/delete only their own records; cross-user access is blocked."""
    db_path = tmp_path / "repo_privacy.db"
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True)
    init_database(db_path)
    _seed_sample_taxonomy(db_path)

    user_a = register_user(
        db_path,
        username="user_a",
        email="ua@example.com",
        full_name="User A",
        password="PasswordA1",
    )
    user_b = register_user(
        db_path,
        username="user_b",
        email="ub@example.com",
        full_name="User B",
        password="PasswordB1",
    )

    prefs = get_privacy_preferences(db_path, actor=user_a, target_user_id=user_a.id)
    assert prefs["retention_days"] == 90

    with pytest.raises(ValueError):
        update_privacy_preferences(
            db_path,
            actor=user_a,
            target_user_id=user_a.id,
            consent_resume_storage=True,
            consent_analytics_aggregation=False,
            retention_days=0,
        )

    updated = update_privacy_preferences(
        db_path,
        actor=user_a,
        target_user_id=user_a.id,
        consent_resume_storage=True,
        consent_analytics_aggregation=False,
        retention_days=30,
    )
    assert updated["consent_analytics_aggregation"] is False
    assert updated["retention_days"] == 30

    # Seed a resume, extraction, and recommendation owned by user_a
    resume_file = uploads_dir / "ua_cv.txt"
    resume_file.write_text("Python SQL Docker developer", encoding="utf-8")
    outside_file = tmp_path / "do_not_delete.txt"
    outside_file.write_text("protected", encoding="utf-8")

    occ_id = list_active_occupations(db_path)[0]["id"]
    with transaction(db_path) as conn:
        r_cur = conn.execute(
            """
            INSERT INTO resumes (
                user_id, original_filename, stored_filename, file_ext,
                mime_type, file_size_bytes, sha256_hash, extracted_text,
                word_count, extraction_status, uploaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                user_a.id,
                "cv.txt",
                "ua_cv.txt",
                ".txt",
                "text/plain",
                27,
                "sha",
                "Python SQL Docker developer",
                4,
                "success",
                "2026-11-30T10:00:00+00:00",
            ),
        )
        resume_id = int(r_cur.lastrowid)
        conn.execute(
            """
            INSERT INTO resume_extractions (
                resume_id, user_id, extracted_skills_json, overall_confidence,
                extractor_version, created_at
            ) VALUES (?, ?, ?, ?, ?, ?);
            """,
            (resume_id, user_a.id, '["Python"]', "high", "v1", "2026-11-30T10:00:00+00:00"),
        )
        conn.execute(
            """
            INSERT INTO career_recommendations (
                resume_id, user_id, occupation_id, tfidf_similarity, essential_coverage,
                optional_coverage, overall_match_score, matched_skills_json,
                missing_essential_skills_json, missing_optional_skills_json,
                explanation_json, model_version, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                resume_id,
                user_a.id,
                occ_id,
                0.7,
                1.0,
                0.5,
                82.5,
                '["Python"]',
                "[]",
                '["Docker"]',
                '{"reason": "Strong Python match"}',
                "tfidf-v1",
                "2026-11-30T10:00:00+00:00",
            ),
        )

    # Cross-user IDOR blocks
    with pytest.raises(AuthorizationError):
        get_privacy_preferences(db_path, actor=user_b, target_user_id=user_a.id)
    with pytest.raises(AuthorizationError):
        list_user_resumes(db_path, actor=user_b, target_user_id=user_a.id)
    with pytest.raises(AuthorizationError):
        list_user_recommendations(db_path, actor=user_b, resume_id=resume_id)
    with pytest.raises(AuthorizationError):
        export_user_data(db_path, actor=user_b, target_user_id=user_a.id)
    with pytest.raises(AuthorizationError):
        delete_user_resume(db_path, actor=user_b, resume_id=resume_id, uploads_dir=uploads_dir)
    with pytest.raises(AuthorizationError):
        delete_user_account(
            db_path, actor=user_b, target_user_id=user_a.id, uploads_dir=uploads_dir
        )

    exported = export_user_data(db_path, actor=user_a, target_user_id=user_a.id)
    assert "password_hash" not in exported["user"]
    assert len(exported["resumes"]) == 1
    assert len(exported["career_recommendations"]) == 1

    assert delete_user_resume(db_path, actor=user_a, resume_id=resume_id, uploads_dir=uploads_dir)
    assert not resume_file.exists()
    assert outside_file.exists()
    assert list_user_resumes(db_path, actor=user_a, target_user_id=user_a.id) == []

    assert delete_user_account(
        db_path, actor=user_a, target_user_id=user_a.id, uploads_dir=uploads_dir
    )
    # Stale deleted session still gets clean AuthorizationError without audit FK crash
    with pytest.raises(AuthorizationError):
        delete_user_account(db_path, actor=user_a, target_user_id=999999)
    assert delete_user_account(db_path, actor=user_b, target_user_id=user_b.id)
    admin = register_user(
        db_path,
        username="cleanup_admin",
        email="cleanup@example.com",
        full_name="Cleanup Admin",
        password="AdminPass1",
        role="admin",
        allow_admin_creation=True,
    )
    assert delete_user_account(db_path, actor=admin, target_user_id=999999) is False


def test_admin_repositories_and_create_admin_cli(tmp_path: Path) -> None:
    """Admin stats/user status enforce RBAC and create_admin.py creates an admin account."""
    db_path = tmp_path / "admin_repo.db"
    init_database(db_path)
    _seed_sample_taxonomy(db_path)

    user = register_user(
        db_path,
        username="regular_user",
        email="reg@example.com",
        full_name="Regular User",
        password="UserPass1",
    )

    env = dict(os.environ)
    env["CAREERLENS_DB_PATH"] = str(db_path)
    env["TEST_ADMIN_PW"] = "AdminPass99"
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "create_admin.py"

    proc = subprocess.run(  # noqa: S603
        [
            sys.executable,
            str(script_path),
            "--username",
            "cli_admin",
            "--email",
            "cli_admin@example.com",
            "--password-env",
            "TEST_ADMIN_PW",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "role=admin" in proc.stdout

    admin = authenticate_user(db_path, identifier="cli_admin", password="AdminPass99")

    with pytest.raises(AuthorizationError):
        get_admin_system_stats(db_path, actor=user)
    with pytest.raises(AuthorizationError):
        list_users_admin(db_path, actor=user)

    stats = get_admin_system_stats(db_path, actor=admin)
    assert stats["total_users"] == 2
    assert stats["admin_users"] == 1
    assert stats["active_occupations_count"] == 2
    assert stats["active_skills_count"] == 2

    users = list_users_admin(db_path, actor=admin)
    assert all("password_hash" not in u for u in users)

    with pytest.raises(ValueError):
        set_user_active_status(db_path, actor=admin, target_user_id=admin.id, is_active=False)

    set_user_active_status(db_path, actor=admin, target_user_id=user.id, is_active=False)
    with pytest.raises(AuthenticationError):
        authenticate_user(db_path, identifier="regular_user", password="UserPass1")


def test_list_active_occupations_pg_group_by_and_ordering_regression(tmp_path: Path) -> None:
    """Ensure list_active_occupations preserves metadata/counts/order and strict PG GROUP BY."""
    import inspect

    db_path = tmp_path / "repo_occ_groupby.db"
    init_database(db_path)
    _seed_sample_taxonomy(db_path)

    # Confirm exact SQL clause includes joined non-aggregated columns (no bare GROUP BY o.id)
    src = inspect.getsource(list_active_occupations)
    assert "GROUP BY o.id, c.id, c.name, c.slug, c.display_order, dv.id, dv.version_tag" in src
    assert "GROUP BY o.id\n" not in src

    categories = list_it_categories(db_path)
    cat_by_name = {c["name"]: c for c in categories}

    all_occs = list_active_occupations(db_path)
    assert len(all_occs) == 2

    # Verify ordering matches (display_order ASC, title ASC)
    sort_keys = [(cat_by_name[o["category_name"]]["display_order"], o["title"]) for o in all_occs]
    assert sort_keys == sorted(sort_keys)

    by_title = {o["title"]: o for o in all_occs}
    py_dev = by_title["Python Developer"]
    assert py_dev["category_name"] == "Python Development"
    assert py_dev["category_slug"] == cat_by_name["Python Development"]["slug"]
    assert py_dev["version_tag"] == "v1"
    assert py_dev["essential_skill_count"] == 1
    assert py_dev["optional_skill_count"] == 1

    cyber = by_title["Cyber Incident Responder"]
    assert cyber["category_name"] == "Cybersecurity"
    assert cyber["category_slug"] == cat_by_name["Cybersecurity"]["slug"]
    assert cyber["version_tag"] == "v1"
    assert cyber["essential_skill_count"] == 1
    assert cyber["optional_skill_count"] == 0

    # Category-only filter
    cat_filtered = list_active_occupations(db_path, category_name="Cybersecurity")
    assert [o["title"] for o in cat_filtered] == ["Cyber Incident Responder"]

    # Search-only filter
    search_filtered = list_active_occupations(db_path, search_query="python")
    assert [o["title"] for o in search_filtered] == ["Python Developer"]

    # Combined category + search filter
    combined = list_active_occupations(
        db_path, category_name="Python Development", search_query="api"
    )
    assert [o["title"] for o in combined] == ["Python Developer"]
