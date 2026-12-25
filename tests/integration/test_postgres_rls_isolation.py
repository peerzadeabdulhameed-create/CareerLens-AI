"""Live PostgreSQL Row Level Security (RLS) isolation verification tests."""

from __future__ import annotations

import os
import uuid

import pytest

from careerlens.config import load_settings
from careerlens.db.connection import DbContext, get_connection, transaction
from careerlens.db.repositories import complete_user_onboarding, load_resume_bundle
from careerlens.db.schema import init_database
from careerlens.security.auth import (
    AuthorizationError,
    change_password,
    record_auth_event,
    register_user,
)


def _pg_settings_or_skip():
    psycopg = pytest.importorskip("psycopg")
    pg_url = os.environ.get("CAREERLENS_TEST_PG_URL", "").strip()
    if not pg_url:
        pytest.skip("Set CAREERLENS_TEST_PG_URL to execute live PostgreSQL RLS tests.")
    return psycopg, load_settings(
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_BACKEND": "postgres",
            "CAREERLENS_DB_URL": pg_url,
            "CAREERLENS_DB_OWNER_URL": os.environ.get("CAREERLENS_TEST_PG_OWNER_URL", pg_url),
        }
    )


def test_postgres_rls_user_isolation_and_reset_table_denial() -> None:
    """Verify FORCE RLS, append-only tables, user column locks, and scoped auth_events on PG."""
    psycopg, settings = _pg_settings_or_skip()
    init_database(settings)

    s1 = uuid.uuid4().hex[:8]
    u1 = register_user(
        settings,
        username=f"rls1_{s1}",
        email=f"rls1_{s1}@example.in",
        full_name="RLS One",
        password="StrongPassword123!",
        require_manual_approval=False,
    )
    u2 = register_user(
        settings,
        username=f"rls2_{s1}",
        email=f"rls2_{s1}@example.in",
        full_name="RLS Two",
        password="StrongPassword123!",
        require_manual_approval=False,
    )

    with transaction(settings, context=DbContext(user_id=u1.id, role="user")) as conn1:
        visible_u1 = conn1.execute("SELECT user_id FROM user_privacy_preferences;").fetchall()
        assert {int(r["user_id"]) for r in visible_u1} == {u1.id}

    with transaction(settings, context=DbContext(user_id=u2.id, role="user")) as conn2:
        visible_u2 = conn2.execute("SELECT user_id FROM user_privacy_preferences;").fetchall()
        assert {int(r["user_id"]) for r in visible_u2} == {u2.id}

    # Direct access to password_reset_tokens must be denied under table grants/RLS
    conn_tok = get_connection(
        settings, read_only=True, context=DbContext(user_id=u1.id, role="user")
    )
    try:
        try:
            rows = conn_tok.execute("SELECT id FROM password_reset_tokens;").fetchall()
            assert rows == []
        except psycopg.errors.InsufficientPrivilege:
            pass
    finally:
        conn_tok.close()

    # Legitimate user self-service: onboarding profile name update and self-password change work
    complete_user_onboarding(
        settings,
        actor=u1,
        target_user_id=u1.id,
        full_name="RLS One Updated",
        user_type="College Student",
    )
    change_password(
        settings,
        user_id=u1.id,
        current_password="StrongPassword123!",
        new_password="StrongerPassword456!",
    )

    # Self-scoped logout auth_event succeeds; cross-user forgery and history mutation fail
    record_auth_event(
        settings,
        user_id=u1.id,
        identifier=u1.username,
        portal="user",
        event_type="logout",
        status="success",
        context=DbContext(user_id=u1.id, role="user"),
    )
    with pytest.raises(psycopg.Error):
        with transaction(settings, context=DbContext(user_id=u1.id, role="user")) as bad_ev:
            bad_ev.execute(
                "INSERT INTO auth_events ("
                "user_id, identifier_masked, portal, event_type, status, reason"
                ") VALUES (?, 'forged', 'user', 'logout', 'success', '');",
                (u2.id,),
            )

    # Privileged user columns and shared vacancy/cache writes must fail for ordinary users
    with pytest.raises(psycopg.Error):
        with transaction(settings, context=DbContext(user_id=u1.id, role="user")) as bad_u:
            bad_u.execute("UPDATE users SET role = 'admin' WHERE id = ?;", (u1.id,))
    with pytest.raises(psycopg.Error):
        with transaction(settings, context=DbContext(user_id=u1.id, role="user")) as bad_mfa:
            bad_mfa.execute(
                "UPDATE users SET approval_status = 'suspended' WHERE id = ?;", (u1.id,)
            )
    with pytest.raises(psycopg.Error):
        with transaction(settings, context=DbContext(user_id=u1.id, role="user")) as bad_vac:
            bad_vac.execute("DELETE FROM job_search_cache;")


def test_postgres_rls_load_resume_bundle_isolation() -> None:
    """Verify load_resume_bundle respects PostgreSQL FORCE RLS and blocks cross-user reads."""
    _psycopg, settings = _pg_settings_or_skip()
    init_database(settings)

    suffix = uuid.uuid4().hex[:8]
    u1 = register_user(
        settings,
        username=f"p8rls1_{suffix}",
        email=f"p8rls1_{suffix}@example.in",
        full_name="P8 RLS One",
        password="StrongPassword123!",
        require_manual_approval=False,
    )
    u2 = register_user(
        settings,
        username=f"p8rls2_{suffix}",
        email=f"p8rls2_{suffix}@example.in",
        full_name="P8 RLS Two",
        password="StrongPassword123!",
        require_manual_approval=False,
    )

    with transaction(settings, context=DbContext(user_id=u1.id, role="user")) as conn:
        row = conn.execute(
            """
            INSERT INTO resumes (
                user_id, original_filename, stored_filename, file_ext,
                mime_type, file_size_bytes, sha256_hash, extracted_text,
                word_count, extraction_status, extraction_warnings_json, uploaded_at
            ) VALUES (?, 'rls.txt', ?, '.txt', 'text/plain', 12, 'sha', 'Python SQL', 2, 'success', '[]', NOW())
            RETURNING id;
            """,
            (u1.id, f"rls_{suffix}.txt"),
        ).fetchone()
        rid = int(row["id"])

    own = load_resume_bundle(settings, actor=u1, resume_id=rid)
    assert own["exists"] is True
    assert own["resume_text"] == "Python SQL"

    # Under FORCE RLS u2 either sees exists=False (filtered by RLS) or AuthorizationError.
    try:
        other = load_resume_bundle(settings, actor=u2, resume_id=rid)
    except AuthorizationError:
        pass
    else:
        assert other["exists"] is False
        assert other["resume_text"] is None
        assert other["extraction"] is None
        assert other["recommendations"] == []
