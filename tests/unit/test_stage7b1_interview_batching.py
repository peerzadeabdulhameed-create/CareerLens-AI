"""Stage 7-B1 tests: load_user_workspace_bundle() parity, security, batching & Interview Prep."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

import careerlens.db.connection as db_conn
import careerlens.db.repositories as repos
from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db.repositories import (
    compute_interview_performance_summary,
    create_interview_session,
    get_privacy_preferences,
    get_resume_extraction,
    get_user_career_profile,
    list_interview_practice_logs,
    list_learning_roadmap_items,
    list_user_recommendations,
    list_user_resumes,
    load_user_workspace_bundle,
    log_interview_practice,
    upsert_user_career_profile,
)
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.security.auth import AuthorizationError, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_users_and_data(tmp_path: Path) -> tuple[Path, Any, Any, Any, Any, int, int]:
    db_path = tmp_path / "s7b1.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    init_database(db_path)
    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={
            "CAREERLENS_DB_PATH": str(db_path),
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_UPLOADS_DIR": str(uploads),
        },
    )
    ensure_active_dataset_loaded(db_path, processed_dir=settings.processed_data_dir)
    alice = register_user(
        db_path,
        username="s7b1_alice",
        full_name="Alice Dev",
        email="alice7b1@example.in",
        password="StrongPassword!123",
    )
    bob = register_user(
        db_path,
        username="s7b1_bob",
        full_name="Bob Dev",
        email="bob7b1@example.in",
        password="StrongPassword!123",
    )
    admin = register_user(
        db_path,
        username="s7b1_admin",
        full_name="Admin Dev",
        email="admin7b1@example.in",
        password="StrongPassword!123",
    )
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE users SET role = 'admin', approval_status = 'approved' WHERE id = ?;", (admin.id,))
    conn.commit()
    conn.close()
    admin = admin.model_copy(update={"role": "admin", "approval_status": "approved"})

    upsert_user_career_profile(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        target_category_name="Python Development",
        preferred_city="Pune",
        remote_preference="hybrid",
        experience_level="fresher",
        weekly_study_hours=12,
        self_assessed_skills=["Python", "SQL"],
        career_goal_note="Backend role",
    )
    r_alice = process_and_store_resume(
        db_path,
        uploads,
        actor=alice,
        filename="alice_cv.txt",
        content=b"Alice Dev\nSkills: Python, SQL, FastAPI, Docker, Git\nEducation: B.Tech CSE 2026\n",
    )
    r_bob = process_and_store_resume(
        db_path,
        uploads,
        actor=bob,
        filename="bob_cv.txt",
        content=b"Bob Dev\nSkills: Java, Spring Boot, SQL\nEducation: B.Tech IT 2026\n",
    )
    create_interview_session(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        occupation_id=None,
        role_title="Python Developer",
        category="technical",
        experience_level="Fresher",
        total_questions=3,
    )
    for i in range(52):
        log_interview_practice(
            db_path,
            actor=alice,
            target_user_id=alice.id,
            occupation_id=None,
            role_title="Python Developer",
            question_type="technical" if i % 2 == 0 else "behavioral",
            question_text=f"Question {i}?",
            confidence_rating=(i % 5) + 1,
            user_notes=f"Note {i}",
        )
    return db_path, settings, alice, bob, admin, int(r_alice.resume_id), int(r_bob.resume_id)


def test_workspace_bundle_parity_and_single_connection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exact parity with individual functions (incl. >50 logs) in ONE read-only connection."""
    db_path, _settings, alice, _bob, _admin, alice_rid, _bob_rid = _seed_users_and_data(tmp_path)

    expected_profile = get_user_career_profile(db_path, actor=alice, target_user_id=alice.id)
    expected_prefs = get_privacy_preferences(db_path, actor=alice, target_user_id=alice.id)
    expected_resumes = list_user_resumes(db_path, actor=alice, target_user_id=alice.id)
    expected_ext = get_resume_extraction(db_path, actor=alice, resume_id=alice_rid)
    expected_recs = list_user_recommendations(db_path, actor=alice, resume_id=alice_rid)
    expected_roadmap = list_learning_roadmap_items(db_path, actor=alice, target_user_id=alice.id)
    expected_logs = list_interview_practice_logs(db_path, actor=alice, target_user_id=alice.id, limit=50)
    expected_summary = compute_interview_performance_summary(db_path, actor=alice, target_user_id=alice.id)

    conn_count = 0
    resume_selects = 0
    log_selects = 0
    orig_gc = db_conn.get_connection
    orig_sc = sqlite3.connect

    class _CountingConn(sqlite3.Connection):
        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            nonlocal resume_selects, log_selects
            norm = " ".join(sql.strip().lower().split())
            if norm.startswith("select") and "from resumes" in norm:
                resume_selects += 1
            if norm.startswith("select") and "from interview_practice_logs" in norm:
                log_selects += 1
            return super().execute(sql, *args, **kwargs)

    def _spy_gc(target: Any, *, read_only: bool = False, context: Any = None) -> Any:
        nonlocal conn_count
        conn_count += 1
        assert read_only is True
        return orig_gc(target, read_only=read_only, context=context)

    monkeypatch.setattr(db_conn, "get_connection", _spy_gc)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: orig_sc(*a, **{**kw, "factory": _CountingConn}))

    bundle = load_user_workspace_bundle(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        include_profile=True,
        include_privacy_prefs=True,
        include_resumes=True,
        include_resume_bundle=True,
        only_successful_resume=True,
        include_resume_text=False,
        include_resume_extraction=True,
        include_resume_recommendations=True,
        include_roadmap_items=True,
        include_interview_logs=True,
        include_interview_summary=True,
    )

    assert conn_count == 1
    assert resume_selects == 1
    assert log_selects == 1
    assert bundle["profile"] == expected_profile
    assert bundle["privacy_prefs"] == expected_prefs
    assert bundle["resumes"] == expected_resumes
    assert bundle["selected_resume_id"] == alice_rid
    assert bundle["resume_bundle"]["exists"] is True
    assert bundle["resume_bundle"]["extraction"] == expected_ext
    assert bundle["resume_bundle"]["recommendations"] == expected_recs
    assert bundle["roadmap_items"] == expected_roadmap
    assert len(bundle["interview_logs"]) == 50
    assert bundle["interview_logs"] == expected_logs
    assert bundle["interview_summary"] == expected_summary
    assert bundle["interview_summary"]["total_bank_practiced"] == 52


def test_workspace_bundle_idor_denial_audit_admin_and_missing_resume(tmp_path: Path) -> None:
    """Enforce owner/admin authz, separate audit write on IDOR, and clean missing-resume state."""
    db_path, _settings, alice, bob, admin, _alice_rid, bob_rid = _seed_users_and_data(tmp_path)

    # 1. Cross-user target_user_id denied + audit row written once
    with pytest.raises(AuthorizationError):
        load_user_workspace_bundle(
            db_path,
            actor=alice,
            target_user_id=bob.id,
            include_profile=True,
            include_resumes=True,
        )
    conn = sqlite3.connect(db_path)
    audit_count_target = conn.execute(
        "SELECT COUNT(*) FROM audit_logs WHERE resource_id = ? AND status = 'denied';",
        (f"workspace_bundle:{bob.id}",),
    ).fetchone()[0]
    conn.close()
    assert audit_count_target == 1

    # 2. Cross-user explicit resume_id denied + separate audit write
    with pytest.raises(AuthorizationError):
        load_user_workspace_bundle(
            db_path,
            actor=alice,
            target_user_id=alice.id,
            include_resumes=True,
            include_resume_bundle=True,
            resume_id=bob_rid,
        )
    conn = sqlite3.connect(db_path)
    audit_count_resume = conn.execute(
        "SELECT COUNT(*) FROM audit_logs WHERE resource_id = ? AND status = 'denied';",
        (f"resume_bundle:{bob_rid}",),
    ).fetchone()[0]
    conn.close()
    assert audit_count_resume == 1

    # 3. Approved admin can inspect bob's workspace bundle cleanly
    admin_view = load_user_workspace_bundle(
        db_path,
        actor=admin,
        target_user_id=bob.id,
        include_resumes=True,
        include_resume_bundle=True,
        only_successful_resume=True,
    )
    assert admin_view["selected_resume_id"] == bob_rid
    assert admin_view["resume_bundle"]["exists"] is True

    # 4. Unapproved admin denied
    bad_admin = admin.model_copy(update={"approval_status": "suspended"})
    with pytest.raises(AuthorizationError):
        load_user_workspace_bundle(
            db_path,
            actor=bad_admin,
            target_user_id=bob.id,
            include_profile=True,
        )

    # 5. Missing explicit resume_id returns clean empty bundle
    missing = load_user_workspace_bundle(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        include_resumes=True,
        include_resume_bundle=True,
        resume_id=999999,
    )
    assert missing["selected_resume_id"] is None
    assert missing["resume_bundle"] == {
        "exists": False,
        "resume_text": None,
        "extraction": None,
        "recommendations": [],
    }

    # 6. User with zero resumes returns clean empty bundle
    fresh = register_user(
        db_path,
        username="s7b1_empty",
        full_name="Empty User",
        email="empty7b1@example.in",
        password="StrongPassword!123",
    )
    empty_bundle = load_user_workspace_bundle(
        db_path,
        actor=fresh,
        target_user_id=fresh.id,
        include_profile=True,
        include_resumes=True,
        include_resume_bundle=True,
        only_successful_resume=True,
        include_interview_logs=True,
        include_interview_summary=True,
    )
    assert empty_bundle["resumes"] == []
    assert empty_bundle["selected_resume_id"] is None
    assert empty_bundle["interview_summary"]["total_bank_practiced"] == 0


def test_interview_view_uses_single_workspace_bundle_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """render_interview_page() uses load_user_workspace_bundle without duplicate reads."""
    import views.interview_view as iv_mod

    db_path, settings, alice, _bob, _admin, _alice_rid, _bob_rid = _seed_users_and_data(tmp_path)
    monkeypatch.setattr(iv_mod, "get_runtime_settings", lambda: settings)

    bundle_calls = 0
    orig_bundle = repos.load_user_workspace_bundle

    def _spy_bundle(*args: Any, **kwargs: Any) -> Any:
        nonlocal bundle_calls
        bundle_calls += 1
        return orig_bundle(*args, **kwargs)

    monkeypatch.setattr(iv_mod, "load_user_workspace_bundle", _spy_bundle)
    monkeypatch.setattr(
        iv_mod,
        "list_interview_sessions",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Should reuse perf['recent_sessions']")),
    )

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.interview_view import render_interview_page
render_interview_page()
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = alice.id
    at.run()
    assert len(at.exception) == 0
    assert bundle_calls == 1


def test_workspace_bundle_postgres_rls_isolation() -> None:
    """Verify load_user_workspace_bundle under live PostgreSQL RLS when configured."""
    import uuid

    pg_url = os.environ.get("CAREERLENS_TEST_PG_URL", "").strip()
    if not pg_url:
        pytest.skip("CAREERLENS_TEST_PG_URL not set; skipping live PostgreSQL RLS test.")
    pytest.importorskip("psycopg")
    settings = load_settings(
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_BACKEND": "postgres",
            "CAREERLENS_DB_URL": pg_url,
            "CAREERLENS_DB_OWNER_URL": os.environ.get("CAREERLENS_TEST_PG_OWNER_URL", pg_url),
        }
    )
    init_database(settings)
    sfx = uuid.uuid4().hex[:8]
    u1 = register_user(
        settings,
        username=f"p8b1_{sfx}",
        email=f"p8b1_{sfx}@example.in",
        full_name="P8B RLS One",
        password="StrongPassword123!",
        require_manual_approval=False,
    )
    u2 = register_user(
        settings,
        username=f"p8b2_{sfx}",
        email=f"p8b2_{sfx}@example.in",
        full_name="P8B RLS Two",
        password="StrongPassword123!",
        require_manual_approval=False,
    )
    with db_conn.transaction(settings, context=db_conn.DbContext(user_id=u1.id, role="user")) as conn:
        row = conn.execute(
            """
            INSERT INTO resumes (
                user_id, original_filename, stored_filename, file_ext,
                mime_type, file_size_bytes, sha256_hash, extracted_text,
                word_count, extraction_status, extraction_warnings_json, uploaded_at
            ) VALUES (?, 'rls.txt', ?, '.txt', 'text/plain', 12, 'sha', 'Python SQL', 2, 'success', '[]', NOW())
            RETURNING id;
            """,
            (u1.id, f"p8b_rls_{sfx}.txt"),
        ).fetchone()
        u1_rid = int(row["id"])

    own = load_user_workspace_bundle(
        settings,
        actor=u1,
        target_user_id=u1.id,
        include_profile=True,
        include_privacy_prefs=True,
        include_resumes=True,
        include_resume_bundle=True,
        only_successful_resume=True,
        include_interview_logs=True,
        include_interview_summary=True,
    )
    assert own["selected_resume_id"] == u1_rid
    assert own["resume_bundle"]["exists"] is True

    with pytest.raises(AuthorizationError):
        load_user_workspace_bundle(
            settings,
            actor=u2,
            target_user_id=u1.id,
            include_profile=True,
        )

    try:
        cross_res = load_user_workspace_bundle(
            settings,
            actor=u2,
            target_user_id=u2.id,
            include_resumes=True,
            include_resume_bundle=True,
            resume_id=u1_rid,
        )
    except AuthorizationError:
        pass
    else:
        assert cross_res["resume_bundle"]["exists"] is False
