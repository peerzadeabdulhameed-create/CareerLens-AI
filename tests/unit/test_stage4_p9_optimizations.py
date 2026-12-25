"""Focused regression tests for Phase 6 Stage 4 (P9-A, P9-B, P9-C, P9-D)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db.connection import transaction
from careerlens.db.repositories import (
    complete_user_onboarding,
    list_readiness_history,
    upsert_user_career_profile,
)
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.security.auth import register_user
from careerlens.ui.runtime import (
    SESSION_ONBOARDING_DONE_USER_ID,
    SESSION_USER_ID_KEY,
    fetch_admin_pending_approval_count,
    sign_out_session,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_p9a_onboarding_cache_scoping_mismatch_and_signout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Onboarding cache is scoped strictly to user.id, re-queries on mismatch, and clears on logout."""
    import app as app_mod
    import careerlens.ui.runtime as rt_mod

    db_path = tmp_path / "p9a.db"
    init_database(db_path)
    user_done = register_user(
        db_path,
        username="onb_done",
        full_name="Done User",
        email="done@example.in",
        password="StrongPassword!123",
        role="user",
    )
    user_pending = register_user(
        db_path,
        username="onb_pending",
        full_name="Pending User",
        email="pending@example.in",
        password="StrongPassword!123",
        role="user",
    )
    complete_user_onboarding(
        db_path,
        actor=user_done,
        target_user_id=user_done.id,
        full_name=user_done.full_name,
        user_type="College Student",
    )

    fake_state: dict[str, Any] = {}
    monkeypatch.setattr(app_mod.st, "session_state", fake_state)
    monkeypatch.setattr(rt_mod.st, "session_state", fake_state)

    calls = 0
    orig_get_prof = app_mod.get_user_career_profile

    def _spy_profile(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return orig_get_prof(*args, **kwargs)

    monkeypatch.setattr(app_mod, "get_user_career_profile", _spy_profile)

    # First check for completed user queries DB once and caches user.id
    assert app_mod._is_onboarding_completed_for_session(db_path, user_done) is True
    assert calls == 1
    assert fake_state[SESSION_ONBOARDING_DONE_USER_ID] == user_done.id

    # Repeat check for same user skips DB query
    assert app_mod._is_onboarding_completed_for_session(db_path, user_done) is True
    assert calls == 1

    # Different user ID must clear stale flag and re-query DB
    assert app_mod._is_onboarding_completed_for_session(db_path, user_pending) is False
    assert calls == 2
    assert SESSION_ONBOARDING_DONE_USER_ID not in fake_state

    # Pending user must not be cached; second check re-queries DB
    assert app_mod._is_onboarding_completed_for_session(db_path, user_pending) is False
    assert calls == 3

    # Sign-out clears onboarding cache cleanly
    fake_state[SESSION_USER_ID_KEY] = user_done.id
    fake_state[SESSION_ONBOARDING_DONE_USER_ID] = user_done.id
    sign_out_session()
    assert SESSION_ONBOARDING_DONE_USER_ID not in fake_state
    assert SESSION_USER_ID_KEY not in fake_state


def test_p9b_admin_pending_count_fetched_once_per_render_and_hidden_from_users(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Admin pending count runs once for footer+topbar combined and returns 0 for normal users."""
    import careerlens.ui.runtime as rt_mod

    db_path = tmp_path / "p9b.db"
    init_database(db_path)
    from careerlens.security.auth import get_user_by_id

    admin_raw = register_user(
        db_path,
        username="p9_admin",
        full_name="Admin One",
        email="p9admin@example.in",
        password="StrongPassword!123",
        role="user",
        require_manual_approval=False,
    )
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE users SET role = 'admin', approval_status = 'approved' WHERE id = ?;",
            (admin_raw.id,),
        )
    admin = get_user_by_id(db_path, admin_raw.id)
    assert admin is not None and admin.role == "admin"
    user = register_user(
        db_path,
        username="p9_user",
        full_name="Student One",
        email="p9user@example.in",
        password="StrongPassword!123",
        role="user",
        require_manual_approval=True,
    )
    # Approve user? No — keep pending so pending count == 1!
    assert fetch_admin_pending_approval_count(db_path, admin) == 1
    assert fetch_admin_pending_approval_count(db_path, user) == 0

    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={"CAREERLENS_DB_PATH": str(db_path), "CAREERLENS_ENV": "testing"},
    )
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    count_calls = 0
    orig_fetch = rt_mod.fetch_admin_pending_approval_count

    def _spy_fetch(*args: Any, **kwargs: Any) -> int:
        nonlocal count_calls
        count_calls += 1
        return orig_fetch(*args, **kwargs)

    monkeypatch.setattr(rt_mod, "fetch_admin_pending_approval_count", _spy_fetch)

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
import careerlens.ui.runtime as rt
from careerlens.security.auth import get_user_by_id
s = rt.get_runtime_settings()
db = rt.get_db_target(s)
admin_u = get_user_by_id(db, {admin.id})
cnt = rt.fetch_admin_pending_approval_count(db, admin_u)
rt.render_sidebar_footer(s, admin_u, None, pending_approval_count=cnt)
rt.render_workspace_topbar(s, admin_u, pending_approval_count=cnt)
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = admin.id
    at.session_state["careerlens_session_portal"] = "admin"
    at.run()
    assert len(at.exception) == 0
    assert count_calls == 1
    assert any("1 pending user approval" in str(w.value) for w in at.warning)


def test_p9c_dashboard_skips_duplicate_readiness_snapshot_and_records_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dashboard writes a snapshot only when score, resume, or target occupation changes."""
    import views.dashboard_view as dv_mod

    db_path = tmp_path / "p9c.db"
    uploads = tmp_path / "uploads"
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
    user = register_user(
        db_path,
        username="p9c_student",
        full_name="Dash User",
        email="p9c@example.in",
        password="StrongPassword!123",
        role="user",
    )
    process_and_store_resume(
        db_path,
        uploads,
        actor=user,
        filename="p9c.txt",
        content=(
            b"Dash User\nSkills: Python, SQL, FastAPI, Docker, Git\n"
            b"Education: B.Tech CSE 2027\nExperience: 1 year backend intern.\n"
        ),
    )

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    monkeypatch.setattr(dv_mod, "get_runtime_settings", lambda: settings)

    def _run_dash() -> AppTest:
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
        at.session_state["careerlens_user_id"] = user.id
        at.run()
        assert len(at.exception) == 0
        return at

    # First render creates 1 snapshot
    _run_dash()
    hist_1 = list_readiness_history(db_path, actor=user, target_user_id=user.id, limit=10)
    assert len(hist_1) == 1

    # Second identical render must NOT insert a duplicate row
    _run_dash()
    hist_2 = list_readiness_history(db_path, actor=user, target_user_id=user.id, limit=10)
    assert len(hist_2) == 1

    # Changing user's readiness score via a new assessment/profile skill creates a legitimate row
    upsert_user_career_profile(
        db_path,
        actor=user,
        target_user_id=user.id,
        target_category_name="Python Development",
        preferred_city="Bengaluru",
        remote_preference="hybrid",
        experience_level="student",
        weekly_study_hours=10,
        self_assessed_skills=["Kubernetes", "AWS", "Linux", "PostgreSQL", "CI/CD", "Terraform"],
    )
    # Also simulate changed stored score to verify change detection reliably
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE readiness_history SET readiness_score = readiness_score - 5.0 WHERE user_id = ?;",
            (user.id,),
        )
    _run_dash()
    hist_3 = list_readiness_history(db_path, actor=user, target_user_id=user.id, limit=10)
    assert len(hist_3) == 2
    assert hist_3[0]["readiness_score"] != hist_3[1]["readiness_score"]


def test_p9d_jobs_prunes_expired_vacancies_at_most_once_per_render(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """render_jobs_page calls prune_expired_vacancies exactly once across all sub-tabs."""
    import views.jobs_view as jv_mod

    db_path = tmp_path / "p9d.db"
    init_database(db_path)
    user = register_user(
        db_path,
        username="p9d_student",
        full_name="Jobs Prune User",
        email="p9d@example.in",
        password="StrongPassword!123",
        role="user",
    )
    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={"CAREERLENS_DB_PATH": str(db_path), "CAREERLENS_ENV": "testing"},
    )

    prune_calls = 0
    orig_prune = jv_mod.prune_expired_vacancies

    def _spy_prune(*args: Any, **kwargs: Any) -> int:
        nonlocal prune_calls
        prune_calls += 1
        return orig_prune(*args, **kwargs)

    monkeypatch.setattr(jv_mod, "prune_expired_vacancies", _spy_prune)
    monkeypatch.setattr(jv_mod, "get_runtime_settings", lambda: settings)

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.jobs_view import render_jobs_page
render_jobs_page()
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = user.id
    at.run()
    assert len(at.exception) == 0
    assert prune_calls == 1
