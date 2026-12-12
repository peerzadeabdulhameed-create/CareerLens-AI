"""Argon2id authentication, registration, brute-force lockout, and RBAC guards."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import struct
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict

from careerlens.constants import (
    ACCOUNT_APPROVAL_STATUSES,
    ACCOUNT_LOCKOUT_MINUTES,
    MAX_FAILED_LOGIN_ATTEMPTS,
    MIN_PASSWORD_LENGTH,
    PASSWORD_RESET_TOKEN_TTL_MINUTES,
    USER_ROLES,
)
from careerlens.db.connection import get_connection, transaction
from careerlens.security.audit import record_audit_event, utc_now_iso
from careerlens.security.logging_utils import mask_email

_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
_PASSWORD_HASHER = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)


class AuthError(Exception):
    """Base exception for authentication and authorization failures."""


class AuthValidationError(AuthError):
    """Raised when registration or password inputs fail validation."""


class DuplicateUserError(AuthError):
    """Raised when username or email already exists."""


class AuthenticationError(AuthError):
    """Raised with a generic message on invalid credentials or inactive user."""


class PendingApprovalError(AuthenticationError):
    """Raised when a registered account is awaiting administrator review."""


class AccountRejectedError(AuthenticationError):
    """Raised when a registration request was rejected by an administrator."""


class AccountSuspendedError(AuthenticationError):
    """Raised when an account was suspended by an administrator."""


class PortalMismatchError(AuthenticationError):
    """Raised when signing into the wrong portal (e.g. standard user on Admin Portal)."""


class MfaRequiredError(AuthenticationError):
    """Raised when MFA verification is enabled and a TOTP code was not supplied."""


class InvalidMfaCodeError(AuthenticationError):
    """Raised when a supplied 6-digit TOTP verification code is invalid."""


class AccountLockedError(AuthError):
    """Raised when an account is temporarily locked after repeated failures."""


class AuthorizationError(AuthError):
    """Raised when an authenticated or anonymous actor lacks required permissions."""


class AuthenticatedUser(BaseModel):
    """Safe representation of an authenticated user (never contains password_hash)."""

    model_config = ConfigDict(frozen=True)

    id: int
    username: str
    email: str
    full_name: str
    role: Literal["user", "admin"]
    is_active: bool
    approval_status: Literal["pending", "approved", "rejected", "suspended"] = "approved"
    approval_note: str = ""
    mfa_enabled: bool = False
    last_login_at: str | None = None


def generate_totp_secret() -> str:
    """Generate a 160-bit Base32 RFC 6238 TOTP secret."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def compute_totp_code(secret: str, *, for_time: int | None = None, step_seconds: int = 30) -> str:
    """Compute 6-digit HMAC-SHA1 RFC 6238 TOTP code for a Base32 secret."""
    cleaned = secret.strip().replace(" ", "").upper()
    pad_len = (-len(cleaned)) % 8
    key = base64.b32decode(cleaned + ("=" * pad_len), casefold=True)
    counter = int((time.time() if for_time is None else for_time) // step_seconds)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{code_int % 1_000_000:06d}"


def verify_totp_code(secret: str, code: str, *, window: int = 1) -> bool:
    """Verify a 6-digit TOTP code allowing +-window 30s clock skew."""
    cleaned_code = "".join(ch for ch in str(code).strip() if ch.isdigit())
    if len(cleaned_code) != 6 or not secret.strip():
        return False
    now_ts = int(time.time())
    try:
        for offset in range(-window, window + 1):
            candidate = compute_totp_code(secret, for_time=now_ts + (offset * 30))
            if hmac.compare_digest(candidate, cleaned_code):
                return True
    except (ValueError, TypeError):
        return False
    return False


def build_totp_provisioning_uri(
    secret: str,
    username: str,
    *,
    issuer: str = "CareerLens AI Admin",
) -> str:
    """Return standard otpauth:// URI compatible with Google Authenticator / Authy."""
    label = quote(f"{issuer}:{username}")
    q_issuer = quote(issuer)
    return f"otpauth://totp/{label}?secret={secret}&issuer={q_issuer}&digits=6&period=30"


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    if not plain_password:
        raise AuthValidationError("Password must not be empty.")
    return _PASSWORD_HASHER.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    if not plain_password or not password_hash:
        return False
    try:
        return _PASSWORD_HASHER.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def validate_password_strength(password: str) -> list[str]:
    """Return human-readable validation errors for weak passwords."""
    errors: list[str] = []
    if len(password) < MIN_PASSWORD_LENGTH:
        errors.append(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if not any(ch.isupper() for ch in password):
        errors.append("Password must include at least one uppercase letter.")
    if not any(ch.islower() for ch in password):
        errors.append("Password must include at least one lowercase letter.")
    if not any(ch.isdigit() for ch in password):
        errors.append("Password must include at least one digit.")
    return errors


def _normalize_username(username: str) -> str:
    cleaned = username.strip().lower()
    if not _USERNAME_RE.fullmatch(cleaned):
        raise AuthValidationError(
            "Username must be 3-32 characters using lowercase letters, digits, '.', '_', or '-'."
        )
    return cleaned


def _normalize_email(email: str) -> str:
    try:
        info = validate_email(email.strip(), check_deliverability=False)
    except EmailNotValidError as exc:
        raise AuthValidationError(f"Invalid email address: {exc}") from exc
    return info.normalized.lower()


def _normalize_login_identifier(identifier: str) -> str:
    """Normalize login/reset identifier symmetrically with username and email registration."""
    cleaned = identifier.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("@") and "@" not in cleaned[1:]:
        return cleaned[1:].strip().lower()
    if "@" in cleaned:
        try:
            info = validate_email(cleaned, check_deliverability=False)
            return info.normalized.lower()
        except EmailNotValidError:
            return cleaned.lower()
    return cleaned.lower()


def count_registered_users(db_path: Path) -> int:
    """Return total user row count without reading any account identities or hashes."""
    if not db_path.is_file():
        return 0
    conn = get_connection(db_path, read_only=True)
    try:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM users;").fetchone()
        return int(row["cnt"]) if row is not None else 0
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def _normalize_full_name(full_name: str) -> str:
    cleaned = " ".join(full_name.strip().split())
    if len(cleaned) < 2 or len(cleaned) > 80:
        raise AuthValidationError("Full name must be between 2 and 80 characters.")
    return cleaned


def _row_to_user(row: sqlite3.Row) -> AuthenticatedUser:
    keys = set(row.keys())
    raw_status = (
        str(row["approval_status"])
        if "approval_status" in keys and row["approval_status"]
        else ("approved" if bool(row["is_active"]) else "suspended")
    )
    if raw_status not in ACCOUNT_APPROVAL_STATUSES:
        raw_status = "approved" if bool(row["is_active"]) else "suspended"
    note = str(row["approval_note"] or "") if "approval_note" in keys else ""
    mfa_on = bool(row["mfa_enabled"]) if "mfa_enabled" in keys else False
    return AuthenticatedUser(
        id=int(row["id"]),
        username=str(row["username"]),
        email=str(row["email"]),
        full_name=str(row["full_name"]),
        role=row["role"],
        is_active=bool(row["is_active"]),
        approval_status=raw_status,  # type: ignore[arg-type]
        approval_note=note,
        mfa_enabled=mfa_on,
        last_login_at=row["last_login_at"],
    )


def record_auth_event(
    target: sqlite3.Connection | Path,
    *,
    user_id: int | None,
    identifier: str,
    portal: Literal["user", "admin", "any"],
    event_type: str,
    status: Literal["success", "failure", "denied"],
    reason: str = "",
) -> None:
    """Record a safe, password-free entry into auth_events."""
    masked = mask_email(identifier) if "@" in identifier else identifier.strip()[:48]
    now_iso = utc_now_iso()

    def _write(conn: sqlite3.Connection) -> None:
        safe_uid = user_id
        if safe_uid is not None:
            row = conn.execute("SELECT 1 FROM users WHERE id = ?;", (safe_uid,)).fetchone()
            if row is None:
                safe_uid = None
        conn.execute(
            """
            INSERT INTO auth_events (
                user_id, identifier_masked, portal, event_type, status, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (safe_uid, masked or "unknown", portal, event_type, status, reason[:240], now_iso),
        )

    if isinstance(target, sqlite3.Connection):
        _write(target)
    else:
        with transaction(target) as conn:
            _write(conn)


def _is_manual_approval_enabled(conn: sqlite3.Connection, explicit: bool | None) -> bool:
    if explicit is not None:
        return bool(explicit)
    env_flag = os.environ.get("CAREERLENS_REQUIRE_USER_APPROVAL", "").strip().lower()
    if env_flag in {"1", "true", "yes"}:
        return True
    if env_flag in {"0", "false", "no"}:
        return False
    row = conn.execute(
        "SELECT setting_value FROM system_settings WHERE setting_key = ?;",
        ("require_manual_user_approval",),
    ).fetchone()
    return bool(row and str(row["setting_value"]).strip() == "1")


def register_user(
    db_path: Path,
    *,
    username: str,
    email: str,
    full_name: str,
    password: str,
    role: Literal["user", "admin"] = "user",
    allow_admin_creation: bool = False,
    require_manual_approval: bool | None = None,
) -> AuthenticatedUser:
    """Register a new user account, privacy preferences, approval state, and audit trail."""
    if role not in USER_ROLES:
        raise AuthValidationError("Invalid user role.")
    if role == "admin" and not allow_admin_creation:
        raise AuthorizationError("Admin role cannot be self-assigned during public registration.")

    norm_username = _normalize_username(username)
    norm_email = _normalize_email(email)
    norm_name = _normalize_full_name(full_name)

    pw_errors = validate_password_strength(password)
    if pw_errors:
        raise AuthValidationError(" ".join(pw_errors))

    password_hash = hash_password(password)
    now_iso = utc_now_iso()

    try:
        with transaction(db_path) as conn:
            manual_req = (
                False
                if role == "admin"
                else _is_manual_approval_enabled(conn, require_manual_approval)
            )
            approval_status = "pending" if manual_req else "approved"
            is_active_int = 0 if manual_req else 1
            approved_at_val = None if manual_req else now_iso

            cursor = conn.execute(
                """
                INSERT INTO users (
                    username, email, full_name, password_hash, role,
                    is_active, approval_status, approved_at, approval_note,
                    failed_login_attempts, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?);
                """,
                (
                    norm_username,
                    norm_email,
                    norm_name,
                    password_hash,
                    role,
                    is_active_int,
                    approval_status,
                    approved_at_val,
                    "Awaiting administrator review" if manual_req else "Auto-approved on signup",
                    now_iso,
                    now_iso,
                ),
            )
            user_id = int(cursor.lastrowid)
            conn.execute(
                """
                INSERT INTO user_privacy_preferences (
                    user_id, consent_resume_storage, consent_analytics_aggregation,
                    consent_external_ai, retention_days, updated_at
                ) VALUES (?, 1, 1, 0, 90, ?);
                """,
                (user_id, now_iso),
            )
            conn.execute(
                """
                INSERT INTO user_approval_history (
                    target_user_id, actor_user_id, actor_username,
                    previous_status, new_status, reason, created_at
                ) VALUES (?, ?, ?, 'none', ?, ?, ?);
                """,
                (
                    user_id,
                    user_id,
                    norm_username,
                    approval_status,
                    (
                        "New registration awaiting manual admin approval"
                        if manual_req
                        else "Standard registration auto-approved"
                    ),
                    now_iso,
                ),
            )
            if manual_req:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO admin_notifications (
                        notif_key, title, message, severity, target_user_id, is_read, created_at
                    ) VALUES (?, ?, ?, 'warning', ?, 0, ?);
                    """,
                    (
                        f"pending_user_{user_id}",
                        f"New Pending Account: @{norm_username}",
                        f"{norm_name} ({mask_email(norm_email)}) requested User Portal access.",
                        user_id,
                        now_iso,
                    ),
                )
            record_auth_event(
                conn,
                user_id=user_id,
                identifier=norm_username,
                portal="admin" if role == "admin" else "user",
                event_type="register_pending" if manual_req else "register",
                status="success",
                reason=f"approval_status={approval_status}",
            )
            record_audit_event(
                conn,
                user_id=user_id,
                actor_username=norm_username,
                action="register",
                resource_type="user",
                resource_id=str(user_id),
                status="success",
                details={
                    "role": role,
                    "approval_status": approval_status,
                    "email_masked": mask_email(norm_email),
                },
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?;", (user_id,)).fetchone()
            assert row is not None
            return _row_to_user(row)
    except sqlite3.IntegrityError as exc:
        raise DuplicateUserError("Username or email is already registered.") from exc


def authenticate_user(
    db_path: Path,
    *,
    identifier: str,
    password: str,
    required_portal: Literal["any", "user", "admin"] = "any",
    totp_code: str | None = None,
) -> AuthenticatedUser:
    """Validate credentials, portal isolation, approval status, MFA, lockout, and audit trail."""
    cleaned_id = _normalize_login_identifier(identifier)
    if not cleaned_id or not password:
        raise AuthenticationError("Invalid credentials.")

    now = datetime.now(UTC)
    now_iso = now.isoformat(timespec="seconds")
    pending_error: AuthError | None = None
    authenticated_user: AuthenticatedUser | None = None

    with transaction(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM users
            WHERE LOWER(username) = ? OR LOWER(email) = ?
            LIMIT 1;
            """,
            (cleaned_id, cleaned_id),
        ).fetchone()

        if row is None:
            record_auth_event(
                conn,
                user_id=None,
                identifier=cleaned_id,
                portal=required_portal,
                event_type="login_failed",
                status="failure",
                reason="unknown_identifier",
            )
            record_audit_event(
                conn,
                user_id=None,
                actor_username=cleaned_id[:64],
                action="login_failed",
                resource_type="auth",
                status="failure",
                details={"reason": "invalid_credentials", "portal": required_portal},
            )
            pending_error = AuthenticationError("Invalid credentials.")
        else:
            user_id = int(row["id"])
            username = str(row["username"])
            user_role = str(row["role"])
            keys = set(row.keys())
            approval_status = (
                str(row["approval_status"])
                if "approval_status" in keys and row["approval_status"]
                else ("approved" if bool(row["is_active"]) else "suspended")
            )
            approval_note = str(row["approval_note"] or "") if "approval_note" in keys else ""
            mfa_enabled = bool(row["mfa_enabled"]) if "mfa_enabled" in keys else False
            mfa_secret = str(row["mfa_secret"] or "") if "mfa_secret" in keys else ""

            locked_until_raw = row["locked_until"]
            is_locked = bool(locked_until_raw and now < datetime.fromisoformat(locked_until_raw))

            if is_locked:
                record_auth_event(
                    conn,
                    user_id=user_id,
                    identifier=username,
                    portal=required_portal,
                    event_type="login_blocked_locked",
                    status="denied",
                    reason="lockout_active",
                )
                record_audit_event(
                    conn,
                    user_id=user_id,
                    actor_username=username,
                    action="login_blocked_locked",
                    resource_type="auth",
                    resource_id=str(user_id),
                    status="denied",
                    details={"locked_until": locked_until_raw},
                )
                pending_error = AccountLockedError(
                    "Account is temporarily locked after repeated failed login attempts."
                )
            elif not verify_password(password, str(row["password_hash"])):
                attempts = int(row["failed_login_attempts"]) + 1
                new_locked_until: str | None = None
                action_name = "login_failed"
                if attempts >= MAX_FAILED_LOGIN_ATTEMPTS:
                    new_locked_until = (
                        now + timedelta(minutes=ACCOUNT_LOCKOUT_MINUTES)
                    ).isoformat(timespec="seconds")
                    action_name = "account_locked"

                conn.execute(
                    """
                    UPDATE users
                    SET failed_login_attempts = ?, locked_until = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (attempts, new_locked_until, now_iso, user_id),
                )
                record_auth_event(
                    conn,
                    user_id=user_id,
                    identifier=username,
                    portal=required_portal,
                    event_type=action_name,
                    status="failure",
                    reason=f"wrong_password_attempts={attempts}",
                )
                record_audit_event(
                    conn,
                    user_id=user_id,
                    actor_username=username,
                    action=action_name,
                    resource_type="auth",
                    resource_id=str(user_id),
                    status="failure",
                    details={
                        "attempts": attempts,
                        "locked": new_locked_until is not None,
                        "portal": required_portal,
                    },
                )
                if new_locked_until is not None:
                    pending_error = AccountLockedError(
                        "Account is temporarily locked after repeated failed login attempts."
                    )
                else:
                    pending_error = AuthenticationError("Invalid credentials.")
            elif required_portal == "user" and user_role == "admin":
                record_auth_event(
                    conn,
                    user_id=user_id,
                    identifier=username,
                    portal="user",
                    event_type="portal_mismatch",
                    status="denied",
                    reason="admin_in_user_portal",
                )
                record_audit_event(
                    conn,
                    user_id=user_id,
                    actor_username=username,
                    action="portal_mismatch",
                    resource_type="auth",
                    resource_id="portal:user",
                    status="denied",
                    details={"actual_role": user_role},
                )
                pending_error = PortalMismatchError(
                    "Administrator accounts must sign in through the dedicated Admin Portal."
                )
            elif required_portal == "admin" and user_role != "admin":
                record_auth_event(
                    conn,
                    user_id=user_id,
                    identifier=username,
                    portal="admin",
                    event_type="admin_portal_denied",
                    status="denied",
                    reason="non_admin_in_admin_portal",
                )
                record_audit_event(
                    conn,
                    user_id=user_id,
                    actor_username=username,
                    action="rbac_denied",
                    resource_type="auth",
                    resource_id="portal:admin",
                    status="denied",
                    details={"actual_role": user_role},
                )
                pending_error = PortalMismatchError(
                    "Access denied: this portal is restricted to authorized administrators."
                )
            elif approval_status == "pending":
                record_auth_event(
                    conn,
                    user_id=user_id,
                    identifier=username,
                    portal=required_portal,
                    event_type="login_blocked_pending",
                    status="denied",
                    reason="pending_approval",
                )
                record_audit_event(
                    conn,
                    user_id=user_id,
                    actor_username=username,
                    action="login_failed",
                    resource_type="auth",
                    resource_id=str(user_id),
                    status="denied",
                    details={"reason": "pending_approval"},
                )
                pending_error = PendingApprovalError(
                    "Account Pending Approval: an administrator must review and approve your "
                    "registration before you can access the User Portal."
                )
            elif approval_status == "rejected":
                record_auth_event(
                    conn,
                    user_id=user_id,
                    identifier=username,
                    portal=required_portal,
                    event_type="login_blocked_rejected",
                    status="denied",
                    reason="rejected",
                )
                record_audit_event(
                    conn,
                    user_id=user_id,
                    actor_username=username,
                    action="login_failed",
                    resource_type="auth",
                    resource_id=str(user_id),
                    status="denied",
                    details={"reason": "rejected"},
                )
                detail = f" Reason: {approval_note}" if approval_note else ""
                pending_error = AccountRejectedError(
                    f"Account Rejected: registration access was declined.{detail}"
                )
            elif approval_status == "suspended" or not bool(row["is_active"]):
                record_auth_event(
                    conn,
                    user_id=user_id,
                    identifier=username,
                    portal=required_portal,
                    event_type="login_blocked_suspended",
                    status="denied",
                    reason="suspended_or_inactive",
                )
                record_audit_event(
                    conn,
                    user_id=user_id,
                    actor_username=username,
                    action="login_failed",
                    resource_type="auth",
                    resource_id=str(user_id),
                    status="denied",
                    details={"reason": "suspended_or_inactive"},
                )
                detail = f" Note: {approval_note}" if approval_note else ""
                pending_error = AccountSuspendedError(
                    f"Account Suspended: please contact an administrator.{detail}"
                )
            elif mfa_enabled and mfa_secret:
                if not totp_code or not str(totp_code).strip():
                    pending_error = MfaRequiredError(
                        "Enter the 6-digit MFA verification code for this administrator account."
                    )
                elif not verify_totp_code(mfa_secret, str(totp_code)):
                    record_auth_event(
                        conn,
                        user_id=user_id,
                        identifier=username,
                        portal=required_portal,
                        event_type="mfa_failed",
                        status="failure",
                        reason="invalid_totp",
                    )
                    record_audit_event(
                        conn,
                        user_id=user_id,
                        actor_username=username,
                        action="mfa_failed",
                        resource_type="auth",
                        resource_id=str(user_id),
                        status="failure",
                    )
                    pending_error = InvalidMfaCodeError(
                        "Invalid 6-digit multi-factor authentication code."
                    )

            if pending_error is None:
                updated_hash = str(row["password_hash"])
                if _PASSWORD_HASHER.check_needs_rehash(updated_hash):
                    updated_hash = hash_password(password)

                conn.execute(
                    """
                    UPDATE users
                    SET failed_login_attempts = 0,
                        locked_until = NULL,
                        password_hash = ?,
                        last_login_at = ?,
                        updated_at = ?
                    WHERE id = ?;
                    """,
                    (updated_hash, now_iso, now_iso, user_id),
                )
                event_name = "admin_login_success" if user_role == "admin" else "login_success"
                record_auth_event(
                    conn,
                    user_id=user_id,
                    identifier=username,
                    portal=required_portal,
                    event_type=event_name,
                    status="success",
                )
                record_audit_event(
                    conn,
                    user_id=user_id,
                    actor_username=username,
                    action=event_name,
                    resource_type="auth",
                    resource_id=str(user_id),
                    status="success",
                    details={"portal": required_portal, "role": user_role},
                )
                refreshed = conn.execute("SELECT * FROM users WHERE id = ?;", (user_id,)).fetchone()
                assert refreshed is not None
                authenticated_user = _row_to_user(refreshed)

    if pending_error is not None:
        raise pending_error
    assert authenticated_user is not None
    return authenticated_user


def get_user_by_id(db_path: Path, user_id: int) -> AuthenticatedUser | None:
    """Fetch a user by ID without returning password hashes."""
    conn = get_connection(db_path, read_only=True)
    try:
        row = conn.execute("SELECT * FROM users WHERE id = ?;", (user_id,)).fetchone()
        return _row_to_user(row) if row is not None else None
    finally:
        conn.close()


def change_password(
    db_path: Path,
    *,
    user_id: int,
    current_password: str,
    new_password: str,
) -> None:
    """Change an active user's password after verifying current credentials and strength."""
    if current_password == new_password:
        raise AuthValidationError("New password must differ from current password.")

    pw_errors = validate_password_strength(new_password)
    if pw_errors:
        raise AuthValidationError(" ".join(pw_errors))

    now_iso = utc_now_iso()
    pending_error: AuthError | None = None
    with transaction(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?;", (user_id,)).fetchone()
        if row is None or not bool(row["is_active"]):
            pending_error = AuthenticationError("Invalid credentials.")
        else:
            username = str(row["username"])
            if not verify_password(current_password, str(row["password_hash"])):
                record_audit_event(
                    conn,
                    user_id=user_id,
                    actor_username=username,
                    action="password_change",
                    resource_type="user",
                    resource_id=str(user_id),
                    status="failure",
                )
                pending_error = AuthenticationError("Current password is incorrect.")
            else:
                new_hash = hash_password(new_password)
                conn.execute(
                    "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?;",
                    (new_hash, now_iso, user_id),
                )
                record_audit_event(
                    conn,
                    user_id=user_id,
                    actor_username=username,
                    action="password_change",
                    resource_type="user",
                    resource_id=str(user_id),
                    status="success",
                )
    if pending_error is not None:
        raise pending_error


def require_role(
    user: AuthenticatedUser | None,
    allowed_roles: Iterable[str],
    *,
    db_path: Path | None = None,
    resource: str = "protected_resource",
) -> AuthenticatedUser:
    """Enforce role-based access control and audit denied attempts."""
    allowed = frozenset(allowed_roles)
    if (
        user is None
        or not user.is_active
        or user.approval_status != "approved"
        or user.role not in allowed
    ):
        if db_path is not None and db_path.is_file():
            record_audit_event(
                db_path,
                user_id=user.id if user else None,
                actor_username=user.username if user else "anonymous",
                action="rbac_denied",
                resource_type="authorization",
                resource_id=resource,
                status="denied",
                details={"required_roles": sorted(allowed)},
            )
        raise AuthorizationError("Access denied: insufficient privileges.")
    return user


def require_admin(
    user: AuthenticatedUser | None,
    *,
    db_path: Path | None = None,
    resource: str = "admin_resource",
) -> AuthenticatedUser:
    """Shortcut RBAC guard permitting administrators only."""
    return require_role(user, ("admin",), db_path=db_path, resource=resource)


def require_owner_or_admin(
    user: AuthenticatedUser | None,
    owner_user_id: int,
    *,
    db_path: Path | None = None,
    resource: str = "user_resource",
) -> AuthenticatedUser:
    """Prevent horizontal privilege escalation (IDOR) across user-owned records."""
    if user is None or not user.is_active or user.approval_status != "approved":
        raise AuthorizationError("Authentication required.")
    if user.role != "admin" and user.id != owner_user_id:
        if db_path is not None and db_path.is_file():
            record_audit_event(
                db_path,
                user_id=user.id,
                actor_username=user.username,
                action="idor_denied",
                resource_type="authorization",
                resource_id=resource,
                status="denied",
                details={"target_owner_id": owner_user_id},
            )
        raise AuthorizationError("Access denied: resource belongs to another user.")
    return user


def enable_admin_mfa(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    secret: str,
    verification_code: str,
) -> None:
    """Enable TOTP 2FA on an administrator account after verifying one live code."""
    require_admin(actor, db_path=db_path, resource="admin_mfa_enable")
    if not verify_totp_code(secret, verification_code):
        raise InvalidMfaCodeError("Verification code did not match generated TOTP secret.")
    now_iso = utc_now_iso()
    cleaned_secret = secret.strip().replace(" ", "").upper()
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE users SET mfa_secret = ?, mfa_enabled = 1, updated_at = ? WHERE id = ?;",
            (cleaned_secret, now_iso, actor.id),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="admin_mfa_enabled",
            resource_type="user",
            resource_id=str(actor.id),
            status="success",
        )


def disable_admin_mfa(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    current_password: str,
) -> None:
    """Disable TOTP 2FA on an administrator account after verifying current password."""
    require_admin(actor, db_path=db_path, resource="admin_mfa_disable")
    pending_err: AuthError | None = None
    now_iso = utc_now_iso()
    with transaction(db_path) as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = ?;", (actor.id,)).fetchone()
        if row is None or not verify_password(current_password, str(row["password_hash"])):
            pending_err = AuthenticationError("Current password is incorrect.")
        else:
            conn.execute(
                "UPDATE users SET mfa_secret = NULL, mfa_enabled = 0, updated_at = ? WHERE id = ?;",
                (now_iso, actor.id),
            )
            record_audit_event(
                conn,
                user_id=actor.id,
                actor_username=actor.username,
                action="admin_mfa_disabled",
                resource_type="user",
                resource_id=str(actor.id),
                status="success",
            )
    if pending_err is not None:
        raise pending_err


def issue_password_reset_token(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
) -> tuple[str, str]:
    """Generate a single-use SHA-256 hashed recovery token (admin-initiated)."""
    require_admin(actor, db_path=db_path, resource=f"password_recovery_issue:{target_user_id}")
    raw_token = secrets.token_urlsafe(24)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now = datetime.now(UTC)
    now_iso = now.isoformat(timespec="seconds")
    expires_iso = (now + timedelta(minutes=PASSWORD_RESET_TOKEN_TTL_MINUTES)).isoformat(
        timespec="seconds"
    )
    with transaction(db_path) as conn:
        user_row = conn.execute(
            "SELECT id, username FROM users WHERE id = ?;", (int(target_user_id),)
        ).fetchone()
        if user_row is None:
            raise KeyError(f"User {target_user_id} not found.")
        conn.execute(
            "DELETE FROM password_reset_tokens WHERE user_id = ? AND used_at IS NULL;",
            (int(target_user_id),),
        )
        conn.execute(
            """
            INSERT INTO password_reset_tokens (
                user_id, token_hash, issued_by_user_id, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?);
            """,
            (int(target_user_id), token_hash, actor.id, expires_iso, now_iso),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="password_recovery_initiated",
            resource_type="user",
            resource_id=str(target_user_id),
            status="success",
            details={"target_username": str(user_row["username"]), "expires_at": expires_iso},
        )
    return raw_token, expires_iso


def redeem_password_reset_token(
    db_path: Path,
    *,
    identifier: str,
    raw_token: str,
    new_password: str,
) -> AuthenticatedUser:
    """Verify single-use recovery token and set a strong new Argon2id password."""
    cleaned_id = _normalize_login_identifier(identifier)
    cleaned_tok = raw_token.strip()
    if not cleaned_id or not cleaned_tok:
        raise AuthenticationError("Identifier and recovery token are required.")
    pw_errors = validate_password_strength(new_password)
    if pw_errors:
        raise AuthValidationError(" ".join(pw_errors))

    token_hash = hashlib.sha256(cleaned_tok.encode("utf-8")).hexdigest()
    now = datetime.now(UTC)
    now_iso = now.isoformat(timespec="seconds")
    pending_err: AuthError | None = None
    updated_user: AuthenticatedUser | None = None

    with transaction(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE LOWER(username) = ? OR LOWER(email) = ? LIMIT 1;",
            (cleaned_id, cleaned_id),
        ).fetchone()
        if row is None:
            pending_err = AuthenticationError("Invalid recovery token or account identifier.")
        else:
            uid = int(row["id"])
            tok_row = conn.execute(
                """
                SELECT id, expires_at, used_at
                FROM password_reset_tokens
                WHERE user_id = ? AND token_hash = ?;
                """,
                (uid, token_hash),
            ).fetchone()
            if tok_row is None or tok_row["used_at"] is not None:
                record_auth_event(
                    conn,
                    user_id=uid,
                    identifier=str(row["username"]),
                    portal="user",
                    event_type="password_reset_failed",
                    status="failure",
                    reason="invalid_or_used_token",
                )
                pending_err = AuthenticationError("Invalid or already-used recovery token.")
            elif now > datetime.fromisoformat(str(tok_row["expires_at"])):
                record_auth_event(
                    conn,
                    user_id=uid,
                    identifier=str(row["username"]),
                    portal="user",
                    event_type="password_reset_failed",
                    status="failure",
                    reason="expired_token",
                )
                pending_err = AuthenticationError("Recovery token has expired.")
            else:
                new_hash = hash_password(new_password)
                conn.execute(
                    """
                    UPDATE users
                    SET password_hash = ?, failed_login_attempts = 0, locked_until = NULL,
                        updated_at = ?
                    WHERE id = ?;
                    """,
                    (new_hash, now_iso, uid),
                )
                conn.execute(
                    "UPDATE password_reset_tokens SET used_at = ? WHERE id = ?;",
                    (now_iso, int(tok_row["id"])),
                )
                record_auth_event(
                    conn,
                    user_id=uid,
                    identifier=str(row["username"]),
                    portal="user",
                    event_type="password_reset_completed",
                    status="success",
                )
                record_audit_event(
                    conn,
                    user_id=uid,
                    actor_username=str(row["username"]),
                    action="password_reset_completed",
                    resource_type="user",
                    resource_id=str(uid),
                    status="success",
                )
                refreshed = conn.execute("SELECT * FROM users WHERE id = ?;", (uid,)).fetchone()
                assert refreshed is not None
                updated_user = _row_to_user(refreshed)

    if pending_err is not None:
        raise pending_err
    assert updated_user is not None
    return updated_user
