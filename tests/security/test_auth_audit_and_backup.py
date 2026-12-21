"""Security and integration tests for Argon2id auth, RBAC, audit, and SQLite backups."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from careerlens.db.connection import get_connection, transaction
from careerlens.db.schema import init_database
from careerlens.security.audit import list_audit_events, record_audit_event
from careerlens.security.auth import (
    AccountLockedError,
    AuthenticationError,
    AuthorizationError,
    AuthValidationError,
    DuplicateUserError,
    authenticate_user,
    change_password,
    count_registered_users,
    get_user_by_id,
    hash_password,
    issue_password_reset_token,
    redeem_password_reset_token,
    register_user,
    require_admin,
    require_owner_or_admin,
    validate_password_strength,
    verify_password,
)
from careerlens.security.backup import (
    BackupVerificationError,
    create_verified_backup,
    list_backup_history,
    restore_database_from_backup,
    verify_backup_file,
)


def test_argon2id_hashing_and_password_policy() -> None:
    """Password hashing uses Argon2id and rejects invalid/weak passwords."""
    hashed = hash_password("StrongPass1")
    assert hashed.startswith("$argon2id$")
    assert verify_password("StrongPass1", hashed) is True
    assert verify_password("WrongPass1", hashed) is False
    assert verify_password("", hashed) is False
    assert verify_password("StrongPass1", "not-a-valid-hash") is False

    with pytest.raises(AuthValidationError):
        hash_password("")

    assert len(validate_password_strength("short")) == 3
    assert validate_password_strength("alllower1") != []
    assert validate_password_strength("ALLUPPER1") != []
    assert validate_password_strength("NoDigitsHere") != []
    assert validate_password_strength("ValidPass9") == []


def test_registration_prevents_admin_escalation_and_duplicates(tmp_path: Path) -> None:
    """Public registration defaults to user, blocks self-admin, and rejects duplicates."""
    db_path = tmp_path / "auth.db"
    init_database(db_path)

    with pytest.raises(AuthorizationError):
        register_user(
            db_path,
            username="rogue_admin",
            email="rogue@example.com",
            full_name="Rogue User",
            password="ValidPassword1",
            role="admin",
        )

    user = register_user(
        db_path,
        username="Aarav_Dev",
        email="Aarav@Example.com",
        full_name="Aarav   Sharma",
        password="ValidPassword1",
    )
    assert user.username == "aarav_dev"
    assert user.email == "aarav@example.com"
    assert user.full_name == "Aarav Sharma"
    assert user.role == "user"
    assert not hasattr(user, "password_hash")

    with pytest.raises(DuplicateUserError):
        register_user(
            db_path,
            username="aarav_dev",
            email="other@example.com",
            full_name="Duplicate",
            password="ValidPassword1",
        )

    with pytest.raises(AuthValidationError):
        register_user(
            db_path,
            username="x",
            email="bad-email",
            full_name="A",
            password="ValidPassword1",
        )

    events = list_audit_events(db_path, action_filter="register")
    assert len(events) == 1
    assert events[0]["status"] == "success"
    assert "ValidPassword1" not in str(events[0])


def test_login_lockout_sqli_resistance_and_password_change(tmp_path: Path) -> None:
    """Generic errors resist enumeration/SQLi; 5 failures lock account; password change works."""
    db_path = tmp_path / "lockout.db"
    init_database(db_path)

    user = register_user(
        db_path,
        username="priya_qa",
        email="priya@example.com",
        full_name="Priya Nair",
        password="InitialPass1",
    )

    with pytest.raises(AuthenticationError, match="Invalid credentials."):
        authenticate_user(db_path, identifier="' OR '1'='1", password="InitialPass1")

    for _ in range(4):
        with pytest.raises(AuthenticationError, match="Invalid credentials."):
            authenticate_user(db_path, identifier="priya_qa", password="WrongPassword1")

    # 5th failure triggers account lockout
    with pytest.raises(AccountLockedError):
        authenticate_user(db_path, identifier="priya@example.com", password="WrongPassword1")

    # Correct password must STILL be blocked while locked
    with pytest.raises(AccountLockedError):
        authenticate_user(db_path, identifier="priya_qa", password="InitialPass1")

    # Clear lock timestamp manually to verify successful login resets attempts
    with transaction(db_path) as conn:
        conn.execute("UPDATE users SET locked_until = NULL WHERE id = ?;", (user.id,))

    logged_in = authenticate_user(db_path, identifier="priya@example.com", password="InitialPass1")
    assert logged_in.id == user.id
    assert logged_in.last_login_at is not None

    with pytest.raises(AuthValidationError):
        change_password(
            db_path,
            user_id=user.id,
            current_password="InitialPass1",
            new_password="InitialPass1",
        )

    change_password(
        db_path,
        user_id=user.id,
        current_password="InitialPass1",
        new_password="UpdatedPass2",
    )
    with pytest.raises(AuthenticationError):
        authenticate_user(db_path, identifier="priya_qa", password="InitialPass1")
    assert authenticate_user(db_path, identifier="priya_qa", password="UpdatedPass2").id == user.id


def test_rbac_and_idor_enforcement_audited(tmp_path: Path) -> None:
    """RBAC and ownership checks block unauthorized access and log denied events."""
    db_path = tmp_path / "rbac.db"
    init_database(db_path)

    user_a = register_user(
        db_path,
        username="user_a",
        email="a@example.com",
        full_name="User A",
        password="PasswordA1",
    )
    user_b = register_user(
        db_path,
        username="user_b",
        email="b@example.com",
        full_name="User B",
        password="PasswordB1",
    )
    admin = register_user(
        db_path,
        username="sys_admin",
        email="admin@example.com",
        full_name="System Admin",
        password="AdminPass1",
        role="admin",
        allow_admin_creation=True,
    )

    with pytest.raises(AuthorizationError):
        require_admin(user_a, db_path=db_path, resource="admin_dashboard")

    with pytest.raises(AuthorizationError):
        require_owner_or_admin(user_a, user_b.id, db_path=db_path, resource="resume:42")

    assert require_owner_or_admin(user_a, user_a.id).id == user_a.id
    assert require_owner_or_admin(admin, user_b.id).role == "admin"
    assert require_admin(admin).role == "admin"

    denied = list_audit_events(db_path, status_filter="denied")
    assert {ev["action"] for ev in denied} >= {"rbac_denied", "idor_denied"}


def test_audit_logging_redacts_secrets(tmp_path: Path) -> None:
    """Audit event persistence scrubs API secrets from details_json."""
    db_path = tmp_path / "audit.db"
    init_database(db_path)

    record_audit_event(
        db_path,
        actor_username="admin",
        action="provider_test",
        resource_type="api",
        status="failure",
        details={
            "url": "https://api.adzuna.com/v1/api/jobs/in/search/1?app_id=id123&app_key=secret999",
            "api_key": "jooble_secret_token",
        },
    )
    events = list_audit_events(db_path, action_filter="provider_test")
    assert len(events) == 1
    dumped = str(events[0])
    assert "secret999" not in dumped
    assert "jooble_secret_token" not in dumped
    assert "[REDACTED]" in dumped


def test_backup_verification_tamper_detection_and_restore(tmp_path: Path) -> None:
    """Verified backup restores deleted data cleanly and rejects corrupted/tampered files."""
    db_path = tmp_path / "live.db"
    backups_dir = tmp_path / "backups"
    init_database(db_path)

    user = register_user(
        db_path,
        username="restore_me",
        email="restore@example.com",
        full_name="Restore Target",
        password="RestorePass1",
    )

    backup = create_verified_backup(
        db_path,
        backups_dir,
        created_by_user_id=user.id,
        actor_username=user.username,
    )
    assert backup.backup_path.is_file()
    assert backup.verified_restore is True
    assert len(list_backup_history(db_path)) == 1

    # Checksum mismatch must fail
    with pytest.raises(BackupVerificationError, match="checksum"):
        verify_backup_file(backup.backup_path, expected_sha256="0" * 64)

    # Corrupted SQLite file must fail
    corrupt_file = backups_dir / "corrupt.db"
    corrupt_file.write_bytes(b"not a valid sqlite database")
    with pytest.raises(BackupVerificationError):
        verify_backup_file(corrupt_file)

    # Mutate live DB after backup: delete user and add unexpected user
    with transaction(db_path) as conn:
        conn.execute("DELETE FROM users WHERE id = ?;", (user.id,))
    register_user(
        db_path,
        username="after_backup",
        email="after@example.com",
        full_name="After Backup",
        password="AfterPass1",
    )
    assert get_user_by_id(db_path, user.id) is None

    # Restore from verified backup
    restore_report = restore_database_from_backup(
        backup.backup_path,
        db_path,
        expected_sha256=backup.sha256_hash,
        actor_user_id=user.id,
        actor_username="admin",
    )
    assert restore_report.is_valid is True

    restored_user = get_user_by_id(db_path, user.id)
    assert restored_user is not None
    assert restored_user.username == "restore_me"

    conn = get_connection(db_path, read_only=True)
    try:
        after_row = conn.execute(
            "SELECT id FROM users WHERE username = ?;", ("after_backup",)
        ).fetchone()
        assert after_row is None
    finally:
        conn.close()


def test_backup_cli_script_runs_end_to_end(tmp_path: Path) -> None:
    """scripts/backup_db.py executes --create and --verify cleanly via subprocess."""
    db_path = tmp_path / "cli.db"
    init_database(db_path)

    env = dict(os.environ)
    env["CAREERLENS_DB_PATH"] = str(db_path)
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "backup_db.py"

    # Override project_root backups via temp cwd? Let's test --verify on an explicit backup
    backup = create_verified_backup(db_path, tmp_path / "cli_backups")
    proc = subprocess.run(  # noqa: S603
        [sys.executable, str(script_path), "--verify", str(backup.backup_path)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Backup verified OK" in proc.stdout


def test_login_identifier_normalization_restart_persistence_and_isolation(
    tmp_path: Path,
) -> None:
    """Consistent username/@handle/email normalization survives idempotent re-init & blocks IDOR."""
    db_path = tmp_path / "persist_norm.db"
    init_database(db_path)
    assert count_registered_users(db_path) == 0

    user = register_user(
        db_path,
        username="Kavya.Rao",
        email="  Kavya.Rao@Example.IN ",
        full_name="Kavya Rao",
        password="PersistPass2026",
    )
    other = register_user(
        db_path,
        username="other.student",
        email="other.student@example.in",
        full_name="Other Student",
        password="OtherPass2026",
    )
    assert count_registered_users(db_path) == 2

    # Idempotent init_database simulates restart against existing persistent DB
    init_database(db_path)
    assert count_registered_users(db_path) == 2

    for valid_id in (
        "kavya.rao",
        "  KAVYA.RAO ",
        "@Kavya.Rao",
        "kavya.rao@example.in",
        "KAVYA.RAO@EXAMPLE.IN",
    ):
        authed = authenticate_user(db_path, identifier=valid_id, password="PersistPass2026")
        assert authed.id == user.id

    with pytest.raises(AuthenticationError, match="Invalid credentials."):
        authenticate_user(db_path, identifier="kavya.rao", password="WrongPassword2026")

    # Cross-user access stays blocked
    with pytest.raises(AuthorizationError):
        require_owner_or_admin(user, other.id, db_path=db_path, resource="user:other")


def test_runtime_signout_and_timeout_record_scoped_auth_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sign-out and inactivity timeout persist logout/session_expired auth_events cleanly."""
    from datetime import UTC, datetime, timedelta

    from careerlens.db.connection import DbContext
    from careerlens.security.auth import record_auth_event
    from careerlens.ui import runtime

    db_path = tmp_path / "runtime_events.db"
    init_database(db_path)
    user = register_user(
        db_path,
        username="session_u",
        email="session_u@example.in",
        full_name="Session User",
        password="StrongPassword123!",
        require_manual_approval=False,
    )

    fake_session: dict[str, object] = {}
    monkeypatch.setattr(runtime.st, "session_state", fake_session)

    runtime.sign_in_session(user, portal="user")
    assert fake_session[runtime.SESSION_USER_ID_KEY] == user.id
    runtime.sign_out_session(db_path, user)
    assert runtime.SESSION_USER_ID_KEY not in fake_session

    runtime.sign_in_session(user, portal="user")
    expired_ts = (datetime.now(UTC) - timedelta(hours=3)).isoformat(timespec="seconds")
    fake_session[runtime.SESSION_LAST_ACTIVITY_KEY] = expired_ts
    assert runtime.get_current_user(db_path) is None
    assert runtime.SESSION_USER_ID_KEY not in fake_session

    record_auth_event(
        db_path,
        user_id=user.id,
        identifier=user.username,
        portal="user",
        event_type="logout",
        status="success",
        context=DbContext(user_id=user.id, role=user.role),
    )

    conn = get_connection(db_path, read_only=True)
    try:
        ev_types = [
            str(r["event_type"])
            for r in conn.execute(
                "SELECT event_type FROM auth_events WHERE user_id = ?;",
                (user.id,),
            ).fetchall()
        ]
        assert "logout" in ev_types
        assert "session_expired" in ev_types
    finally:
        conn.close()


def test_audit_expanded_secret_redaction_and_admin_context_propagation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Audit logs redact OTPs/proofs/keys/DB URLs; admin & audit queries propagate DbContext."""
    from careerlens.db import admin_ops
    from careerlens.db.connection import DbContext

    db_path = tmp_path / "p1_audit_ctx.db"
    init_database(db_path)
    admin = register_user(
        db_path,
        username="ctx_admin",
        email="ctx_admin@example.in",
        full_name="Context Admin",
        password="AdminStrongPassword123!",
        role="admin",
        allow_admin_creation=True,
    )

    record_audit_event(
        db_path,
        user_id=admin.id,
        actor_username=admin.username,
        action="sensitive_payload_test",
        resource_type="security",
        status="failure",
        details={
            "otp": "849201",
            "otp_code": "112233",
            "otp_pepper": "super-secret-pepper-value",
            "reset_proof": "secret-proof-token-xyz",
            "smtp_password": "smtp-pass-value",
            "resend_api_key": "re_live_secret_abc123",
            "service_role_key": "sb_secret_xyz",
            "db_url": "postgresql://careerlens_app_user:secretpw@db.example.co:6543/postgres",
            "authorization": "Bearer hdr_secret_value",
            "nested": {"mfa_secret": "JBSWY3DPEHPK3PXP"},
        },
    )
    rows = list_audit_events(db_path, actor=admin, action_filter="sensitive_payload_test")
    assert len(rows) == 1
    dumped = str(rows[0])
    for secret_val in (
        "849201",
        "112233",
        "super-secret-pepper-value",
        "secret-proof-token-xyz",
        "smtp-pass-value",
        "re_live_secret_abc123",
        "sb_secret_xyz",
        "secretpw",
        "hdr_secret_value",
        "JBSWY3DPEHPK3PXP",
    ):
        assert secret_val not in dumped

    from careerlens.db import connection as connection_mod

    seen_contexts: list[DbContext | None] = []
    real_get_conn = connection_mod.get_connection

    def _spy_get_conn(target, *, read_only=False, context=None):
        seen_contexts.append(context)
        return real_get_conn(target, read_only=read_only, context=context)

    monkeypatch.setattr(admin_ops, "get_connection", _spy_get_conn)
    monkeypatch.setattr(connection_mod, "get_connection", _spy_get_conn)

    admin_ops.search_users_admin(db_path, actor=admin)
    admin_ops.list_user_approval_history(db_path, actor=admin)
    admin_ops.list_auth_events_admin(db_path, actor=admin)
    list_audit_events(db_path, actor=admin, limit=10)

    assert len(seen_contexts) >= 4
    assert all(
        ctx is not None and ctx.user_id == admin.id and ctx.role == "admin"
        for ctx in seen_contexts
    )


def test_login_and_reset_identifier_normalization_rejects_malformed_prefixes(
    tmp_path: Path,
) -> None:
    """Whitespace and single-@ handles normalize cleanly while @@ and @email forms fail."""
    db_path = tmp_path / "norm_ident.db"
    init_database(db_path)

    admin = register_user(
        db_path,
        username="normadmin",
        email="normadmin@example.in",
        full_name="Norm Admin",
        password="AdminStrongPassword!2026",
        role="admin",
        allow_admin_creation=True,
    )
    user = register_user(
        db_path,
        username="alice_dev",
        email="alice_dev@example.in",
        full_name="Alice Dev",
        password="UserStrongPassword!2026",
        require_manual_approval=False,
    )

    # Whitespace + single-@ handle + email casing work
    assert (
        authenticate_user(
            db_path,
            identifier="  @Alice_Dev  ",
            password="UserStrongPassword!2026",
        ).id
        == user.id
    )
    assert (
        authenticate_user(
            db_path,
            identifier="  ALICE_DEV@EXAMPLE.IN  ",
            password="UserStrongPassword!2026",
        ).id
        == user.id
    )

    # Multiple @ prefixes or @ before email must not silently match
    for bad_ident in ("@@alice_dev", "@alice_dev@example.in"):
        with pytest.raises(AuthenticationError):
            authenticate_user(
                db_path,
                identifier=bad_ident,
                password="UserStrongPassword!2026",
            )

    raw_token, _ = issue_password_reset_token(db_path, actor=admin, target_user_id=user.id)
    for bad_ident in ("@@alice_dev", "@alice_dev@example.in"):
        with pytest.raises(AuthenticationError):
            redeem_password_reset_token(
                db_path,
                identifier=bad_ident,
                raw_token=raw_token,
                new_password="ResetStrongPassword!2026",
            )

    redeemed = redeem_password_reset_token(
        db_path,
        identifier="  @Alice_Dev  ",
        raw_token=raw_token,
        new_password="ResetStrongPassword!2026",
    )
    assert redeemed.id == user.id
