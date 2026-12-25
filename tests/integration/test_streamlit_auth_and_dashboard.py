"""Integration tests for Streamlit navigation, Module 1 Auth, and Module 2 Dashboard."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import (
    activate_dataset_version,
    stage_dataset_bundle,
)
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import get_resume_extraction
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.providers.adzuna import AdzunaIndiaProvider
from careerlens.providers.base import JobSearchQuery
from careerlens.providers.manager import JobSearchManager
from careerlens.security.auth import AuthorizationError, authenticate_user, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]
APP_FILE = str(PROJECT_ROOT / "app.py")


def _all_markdown_text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown]
    parts.extend(i.value for i in at.info)
    parts.extend(e.value for e in at.error)
    parts.extend(s.value for s in at.success)
    parts.extend(w.value for w in at.warning)
    return "\n".join(parts)


def test_auth_registration_dashboard_signout_and_login_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify full AppTest lifecycle: auth -> register -> dashboard -> signout -> login."""
    db_path = tmp_path / "ui_flow.db"
    init_database(db_path)
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    from views.auth_view import dispatch_auth_submission

    at = AppTest.from_file(APP_FILE, default_timeout=15)
    at.run()
    assert len(at.exception) == 0
    assert len(at.tabs) == 0

    # 1. Verify dispatcher rejects unaccepted terms & weak password cleanly
    fake_state: dict[str, object] = {}
    res_terms = dispatch_auth_submission(
        db_path,
        {
            "action": "register",
            "full_name": "Rohan Sharma",
            "username": "rohan.sharma",
            "email": "rohan@example.in",
            "password": "StrongPass2026",
            "confirm_password": "StrongPass2026",
            "terms_accepted": False,
        },
        session=fake_state,
    )
    assert res_terms.authenticated is False and res_terms.status_kind == "error"

    res_weak = dispatch_auth_submission(
        db_path,
        {
            "action": "register",
            "full_name": "Rohan Sharma",
            "username": "rohan.sharma",
            "email": "rohan@example.in",
            "password": "weak",
            "confirm_password": "weak",
            "terms_accepted": True,
        },
        session=fake_state,
    )
    assert res_weak.authenticated is False and res_weak.status_kind == "error"

    # 2. Valid registration -> authenticated standard user -> AppTest enters Dashboard
    res_reg = dispatch_auth_submission(
        db_path,
        {
            "action": "register",
            "full_name": "Rohan Sharma",
            "username": "rohan.sharma",
            "email": "rohan@example.in",
            "password": "StrongPass2026",
            "confirm_password": "StrongPass2026",
            "terms_accepted": True,
        },
        session=fake_state,
    )
    assert res_reg.authenticated is True and res_reg.user is not None

    at.session_state["careerlens_user_id"] = res_reg.user.id
    at.session_state["careerlens_session_portal"] = "user"
    at.run()
    assert len(at.exception) == 0
    dash_text = _all_markdown_text(at)
    side_text = "\n".join(m.value for m in at.sidebar.markdown)
    assert "Welcome back" in dash_text
    assert "Rohan Sharma" in side_text
    assert not any("cl-welcome-title" in m.value and "Rohan Sharma" in m.value for m in at.markdown)
    assert "No cached external job listings stored yet" in dash_text

    # 3. Sign out clears session state and returns cleanly to Unified Split-Screen Auth
    at.sidebar.button(key="cl_sidebar_sign_out").click().run()
    assert len(at.exception) == 0
    assert "careerlens_user_id" not in at.session_state

    # 4. Wrong password fails with generic error
    res_bad = dispatch_auth_submission(
        db_path,
        {"action": "login", "identifier": "rohan.sharma", "password": "WrongPass999"},
        session=fake_state,
    )
    assert res_bad.authenticated is False
    assert "Invalid credentials." in res_bad.status_message

    # 5. Valid email login authenticates user for Dashboard cleanly
    res_ok = dispatch_auth_submission(
        db_path,
        {"action": "login", "identifier": "rohan@example.in", "password": "StrongPass2026"},
        session=fake_state,
    )
    assert res_ok.authenticated is True and res_ok.user is not None
    at.session_state["careerlens_user_id"] = res_ok.user.id
    at.session_state["careerlens_session_portal"] = "user"
    at.run()
    assert "Welcome back" in _all_markdown_text(at)
    assert "Rohan Sharma" in "\n".join(m.value for m in at.sidebar.markdown)


def test_account_password_change_and_populated_dashboard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Dashboard displays real matches, verified-only salaries, and IDOR guard."""
    db_path = tmp_path / "ui_populated.db"
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    init_database(db_path)

    bundle = validate_and_deduplicate_bundle(
        dataset_name="ESCO ICT + India IT Test",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-ui-test",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py-dev",
                "isco_group": "2512",
                "nco_2015_code": "2512.0101",
                "title": "Python Backend Developer",
                "alt_labels": ["Backend Engineer"],
                "description": "Build Python FastAPI and PostgreSQL web backend APIs.",
                "category_name": "Python Development",
                "source_attribution": "ESCO + India IT",
            }
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "alt_labels": ["Python 3"],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python programming language",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-sql",
                "preferred_label": "PostgreSQL",
                "alt_labels": ["Postgres"],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Relational SQL database",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-docker",
                "preferred_label": "Docker",
                "alt_labels": ["Docker Engine"],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Containerization platform",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-py-dev", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-py-dev", "skill_code": "sk-sql", "relation_type": "essential"},
            {
                "occupation_code": "occ-py-dev",
                "skill_code": "sk-docker",
                "relation_type": "optional",
            },
        ],
        strict_mode=True,
    )
    ingest_res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, ingest_res.dataset_version_id)

    owner = register_user(
        db_path,
        username="ananya.dev",
        email="ananya@example.in",
        full_name="Ananya Iyer",
        password="ValidUser2026",
    )
    other = register_user(
        db_path,
        username="vikram.ops",
        email="vikram@example.in",
        full_name="Vikram Nair",
        password="OtherUser2026",
    )

    resume_result = process_and_store_resume(
        db_path,
        uploads_dir,
        actor=owner,
        filename="ananya_resume.txt",
        content=(
            b"Ananya Iyer\nEducation: B.Tech Computer Science\n"
            b"Experience: 2 years building Python and FastAPI backend APIs with PostgreSQL."
        ),
    )

    # Verify get_resume_extraction enforces IDOR defense
    own_ext = get_resume_extraction(db_path, actor=owner, resume_id=resume_result.resume_id)
    assert own_ext is not None
    assert len(own_ext["extracted_skills"]) >= 2
    with pytest.raises(AuthorizationError):
        get_resume_extraction(db_path, actor=other, resume_id=resume_result.resume_id)

    # Populate 1 verified-salary vacancy and 1 predicted-salary vacancy via JobSearchManager
    prov_settings = load_settings(
        project_root=tmp_path,
        environ={"ADZUNA_APP_ID": "id1", "ADZUNA_APP_KEY": "key1"},
    )

    def _adzuna_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            json={
                "count": 2,
                "results": [
                    {
                        "id": "ui-ad-1",
                        "title": "Python Backend Developer",
                        "description": "FastAPI services",
                        "redirect_url": "https://www.adzuna.in/land/ad/1",
                        "company": {"display_name": "Bengaluru Tech"},
                        "location": {"display_name": "Bangalore, Karnataka"},
                        "salary_min": 1200000.0,
                        "salary_max": 1800000.0,
                        "salary_is_predicted": 0,
                    },
                    {
                        "id": "ui-ad-2",
                        "title": "Cloud Support Engineer",
                        "description": "Linux support",
                        "redirect_url": "https://www.adzuna.in/land/ad/2",
                        "company": {"display_name": "Pune IT"},
                        "location": {"display_name": "Pune, Maharashtra"},
                        "salary_min": 750000.0,
                        "salary_max": 950000.0,
                        "salary_is_predicted": 1,
                    },
                ],
            },
        )

    mgr = JobSearchManager(
        prov_settings,
        providers={
            "adzuna": AdzunaIndiaProvider(
                prov_settings,
                transport=httpx.MockTransport(_adzuna_handler),
            )
        },
    )
    mgr.search_jobs(
        db_path,
        JobSearchQuery(keywords="Python", location="Bengaluru"),
        provider_mode="adzuna",
    )

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    from views.auth_view import dispatch_auth_submission

    auth_res = dispatch_auth_submission(
        db_path,
        {"action": "login", "identifier": "ananya.dev", "password": "ValidUser2026"},
        session={},
    )
    assert auth_res.authenticated and auth_res.user is not None

    at = AppTest.from_file(APP_FILE, default_timeout=15)
    at.session_state["careerlens_user_id"] = auth_res.user.id
    at.session_state["careerlens_session_portal"] = "user"
    at.run()

    rendered = _all_markdown_text(at)
    assert len(at.exception) == 0
    assert "Welcome back" in rendered
    assert "Ananya Iyer" in "\n".join(m.value for m in at.sidebar.markdown)
    assert "Python Backend Developer" in rendered
    assert "INR 1,200,000 - 1,800,000 (annual, verified)" in rendered
    assert "750,000" not in rendered
    assert "Salary not verified / omitted" in rendered
    assert "not a hiring probability" in rendered

    # Test Account & Password page callable with active user session
    acct_script = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.auth_view import render_account_page
render_account_page()
""",
        default_timeout=15,
    )
    acct_script.session_state["careerlens_user_id"] = owner.id
    acct_script.run()
    assert len(acct_script.exception) == 0
    assert "Ananya Iyer" in _all_markdown_text(acct_script)

    acct_script.text_input(key="cl_cp_current").set_value("ValidUser2026")
    acct_script.text_input(key="cl_cp_new").set_value("UpdatedPass2026")
    acct_script.text_input(key="cl_cp_confirm").set_value("UpdatedPass2026")
    [b for b in acct_script.button if b.label == "Update Password"][0].click().run()
    assert any("Password updated successfully" in s.value for s in acct_script.success)

    reauthed = authenticate_user(db_path, identifier="ananya.dev", password="UpdatedPass2026")
    assert reauthed.id == owner.id


def test_auth_restart_persistence_normalization_and_empty_db_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify rerun/restart login persistence, @/email normalization, and empty-DB messaging."""
    from views.auth_view import dispatch_auth_submission

    # 1. Empty fresh database surfaces non-enumerating Invalid credentials + Cloud guidance
    empty_db = tmp_path / "empty_ephemeral.db"
    init_database(empty_db)
    empty_res = dispatch_auth_submission(
        empty_db,
        {"action": "login", "identifier": "missing.user", "password": "SomePass2026"},
        session={},
    )
    assert empty_res.authenticated is False
    assert "Invalid credentials." in empty_res.status_message
    assert "No user accounts exist" in empty_res.status_message

    # 2. Persistent DB survives schema re-init and fresh AppTest session restart
    db_path = tmp_path / "restart_persist.db"
    init_database(db_path)
    reg_res = dispatch_auth_submission(
        db_path,
        {
            "action": "register",
            "full_name": "Siddharth Roy",
            "username": "Sid.Roy",
            "email": "Sid.Roy@Example.IN",
            "password": "StrongSidPass1",
            "confirm_password": "StrongSidPass1",
            "terms_accepted": True,
        },
        session={},
    )
    assert reg_res.authenticated is True and reg_res.user is not None

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    # Rerun while signed in
    at_first = AppTest.from_file(APP_FILE, default_timeout=15)
    at_first.session_state["careerlens_user_id"] = reg_res.user.id
    at_first.session_state["careerlens_session_portal"] = "user"
    at_first.run()
    at_first.run()
    assert not at_first.exception
    assert "Siddharth Roy" in "\n".join(m.value for m in at_first.sidebar.markdown)

    # Simulated restart against the same DB
    init_database(db_path)
    for ident in ("sid.roy", "  @Sid.Roy ", "SID.ROY@EXAMPLE.IN"):
        ok_res = dispatch_auth_submission(
            db_path,
            {"action": "login", "identifier": ident, "password": "StrongSidPass1"},
            session={},
        )
        assert ok_res.authenticated is True
        assert ok_res.user is not None
        assert ok_res.user.id == reg_res.user.id

    bad_res = dispatch_auth_submission(
        db_path,
        {"action": "login", "identifier": "sid.roy", "password": "WrongSidPass9"},
        session={},
    )
    assert bad_res.authenticated is False
    assert bad_res.status_message == "Invalid credentials."

    at_restarted = AppTest.from_file(APP_FILE, default_timeout=15)
    at_restarted.session_state["careerlens_user_id"] = reg_res.user.id
    at_restarted.session_state["careerlens_session_portal"] = "user"
    at_restarted.run()
    assert not at_restarted.exception
    assert "Welcome back" in _all_markdown_text(at_restarted)

    # 3. Verify [storage] db_path secret config is honored by load_settings
    sec_file = tmp_path / "secrets.toml"
    custom_db = tmp_path / "cloud_custom.db"
    sec_file.write_text(
        f'[storage]\ndb_path = "{custom_db.as_posix()}"\n',
        encoding="utf-8",
    )
    loaded = load_settings(project_root=tmp_path, secrets_file=sec_file, environ={})
    assert loaded.db_path == custom_db.resolve()


def test_auth_postgres_empty_db_and_count_error_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Postgres empty-DB login prompt distinguishes Postgres from SQLite and avoids false 0s."""
    from contextlib import contextmanager

    from careerlens.config import load_settings
    from careerlens.security import auth as auth_mod
    from views import auth_view

    pg_settings = load_settings(
        project_root=tmp_path,
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_BACKEND": "postgres",
            "CAREERLENS_DB_URL": "postgresql://careerlens_app_user:pw@localhost:5432/postgres",
        },
    )

    monkeypatch.setattr(
        auth_view,
        "authenticate_user",
        lambda *_a, **_kw: (_ for _ in ()).throw(auth_mod.AuthenticationError("Invalid credentials.")),
    )

    # Case 1: Postgres reports 0 users -> displays PostgreSQL-specific empty-DB guidance
    class _ZeroUsersCursor:
        def fetchone(self) -> dict[str, int]:
            return {"user_count": 0}

    class _ZeroUsersConn:
        def execute(self, _sql: str, _params: tuple[Any, ...] = ()) -> _ZeroUsersCursor:
            return _ZeroUsersCursor()

    @contextmanager
    def _ok_tx(*_a: Any, **_kw: Any):
        yield _ZeroUsersConn()

    monkeypatch.setattr(auth_mod, "transaction", _ok_tx)
    assert auth_mod.count_registered_users(pg_settings) == 0

    res_empty = auth_view.dispatch_auth_submission(
        pg_settings,
        {"action": "login", "identifier": "missing.user", "password": "SomePass2026"},
        session={},
        settings=pg_settings,
    )
    assert res_empty.authenticated is False
    assert "PostgreSQL database yet" in res_empty.status_message
    assert "ephemeral Cloud storage" not in res_empty.status_message

    # Case 2: Postgres count lookup fails -> returns -1 and avoids false empty-DB claim
    @contextmanager
    def _failing_tx(*_a: Any, **_kw: Any):
        raise RuntimeError("transient connection error")
        yield  # pragma: no cover

    monkeypatch.setattr(auth_mod, "transaction", _failing_tx)
    assert auth_mod.count_registered_users(pg_settings) == -1

    res_err = auth_view.dispatch_auth_submission(
        pg_settings,
        {"action": "login", "identifier": "existing.user", "password": "SomePass2026"},
        session={},
        settings=pg_settings,
    )
    assert res_err.authenticated is False
    assert res_err.status_message == "Invalid credentials."


def test_login_page_renders_first_even_when_database_is_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """App cold-start and auth submissions render the login UI cleanly if DB is down."""
    import psycopg
    import streamlit as st

    from careerlens.config import load_settings
    from careerlens.ui import runtime as runtime_mod
    from views import auth_view

    st.cache_resource.clear()
    st.cache_data.clear()

    secret_pw = "SuperSecretPgPass99!"
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    monkeypatch.setenv("CAREERLENS_DB_BACKEND", "postgres")
    monkeypatch.setenv(
        "CAREERLENS_DB_URL",
        f"postgresql://careerlens_app_user:{secret_pw}@127.0.0.1:59999/postgres",
    )
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("CAREERLENS_BACKUPS_DIR", str(tmp_path / "backups"))

    monkeypatch.setattr(
        runtime_mod,
        "init_database",
        lambda _target: (_ for _ in ()).throw(
            psycopg.OperationalError(f"connection failed password={secret_pw}")
        ),
    )

    try:
        at = AppTest.from_file(APP_FILE, default_timeout=20)
        at.run()
        assert not at.exception
        db_err = str(at.session_state["_cl_db_error"] or "")
        assert "temporarily unavailable" in db_err.lower()
        assert secret_pw not in db_err
        assert len(at.tabs) == 0

        # Submitting login during DB outage returns clean error result instead of crashing
        pg_settings = load_settings(project_root=tmp_path)
        monkeypatch.setattr(
            auth_view,
            "authenticate_user",
            lambda *_a, **_kw: (_ for _ in ()).throw(
                psycopg.OperationalError(f"timeout password={secret_pw}")
            ),
        )
        out = auth_view.dispatch_auth_submission(
            pg_settings,
            {"action": "login", "identifier": "student", "password": "SomePassword123!"},
            session={},
            settings=pg_settings,
        )
        assert out.authenticated is False
        assert out.status_kind == "error"
        assert "temporarily unavailable" in out.status_message.lower()
        assert secret_pw not in out.status_message
    finally:
        st.cache_resource.clear()
        st.cache_data.clear()


def test_db_error_banner_preserved_and_recovers_after_init_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DB_ERROR_SESSION_KEY survives into render_auth_page and clears on recovery rerun."""
    import psycopg
    import streamlit as st

    from careerlens.db.schema import init_database
    from careerlens.ui import runtime as runtime_mod
    from views import auth_view

    st.cache_resource.clear()
    st.cache_data.clear()

    db_path = tmp_path / "recover_after_outage.db"
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("CAREERLENS_BACKUPS_DIR", str(tmp_path / "backups"))

    # 1. Transient failure in load_active_dataset_cached after init succeeds must reach login UI
    captured_props: dict[str, Any] = {}
    monkeypatch.setattr(
        auth_view,
        "_careerlens_auth_component",
        lambda **kwargs: (captured_props.update(kwargs), None)[1],
    )
    monkeypatch.setattr(
        runtime_mod,
        "get_active_dataset_metadata",
        lambda _target: (_ for _ in ()).throw(
            psycopg.OperationalError("transient dataset query failure")
        ),
    )

    try:
        at_transient = AppTest.from_file(APP_FILE, default_timeout=20)
        at_transient.run()
        assert not at_transient.exception
        assert str(at_transient.session_state["_cl_db_error"] or "") != ""
        assert captured_props.get("status_kind") == "error"
        assert "temporarily unavailable" in str(captured_props.get("status_message") or "").lower()

        # 2. Failed init_database must not be cached; subsequent rerun clears _cl_db_error cleanly
        st.cache_resource.clear()
        st.cache_data.clear()
        captured_props.clear()

        should_fail = {"flag": True}
        real_init = init_database

        def _flaky_init(target: Any) -> None:
            if should_fail["flag"]:
                raise psycopg.OperationalError("startup outage")
            real_init(target)

        monkeypatch.setattr(runtime_mod, "init_database", _flaky_init)
        monkeypatch.setattr(runtime_mod, "get_active_dataset_metadata", lambda _target: None)

        at_recover = AppTest.from_file(APP_FILE, default_timeout=20)
        at_recover.run()
        assert not at_recover.exception
        assert "temporarily unavailable" in str(at_recover.session_state["_cl_db_error"]).lower()
        assert captured_props.get("status_kind") == "error"

        should_fail["flag"] = False
        captured_props.clear()
        at_recover.run()
        assert not at_recover.exception
        assert "_cl_db_error" not in at_recover.session_state
        assert captured_props.get("status_kind") == "info"
        assert "No user accounts exist" in str(captured_props.get("status_message") or "")
    finally:
        st.cache_resource.clear()
        st.cache_data.clear()


def test_registration_and_recovery_handle_database_outage_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Registration and password-recovery submissions fail cleanly without leaking secrets."""
    import psycopg

    from careerlens.config import load_settings
    from views import auth_view

    secret_pw = "SuperSecretPgPass99!"
    pg_settings = load_settings(
        project_root=tmp_path,
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_BACKEND": "postgres",
            "CAREERLENS_DB_URL": (
                f"postgresql://careerlens_app_user:{secret_pw}@127.0.0.1:59999/postgres"
            ),
        },
    )

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise psycopg.OperationalError(f"db down password={secret_pw}")

    monkeypatch.setattr(auth_view, "register_user", _boom)
    monkeypatch.setattr(auth_view, "get_system_settings_map", _boom)
    monkeypatch.setattr(auth_view, "request_password_reset_otp", _boom)
    monkeypatch.setattr(auth_view, "verify_password_reset_otp", _boom)
    monkeypatch.setattr(auth_view, "complete_otp_password_reset", _boom)
    monkeypatch.setattr(auth_view, "redeem_password_reset_token", _boom)

    cases = (
        (
            "register",
            {
                "action": "register",
                "full_name": "Test Student",
                "username": "teststudent",
                "email": "teststudent@example.in",
                "password": "ValidPassword123!",
                "confirm_password": "ValidPassword123!",
                "terms_accepted": True,
            },
            "register",
        ),
        (
            "recover",
            {"action": "recover_request_otp", "email": "teststudent@example.in"},
            "recover",
        ),
        (
            "recover",
            {"action": "recover_verify_otp", "otp_code": "123456"},
            "recover",
        ),
        (
            "recover",
            {
                "action": "recover_complete_otp",
                "new_password": "NewPassword456!",
                "confirm_password": "NewPassword456!",
            },
            "recover",
        ),
        (
            "recover",
            {
                "action": "recover",
                "identifier": "teststudent",
                "token": "tok_dummy",
                "new_password": "NewPassword456!",
                "confirm_password": "NewPassword456!",
            },
            "recover",
        ),
    )

    for start_mode, payload, expected_mode in cases:
        state: dict[str, Any] = {"cl_auth_view_mode": start_mode}
        res = auth_view.dispatch_auth_submission(
            pg_settings,
            payload,
            session=state,
            settings=pg_settings,
        )
        assert res.authenticated is False
        assert res.mode == expected_mode
        assert res.status_kind == "error"
        assert "temporarily unavailable" in res.status_message.lower()
        assert secret_pw not in res.status_message
        assert state["_cl_db_error"] == res.status_message
