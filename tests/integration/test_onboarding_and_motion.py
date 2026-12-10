"""Integration tests for Jitter-inspired 4-step onboarding, persistence & post-login motion."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from views.onboarding_view import dispatch_onboarding_submission

from careerlens.db.repositories import complete_user_onboarding, get_user_career_profile
from careerlens.db.schema import init_database
from careerlens.security.auth import AuthorizationError, get_user_by_id, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]
APP_FILE = str(PROJECT_ROOT / "app.py")


def test_onboarding_schema_persistence_validation_and_rbac(tmp_path: Path) -> None:
    db_path = tmp_path / "ob_test.db"
    init_database(db_path)

    conn = sqlite3.connect(db_path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(user_career_profiles);").fetchall()}
    conn.close()
    assert "onboarding_completed" in cols
    assert "onboarding_user_type" in cols

    owner = register_user(
        db_path,
        username="ob.student",
        email="ob.student@example.in",
        full_name="Initial Name",
        password="StrongPassword2026",
    )
    other = register_user(
        db_path,
        username="ob.other",
        email="ob.other@example.in",
        full_name="Other User",
        password="StrongPassword2026",
    )

    # Fresh user has onboarding_completed == False
    prof0 = get_user_career_profile(db_path, actor=owner, target_user_id=owner.id)
    assert prof0["onboarding_completed"] is False
    assert prof0["onboarding_user_type"] is None

    # Cross-user RBAC block
    with pytest.raises(AuthorizationError):
        complete_user_onboarding(
            db_path,
            actor=other,
            target_user_id=owner.id,
            full_name="Hijack Name",
            user_type="College Student",
        )

    # Invalid option rejected
    with pytest.raises(ValueError, match="Unsupported onboarding"):
        complete_user_onboarding(
            db_path,
            actor=owner,
            target_user_id=owner.id,
            full_name="Valid Name",
            user_type="Invalid Persona",
        )

    # Valid completion saves entered name + College Student + marks completed permanently
    prof1 = complete_user_onboarding(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        full_name="Aarav Sharma",
        user_type="College Student",
    )
    assert prof1["onboarding_completed"] is True
    assert prof1["onboarding_user_type"] == "College Student"
    assert prof1["experience_level"] == "student"

    updated_user = get_user_by_id(db_path, owner.id)
    assert updated_user is not None and updated_user.full_name == "Aarav Sharma"

    # Mapping check for Working Professional -> mid
    prof2 = complete_user_onboarding(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        full_name="Aarav Sharma",
        user_type="Working Professional",
    )
    assert prof2["onboarding_user_type"] == "Working Professional"
    assert prof2["experience_level"] == "mid"


def test_onboarding_app_routing_does_not_repeat_after_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "ob_route.db"
    init_database(db_path)
    user = register_user(
        db_path,
        username="ob.flow",
        email="ob.flow@example.in",
        full_name="Priya Nair",
        password="StrongPassword2026",
    )

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    # Explicitly trigger onboarding -> renders without mounting dashboard yet
    at = AppTest.from_file(APP_FILE, default_timeout=20)
    at.session_state["careerlens_user_id"] = user.id
    at.session_state["careerlens_session_portal"] = "user"
    at.session_state["_cl_force_onboarding"] = True
    at.run()
    assert len(at.exception) == 0
    # During onboarding, Dashboard headline is NOT rendered yet
    assert not any("Welcome back" in str(m.value) for m in at.markdown)

    # Complete onboarding via dispatcher -> user is permanently marked completed
    ok = dispatch_onboarding_submission(
        db_path,
        user,
        {"action": "complete", "full_name": "Priya Menon", "user_type": "School Student"},
        session=dict(at.session_state),
    )
    assert ok is True

    # Subsequent app run goes straight to Dashboard even with _cl_force_onboarding set!
    at2 = AppTest.from_file(APP_FILE, default_timeout=20)
    at2.session_state["careerlens_user_id"] = user.id
    at2.session_state["careerlens_session_portal"] = "user"
    at2.session_state["_cl_seen_auth_splash"] = True
    at2.session_state["_cl_dash_boot_done"] = True
    at2.session_state["_cl_force_onboarding"] = True
    at2.run()
    assert len(at2.exception) == 0
    md_all = "\n".join(str(m.value) for m in at2.markdown)
    side_all = "\n".join(str(m.value) for m in at2.sidebar.markdown)
    assert "Welcome back" in md_all
    assert "Priya Menon" in side_all
