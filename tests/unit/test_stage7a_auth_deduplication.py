"""Stage 7-A tests: strictly same-rerun auth deduplication & session timeout TTL cache."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import careerlens.db.admin_ops as admin_ops
import careerlens.ui.runtime as rt
from careerlens.db.schema import init_database
from careerlens.security.auth import register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _make_user(
    db_path: Path,
    *,
    username: str = "s7a_user",
    email: str = "s7a@example.in",
    is_admin: bool = False,
) -> Any:
    user = register_user(
        db_path,
        username=username,
        full_name="Stage 7A User",
        email=email,
        password="StrongPassword!123",
    )
    if is_admin:
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE users SET role = 'admin', approval_status = 'approved' WHERE id = ?;", (user.id,))
        conn.commit()
        conn.close()
        user = user.model_copy(update={"role": "admin", "approval_status": "approved"})
    return user


def _clear_st_session() -> None:
    st.session_state.clear()


def test_same_rerun_auth_reuse_and_fresh_next_rerun(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_user_by_id runs once per scoped rerun, fresh on every new rerun, and always outside scope."""
    db_path = tmp_path / "s7a.db"
    init_database(db_path)
    user = _make_user(db_path)
    admin_ops.clear_session_timeout_cache()
    _clear_st_session()

    calls = 0
    orig_get_user = rt.get_user_by_id

    def _spy(target: Any, uid: int) -> Any:
        nonlocal calls
        calls += 1
        return orig_get_user(target, uid)

    monkeypatch.setattr(rt, "get_user_by_id", _spy)
    st.session_state[rt.SESSION_USER_ID_KEY] = user.id
    st.session_state[rt.SESSION_PORTAL_KEY] = "user"
    st.session_state[rt.SESSION_LAST_ACTIVITY_KEY] = datetime.now(UTC).isoformat(timespec="seconds")

    # Rerun 1: get_current_user + require_page_access + second require_page_access -> 1 DB lookup
    with rt.begin_auth_request_scope():
        u1 = rt.get_current_user(db_path)
        u2 = rt.require_page_access(db_path, allowed_roles=("user", "admin"), resource="dashboard")
        u3 = rt.require_page_access(db_path, allowed_roles=("user", "admin"), resource="settings")
        assert u1 is not None and u2 is not None and u3 is not None
        assert u1.id == u2.id == u3.id == user.id
        assert calls == 1

    # Rerun 2: brand-new scope MUST perform fresh validation
    with rt.begin_auth_request_scope():
        u4 = rt.get_current_user(db_path)
        assert u4 is not None and u4.id == user.id
        assert calls == 2

    # Outside any request scope: NEVER reuses cached user
    u5 = rt.get_current_user(db_path)
    u6 = rt.get_current_user(db_path)
    assert u5 is not None and u6 is not None
    assert calls == 4

    # Scope always resets even on exception (e.g., Streamlit StopException/RerunException)
    with pytest.raises(RuntimeError, match="boom"):
        with rt.begin_auth_request_scope():
            assert rt.get_current_user(db_path) is not None
            assert calls == 5
            raise RuntimeError("boom")
    assert rt.get_current_user(db_path) is not None
    assert calls == 6

    # Bool user ID is strictly rejected
    st.session_state[rt.SESSION_USER_ID_KEY] = True
    with rt.begin_auth_request_scope():
        assert rt.get_current_user(db_path) is None


def test_inactive_unapproved_expired_role_portal_and_logout_enforced(
    tmp_path: Path,
) -> None:
    """All security checks remain strictly enforced across reruns and within the same rerun."""
    db_path = tmp_path / "s7a_sec.db"
    init_database(db_path)
    user = _make_user(db_path)
    admin_ops.clear_session_timeout_cache()
    _clear_st_session()

    st.session_state[rt.SESSION_USER_ID_KEY] = user.id
    st.session_state[rt.SESSION_PORTAL_KEY] = "user"
    st.session_state[rt.SESSION_LAST_ACTIVITY_KEY] = datetime.now(UTC).isoformat(timespec="seconds")

    # Role check still blocks cached normal user from admin-only pages in the same rerun
    with rt.begin_auth_request_scope():
        assert rt.get_current_user(db_path) is not None
        assert rt.require_page_access(db_path, allowed_roles=("admin",), resource="admin_panel") is None

    # Portal mismatch invalidates key and blocks immediately
    st.session_state[rt.SESSION_PORTAL_KEY] = "admin"
    with rt.begin_auth_request_scope():
        assert rt.get_current_user(db_path) is None
        assert rt.SESSION_USER_ID_KEY not in st.session_state

    # Inactive user blocked on next rerun
    st.session_state[rt.SESSION_USER_ID_KEY] = user.id
    st.session_state[rt.SESSION_PORTAL_KEY] = "user"
    st.session_state[rt.SESSION_LAST_ACTIVITY_KEY] = datetime.now(UTC).isoformat(timespec="seconds")
    with rt.begin_auth_request_scope():
        assert rt.get_current_user(db_path) is not None

    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE users SET is_active = 0 WHERE id = ?;", (user.id,))
    conn.commit()
    conn.close()
    with rt.begin_auth_request_scope():
        assert rt.get_current_user(db_path) is None

    # Re-activate as pending approval -> still blocked
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE users SET is_active = 1, approval_status = 'pending' WHERE id = ?;",
        (user.id,),
    )
    conn.commit()
    conn.close()
    st.session_state[rt.SESSION_USER_ID_KEY] = user.id
    st.session_state[rt.SESSION_PORTAL_KEY] = "user"
    st.session_state[rt.SESSION_LAST_ACTIVITY_KEY] = datetime.now(UTC).isoformat(timespec="seconds")
    with rt.begin_auth_request_scope():
        assert rt.get_current_user(db_path) is None

    # Re-approve then test session expiry
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE users SET approval_status = 'approved' WHERE id = ?;", (user.id,))
    conn.commit()
    conn.close()
    st.session_state[rt.SESSION_USER_ID_KEY] = user.id
    st.session_state[rt.SESSION_PORTAL_KEY] = "user"
    st.session_state[rt.SESSION_LAST_ACTIVITY_KEY] = (
        datetime.now(UTC) - timedelta(minutes=120)
    ).isoformat(timespec="seconds")
    with rt.begin_auth_request_scope():
        assert rt.get_current_user(db_path) is None
        assert rt.SESSION_USER_ID_KEY not in st.session_state

    # sign_out_session clears request scope immediately mid-rerun
    st.session_state[rt.SESSION_USER_ID_KEY] = user.id
    st.session_state[rt.SESSION_PORTAL_KEY] = "user"
    st.session_state[rt.SESSION_LAST_ACTIVITY_KEY] = datetime.now(UTC).isoformat(timespec="seconds")
    with rt.begin_auth_request_scope():
        valid_u = rt.get_current_user(db_path)
        assert valid_u is not None
        rt.sign_out_session(db_path, valid_u)
        assert rt.get_current_user(db_path) is None


def test_session_timeout_ttl_cache_and_admin_invalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Timeout setting uses short TTL cache and invalidates immediately on admin update."""
    db_path = tmp_path / "s7a_timeout.db"
    init_database(db_path)
    admin = _make_user(db_path, username="s7a_admin", email="admin@example.in", is_admin=True)
    user = _make_user(db_path, username="s7a_std", email="std@example.in", is_admin=False)
    admin_ops.clear_session_timeout_cache()
    _clear_st_session()

    tx_reads = 0
    orig_tx = admin_ops.transaction

    def _spy_tx(*args: Any, **kwargs: Any) -> Any:
        nonlocal tx_reads
        if kwargs.get("read_only"):
            tx_reads += 1
        return orig_tx(*args, **kwargs)

    monkeypatch.setattr(admin_ops, "transaction", _spy_tx)

    # First read hits DB, second read within TTL hits cache
    assert admin_ops.get_session_timeout_minutes(db_path) == 60
    assert admin_ops.get_session_timeout_minutes(db_path) == 60
    assert tx_reads == 1

    # Admin updates timeout to 10 minutes -> invalidates cache immediately
    admin_ops.update_system_setting(
        db_path,
        actor=admin,
        setting_key="session_timeout_minutes",
        setting_value="10",
    )
    assert admin_ops.get_session_timeout_minutes(db_path) == 10
    assert tx_reads == 2

    # User with activity 15 mins ago is now expired immediately
    st.session_state[rt.SESSION_USER_ID_KEY] = user.id
    st.session_state[rt.SESSION_PORTAL_KEY] = "user"
    st.session_state[rt.SESSION_LAST_ACTIVITY_KEY] = (
        datetime.now(UTC) - timedelta(minutes=15)
    ).isoformat(timespec="seconds")
    with rt.begin_auth_request_scope():
        assert rt.get_current_user(db_path) is None

    # After TTL expires, cache re-reads DB
    now_holder = [1000.0]
    monkeypatch.setattr(admin_ops.time, "monotonic", lambda: now_holder[0])
    admin_ops.clear_session_timeout_cache()
    assert admin_ops.get_session_timeout_minutes(db_path) == 10
    assert tx_reads == 3
    now_holder[0] = 1061.0
    assert admin_ops.get_session_timeout_minutes(db_path) == 10
    assert tx_reads == 4


def test_app_py_validates_user_once_per_rerun_and_fresh_on_next(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full app.py rerun calls get_user_by_id once and re-validates freshly on rerun #2."""
    db_path = tmp_path / "s7a_app.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    init_database(db_path)
    user = _make_user(db_path)
    admin_ops.clear_session_timeout_cache()

    calls = 0
    orig_get_user = rt.get_user_by_id

    def _spy(target: Any, uid: int) -> Any:
        nonlocal calls
        calls += 1
        return orig_get_user(target, uid)

    monkeypatch.setattr(rt, "get_user_by_id", _spy)
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(uploads))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=25)
    at.session_state[rt.SESSION_USER_ID_KEY] = user.id
    at.session_state[rt.SESSION_PORTAL_KEY] = "user"
    at.session_state[rt.SESSION_LAST_ACTIVITY_KEY] = datetime.now(UTC).isoformat(timespec="seconds")
    at.run()
    assert not at.exception
    assert calls == 1

    # Second rerun performs fresh DB validation
    at.run()
    assert not at.exception
    assert calls == 2
