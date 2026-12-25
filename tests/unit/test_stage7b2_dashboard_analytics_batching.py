"""Stage 7-B2 tests: Dashboard & Career Analytics workspace bundle batching, parity & security."""

from __future__ import annotations

import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

import careerlens.db.connection as db_conn
import careerlens.db.repositories as repos
from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db.repositories import (
    list_job_applications,
    list_readiness_history,
    list_skill_assessments,
    load_user_workspace_bundle,
    save_readiness_snapshot,
    save_skill_assessment,
)
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.security.auth import AuthorizationError, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_env(tmp_path: Path) -> tuple[Path, Any, Any, Any, Any, int, int, int]:
    db_path = tmp_path / "s7b2.db"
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
        username="s7b2_alice",
        full_name="Alice Analytics",
        email="alice7b2@example.in",
        password="StrongPassword!123",
    )
    bob = register_user(
        db_path,
        username="s7b2_bob",
        full_name="Bob Analytics",
        email="bob7b2@example.in",
        password="StrongPassword!123",
    )
    admin = register_user(
        db_path,
        username="s7b2_admin",
        full_name="Admin Analytics",
        email="admin7b2@example.in",
        password="StrongPassword!123",
    )
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE users SET role = 'admin', approval_status = 'approved' WHERE id = ?;",
        (admin.id,),
    )
    conn.commit()
    conn.close()
    admin = admin.model_copy(update={"role": "admin", "approval_status": "approved"})

    r1 = process_and_store_resume(
        db_path,
        uploads,
        actor=alice,
        filename="alice_v1.txt",
        content=b"Alice Analytics\nSkills: Python, SQL, Git\nEducation: B.Tech CSE 2026\n",
    )
    r2 = process_and_store_resume(
        db_path,
        uploads,
        actor=alice,
        filename="alice_v2.txt",
        content=b"Alice Analytics\nSkills: Python, SQL, FastAPI, Docker, Linux, Kubernetes\nEducation: B.Tech CSE 2026\n",
    )
    rb = process_and_store_resume(
        db_path,
        uploads,
        actor=bob,
        filename="bob_v1.txt",
        content=b"Bob Analytics\nSkills: Java, Spring Boot\nEducation: B.Tech IT 2026\n",
    )

    for i in range(3):
        save_skill_assessment(
            db_path,
            actor=alice,
            target_user_id=alice.id,
            category_name="Python Development",
            responses={"python": 3 + (i % 3), "sql": 4},
            average_score=3.5 + i * 0.25,
            strengths=["SQL"],
            improvement_areas=["Docker"],
            assessed_skills=["Python", "SQL"],
            disclaimer_note="Self-reported assessment.",
        )
        save_readiness_snapshot(
            db_path,
            actor=alice,
            target_user_id=alice.id,
            resume_id=int(r2.resume_id),
            occupation_id=None,
            readiness_score=50.0 + i * 5.0,
            required_cov=60.0,
            optional_cov=30.0,
            project_score=40.0,
            experience_score=20.0,
            completeness_score=80.0,
            explanation={"step": i},
        )
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        INSERT INTO job_applications (
            user_id, job_title, company_name, location_raw, source_name,
            status, notes, applied_at, updated_at
        ) VALUES (?, 'Backend Developer', 'Acme India', 'Bengaluru', 'test_feed', 'Applied', 'Test', '2026-12-01T00:00:00+00:00', '2026-12-02T00:00:00+00:00');
        """,
        (alice.id,),
    )
    conn.commit()
    conn.close()
    return db_path, settings, alice, bob, admin, int(r1.resume_id), int(r2.resume_id), int(rb.resume_id)


def test_b2_bundle_parity_limits_and_single_connection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exact parity for assessments, applications & readiness_history in ONE read-only connection."""
    db_path, _settings, alice, _bob, _admin, _r1, _r2, _rb = _seed_env(tmp_path)

    exp_assess = list_skill_assessments(db_path, actor=alice, target_user_id=alice.id, limit=25)
    exp_apps = list_job_applications(db_path, actor=alice, target_user_id=alice.id)
    exp_hist_2 = list_readiness_history(db_path, actor=alice, target_user_id=alice.id, limit=2)

    conn_count = 0
    orig_gc = db_conn.get_connection

    def _spy_gc(target: Any, *, read_only: bool = False, context: Any = None) -> Any:
        nonlocal conn_count
        conn_count += 1
        assert read_only is True
        return orig_gc(target, read_only=read_only, context=context)

    monkeypatch.setattr(db_conn, "get_connection", _spy_gc)

    dash_bundle = load_user_workspace_bundle(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        include_profile=True,
        include_resumes=True,
        include_resume_bundle=True,
        include_resume_text=True,
        include_resume_extraction=True,
        include_resume_recommendations=True,
        include_roadmap_items=True,
        include_assessments=True,
        assessments_limit=25,
        include_applications=True,
        include_readiness_history=True,
        readiness_history_limit=2,
    )
    assert conn_count == 1
    assert dash_bundle["assessments"] == exp_assess
    assert dash_bundle["assessments"][0]["responses"]["sql"] == 4
    assert dash_bundle["applications"] == exp_apps
    assert len(dash_bundle["readiness_history"]) == 2
    assert dash_bundle["readiness_history"] == exp_hist_2
    assert dash_bundle["readiness_history"][0]["explanation"] == {"step": 2}

    # Analytics flag set also uses ONE connection and clamps limits cleanly
    conn_count = 0
    an_bundle = load_user_workspace_bundle(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        include_profile=True,
        include_resumes=True,
        include_resume_bundle=True,
        only_successful_resume=True,
        include_assessments=True,
        assessments_limit=0,  # clamps to 1
    )
    assert conn_count == 1
    assert len(an_bundle["assessments"]) == 1
    assert an_bundle["applications"] == []
    assert an_bundle["readiness_history"] == []


def test_b2_security_idor_admin_and_foreign_preferred_resume(tmp_path: Path) -> None:
    """Enforce IDOR denial + separate audit write, admin parity, and safe foreign preferred_resume_id."""
    db_path, _settings, alice, bob, admin, _r1, r2, rb = _seed_env(tmp_path)

    # 1. Cross-user target_user_id denied with separate audit write
    with pytest.raises(AuthorizationError):
        load_user_workspace_bundle(
            db_path,
            actor=alice,
            target_user_id=bob.id,
            include_assessments=True,
            include_applications=True,
            include_readiness_history=True,
        )
    conn = sqlite3.connect(db_path)
    denied = conn.execute(
        "SELECT COUNT(*) FROM audit_logs WHERE resource_id = ? AND status = 'denied';",
        (f"workspace_bundle:{bob.id}",),
    ).fetchone()[0]
    conn.close()
    assert denied == 1

    # 2. Foreign or stale preferred_resume_id NEVER leaks Bob's resume or crashes; falls back to Alice's latest
    safe_bundle = load_user_workspace_bundle(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        include_resumes=True,
        include_resume_bundle=True,
        preferred_resume_id=rb,
        only_successful_resume=True,
    )
    assert safe_bundle["selected_resume_id"] == r2
    assert "Java" not in (safe_bundle["resume_bundle"]["resume_text"] or "")

    # 3. Approved admin succeeds; suspended admin denied
    adm_res = load_user_workspace_bundle(
        db_path,
        actor=admin,
        target_user_id=alice.id,
        include_assessments=True,
        include_applications=True,
        include_readiness_history=True,
    )
    assert len(adm_res["assessments"]) == 3
    assert len(adm_res["applications"]) == 1
    assert len(adm_res["readiness_history"]) == 3

    susp_admin = admin.model_copy(update={"approval_status": "suspended"})
    with pytest.raises(AuthorizationError):
        load_user_workspace_bundle(
            db_path,
            actor=susp_admin,
            target_user_id=alice.id,
            include_assessments=True,
        )


def test_dashboard_batching_p9c_write_separation_and_empty_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dashboard uses 1 workspace bundle, preserves P9-C snapshot dedup, and handles empty resumes."""
    import views.dashboard_view as dv_mod

    db_path, settings, alice, _bob, _admin, _r1, _r2, _rb = _seed_env(tmp_path)
    monkeypatch.setattr(dv_mod, "get_runtime_settings", lambda: settings)

    bundle_calls = 0
    snap_writes = 0
    orig_bundle = repos.load_user_workspace_bundle
    orig_snap = dv_mod.save_readiness_snapshot

    def _spy_bundle(*a: Any, **kw: Any) -> Any:
        nonlocal bundle_calls
        bundle_calls += 1
        return orig_bundle(*a, **kw)

    def _spy_snap(*a: Any, **kw: Any) -> Any:
        nonlocal snap_writes
        snap_writes += 1
        return orig_snap(*a, **kw)

    monkeypatch.setattr(dv_mod, "load_user_workspace_bundle", _spy_bundle)
    monkeypatch.setattr(dv_mod, "save_readiness_snapshot", _spy_snap)

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.dashboard_view import render_dashboard_page
render_dashboard_page()
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = alice.id
    at.run()
    assert len(at.exception) == 0
    assert bundle_calls == 1
    assert snap_writes == 1

    # Second render with unchanged state MUST NOT write a duplicate readiness snapshot (P9-C)
    at.run()
    assert len(at.exception) == 0
    assert bundle_calls == 2
    assert snap_writes == 1

    # Empty-resume user renders cleanly without snapshot write
    fresh = register_user(
        db_path,
        username="s7b2_empty",
        full_name="Empty Dash",
        email="empty7b2@example.in",
        password="StrongPassword!123",
    )
    at_e = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.dashboard_view import render_dashboard_page
render_dashboard_page()
""",
        default_timeout=25,
    )
    at_e.session_state["careerlens_user_id"] = fresh.id
    at_e.run()
    assert len(at_e.exception) == 0
    assert snap_writes == 1


def test_analytics_multi_resume_switching_and_stale_foreign_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Analytics uses 1 bundle call across empty, single, multi-resume switching, and foreign IDs."""
    import views.analytics_view as av_mod

    db_path, settings, alice, bob, _admin, r1, r2, rb = _seed_env(tmp_path)
    monkeypatch.setattr(av_mod, "get_runtime_settings", lambda: settings)

    bundle_calls = 0
    orig_bundle = repos.load_user_workspace_bundle

    def _spy_bundle(*a: Any, **kw: Any) -> Any:
        nonlocal bundle_calls
        bundle_calls += 1
        return orig_bundle(*a, **kw)

    monkeypatch.setattr(av_mod, "load_user_workspace_bundle", _spy_bundle)

    def _run_an(uid: int, sess: dict[str, Any] | None = None) -> AppTest:
        at = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.analytics_view import render_analytics_page
render_analytics_page()
""",
            default_timeout=25,
        )
        at.session_state["careerlens_user_id"] = uid
        for k, v in (sess or {}).items():
            at.session_state[k] = v
        at.run()
        assert len(at.exception) == 0
        return at

    # 1. Default multi-resume loads latest (r2) in 1 call
    at_def = _run_an(alice.id)
    assert bundle_calls == 1
    assert at_def.session_state["careerlens_selected_resume_id"] == r2

    # 2. Switch to older resume (r1) -> 1 call, selects r1
    bundle_calls = 0
    at_sw = _run_an(alice.id, {"cl_analytics_resume_sel": r1})
    assert bundle_calls == 1
    assert at_sw.session_state["careerlens_selected_resume_id"] == r1

    # 3. Foreign resume ID (bob's rb) in session state -> never crashes/leaks, falls back to r2 in 1 call
    bundle_calls = 0
    at_for = _run_an(alice.id, {"cl_analytics_resume_sel": rb, "careerlens_selected_resume_id": rb})
    assert bundle_calls == 1
    assert at_for.session_state["careerlens_selected_resume_id"] == r2

    # 4. Stale deleted ID -> falls back to r2 in 1 call
    bundle_calls = 0
    at_stale = _run_an(alice.id, {"cl_analytics_resume_sel": 999999})
    assert bundle_calls == 1
    assert at_stale.session_state["careerlens_selected_resume_id"] == r2

    # 5. Single-resume user (bob) renders cleanly in 1 call
    bundle_calls = 0
    at_bob = _run_an(bob.id)
    assert bundle_calls == 1
    assert at_bob.session_state["careerlens_selected_resume_id"] == rb

    # 6. Empty-resume user renders cleanly in 1 call
    fresh = register_user(
        db_path,
        username="s7b2_an_empty",
        full_name="Empty Analytics",
        email="emptyan7b2@example.in",
        password="StrongPassword!123",
    )
    bundle_calls = 0
    _run_an(fresh.id)
    assert bundle_calls == 1


def test_b2_workspace_bundle_postgres_rls_isolation() -> None:
    """Verify Stage 7-B2 workspace bundle flags under live PostgreSQL RLS when configured."""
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
        username=f"p8b2a_{sfx}",
        email=f"p8b2a_{sfx}@example.in",
        full_name="P8B2 RLS One",
        password="StrongPassword123!",
        require_manual_approval=False,
    )
    u2 = register_user(
        settings,
        username=f"p8b2b_{sfx}",
        email=f"p8b2b_{sfx}@example.in",
        full_name="P8B2 RLS Two",
        password="StrongPassword123!",
        require_manual_approval=False,
    )
    save_skill_assessment(
        settings,
        actor=u1,
        target_user_id=u1.id,
        category_name="Python Development",
        responses={"python": 4},
        average_score=4.0,
        strengths=["Python"],
        improvement_areas=["Docker"],
        assessed_skills=["Python"],
        disclaimer_note="Self-reported.",
    )
    own = load_user_workspace_bundle(
        settings,
        actor=u1,
        target_user_id=u1.id,
        include_assessments=True,
        include_applications=True,
        include_readiness_history=True,
    )
    assert len(own["assessments"]) == 1
    with pytest.raises(AuthorizationError):
        load_user_workspace_bundle(
            settings,
            actor=u2,
            target_user_id=u1.id,
            include_assessments=True,
            include_applications=True,
            include_readiness_history=True,
        )
