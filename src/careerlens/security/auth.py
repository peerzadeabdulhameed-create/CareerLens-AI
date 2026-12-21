"""Argon2id authentication, registration, brute-force lockout, and RBAC guards."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import struct
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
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
    PASSWORD_RESET_OTP_GLOBAL_HOURLY_LIMIT,
    PASSWORD_RESET_OTP_HOURLY_LIMIT,
    PASSWORD_RESET_OTP_LENGTH,
    PASSWORD_RESET_OTP_MAX_ATTEMPTS,
    PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS,
    PASSWORD_RESET_OTP_TTL_MINUTES,
    PASSWORD_RESET_TOKEN_TTL_MINUTES,
    USER_ROLES,
)
from careerlens.db.connection import (
    DbConnection,
    DbContext,
    DbTarget,
    database_exists,
    is_db_connection,
    is_integrity_error,
    is_operational_error,
    is_postgres_target,
    transaction,
)
from careerlens.security.audit import record_audit_event, utc_now_iso
from careerlens.security.email_provider import (
    DisabledEmailProvider,
    EmailDeliveryError,
    EmailDeliveryProvider,
    build_email_provider,
)
from careerlens.security.logging_utils import mask_email, redact_sensitive_text

if TYPE_CHECKING:
    from careerlens.config import AppSettings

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


OTP_REQUEST_NEUTRAL_MESSAGE = (
    "If an active, approved account is associated with that email, a 6-digit verification "
    "code has been sent (valid for 5 minutes)."
)


@dataclass(frozen=True, slots=True)
class OtpIssueOutcome:
    """Internal result for OTP issuance; UI must display neutral_message only."""

    neutral_message: str
    delivery_status: Literal["sent", "suppressed", "delivery_failed"]
    cooldown_seconds: int = PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS
    expires_minutes: int = PASSWORD_RESET_OTP_TTL_MINUTES


def _parse_db_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    text = str(value).strip()
    if not text:
        return None
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def compute_email_hmac(normalized_email: str, pepper: bytes) -> str:
    """Compute deterministic domain-separated HMAC-SHA256 digest for rate limits."""
    return hmac.new(
        pepper,
        f"reset_email:{normalized_email.strip().lower()}".encode(),
        hashlib.sha256,
    ).hexdigest()


def _hash_reset_otp(otp_code: str, user_id: int, salt: str, pepper: bytes) -> str:
    digest = hmac.new(
        pepper,
        f"otp:{salt}:{int(user_id)}:{otp_code}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return f"otp$v1${salt}${digest}"


def _verify_reset_otp_digest(
    stored_token_hash: str,
    candidate_otp: str,
    user_id: int,
    pepper: bytes,
) -> bool:
    parts = stored_token_hash.split("$")
    if len(parts) != 4 or parts[0] != "otp" or parts[1] != "v1":
        return False
    _, _, salt, expected_digest = parts
    actual = hmac.new(
        pepper,
        f"otp:{salt}:{int(user_id)}:{candidate_otp}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(actual, expected_digest)


def count_registered_users(db_path: DbTarget) -> int:
    """Return total user row count without reading any account identities or hashes."""
    if is_postgres_target(db_path):
        try:
            with transaction(db_path, read_only=True) as conn:
                row = conn.execute("SELECT user_count FROM public.fn_auth_system_status();").fetchone()
                return int(row["user_count"]) if row is not None else 0
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "PostgreSQL user count check failed (%s); skipping empty-database notice.",
                type(exc).__name__,
            )
            return -1
    if not database_exists(db_path):
        return 0
    try:
        with transaction(db_path, read_only=True) as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM users;").fetchone()
            return int(row["cnt"]) if row is not None else 0
    except Exception as exc:
        if is_operational_error(exc):
            return 0
        return 0


def _normalize_full_name(full_name: str) -> str:
    cleaned = " ".join(full_name.strip().split())
    if len(cleaned) < 2 or len(cleaned) > 80:
        raise AuthValidationError("Full name must be between 2 and 80 characters.")
    return cleaned


def _row_to_user(row: Mapping[str, Any]) -> AuthenticatedUser:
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
    raw_last = row["last_login_at"]
    last_login_str = (
        raw_last.isoformat(timespec="seconds")
        if isinstance(raw_last, datetime)
        else (str(raw_last) if raw_last is not None else None)
    )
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
        last_login_at=last_login_str,
    )


def record_auth_event(
    target: DbConnection | DbTarget,
    *,
    user_id: int | None,
    identifier: str,
    portal: Literal["user", "admin", "any"],
    event_type: str,
    status: Literal["success", "failure", "denied"],
    reason: str = "",
    context: DbContext | None = None,
) -> None:
    """Record a safe, password-free entry into auth_events."""
    masked = mask_email(identifier) if "@" in identifier else identifier.strip()[:48]
    now_iso = utc_now_iso()

    def _write(conn: DbConnection) -> None:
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

    if is_db_connection(target):
        _write(target)  # type: ignore[arg-type]
    else:
        with transaction(target, context=context) as conn:  # type: ignore[arg-type]
            _write(conn)


def _is_manual_approval_enabled(conn: DbConnection, explicit: bool | None) -> bool:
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
    db_path: DbTarget,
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

    if is_postgres_target(db_path):
        explicit_manual = (
            require_manual_approval
            if require_manual_approval is not None
            else (
                True
                if os.environ.get("CAREERLENS_REQUIRE_USER_APPROVAL", "").strip().lower()
                in {"1", "true", "yes"}
                else (
                    False
                    if os.environ.get("CAREERLENS_REQUIRE_USER_APPROVAL", "").strip().lower()
                    in {"0", "false", "no"}
                    else None
                )
            )
        )
        try:
            with transaction(db_path) as conn:
                row = conn.execute(
                    """
                    SELECT * FROM public.fn_auth_register_user(?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        norm_username,
                        norm_email,
                        norm_name,
                        password_hash,
                        role,
                        bool(allow_admin_creation),
                        explicit_manual,
                    ),
                ).fetchone()
                assert row is not None
                return _row_to_user(row)
        except Exception as exc:
            if is_integrity_error(exc):
                raise DuplicateUserError("Username or email is already registered.") from exc
            raise

    try:
        with transaction(db_path) as conn:
            manual_req = (
                False
                if role == "admin"
                else _is_manual_approval_enabled(conn, require_manual_approval)
            )
            approval_status = "pending" if manual_req else "approved"
            is_active_flag = not manual_req
            approved_at_val = None if manual_req else now_iso

            inserted = conn.execute(
                """
                INSERT INTO users (
                    username, email, full_name, password_hash, role,
                    is_active, approval_status, approved_at, approval_note,
                    failed_login_attempts, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                RETURNING id;
                """,
                (
                    norm_username,
                    norm_email,
                    norm_name,
                    password_hash,
                    role,
                    is_active_flag,
                    approval_status,
                    approved_at_val,
                    "Awaiting administrator review" if manual_req else "Auto-approved on signup",
                    now_iso,
                    now_iso,
                ),
            ).fetchone()
            assert inserted is not None
            user_id = int(inserted["id"])
            conn.execute(
                """
                INSERT INTO user_privacy_preferences (
                    user_id, consent_resume_storage, consent_analytics_aggregation,
                    consent_external_ai, retention_days, updated_at
                ) VALUES (?, ?, ?, ?, 90, ?);
                """,
                (user_id, True, True, False, now_iso),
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
                    INSERT INTO admin_notifications (
                        notif_key, title, message, severity, target_user_id, is_read, created_at
                    ) VALUES (?, ?, ?, 'warning', ?, ?, ?)
                    ON CONFLICT(notif_key) DO UPDATE SET
                        title = excluded.title,
                        message = excluded.message,
                        severity = excluded.severity,
                        target_user_id = excluded.target_user_id,
                        is_read = excluded.is_read,
                        created_at = excluded.created_at;
                    """,
                    (
                        f"pending_user_{user_id}",
                        f"New Pending Account: @{norm_username}",
                        f"{norm_name} ({mask_email(norm_email)}) requested User Portal access.",
                        user_id,
                        False,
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
    except Exception as exc:
        if is_integrity_error(exc):
            raise DuplicateUserError("Username or email is already registered.") from exc
        raise


def authenticate_user(
    db_path: DbTarget,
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

    if is_postgres_target(db_path):
        with transaction(db_path) as conn:
            row = conn.execute(
                "SELECT * FROM public.fn_auth_lookup_login(?);",
                (cleaned_id,),
            ).fetchone()
            if row is None:
                conn.execute(
                    "SELECT public.fn_auth_record_login_result(?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                    (
                        None,
                        mask_email(cleaned_id) if "@" in cleaned_id else cleaned_id[:48],
                        required_portal,
                        False,
                        MAX_FAILED_LOGIN_ATTEMPTS,
                        ACCOUNT_LOCKOUT_MINUTES,
                        "login_failed",
                        "failure",
                        "unknown_identifier",
                        cleaned_id[:64],
                    ),
                )
                pending_error = AuthenticationError("Invalid credentials.")
            else:
                user_id = int(row["id"])
                username = str(row["username"])
                user_role = str(row["role"])
                approval_status = str(row["approval_status"] or "approved")
                mfa_enabled = bool(row["mfa_enabled"])
                mfa_secret = str(row["mfa_secret"] or "")
                locked_dt = _parse_db_datetime(row["locked_until"])
                is_locked = bool(locked_dt is not None and now < locked_dt)

                if is_locked:
                    conn.execute(
                        "SELECT public.fn_auth_record_login_result(?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                        (
                            user_id,
                            username,
                            required_portal,
                            False,
                            MAX_FAILED_LOGIN_ATTEMPTS,
                            ACCOUNT_LOCKOUT_MINUTES,
                            "login_blocked_locked",
                            "denied",
                            "lockout_active",
                            None,
                        ),
                    )
                    pending_error = AccountLockedError(
                        "Account is temporarily locked after repeated failed login attempts."
                    )
                elif not verify_password(password, str(row["password_hash"])):
                    locked_res = conn.execute(
                        "SELECT public.fn_auth_record_login_result(?, ?, ?, ?, ?, ?, ?, ?, ?, ?) AS lu;",
                        (
                            user_id,
                            username,
                            required_portal,
                            False,
                            MAX_FAILED_LOGIN_ATTEMPTS,
                            ACCOUNT_LOCKOUT_MINUTES,
                            "login_failed",
                            "failure",
                            "wrong_password",
                            username,
                        ),
                    ).fetchone()
                    if locked_res is not None and locked_res["lu"] is not None:
                        pending_error = AccountLockedError(
                            "Account is temporarily locked after repeated failed login attempts."
                        )
                    else:
                        pending_error = AuthenticationError("Invalid credentials.")
                elif required_portal == "user" and user_role == "admin":
                    conn.execute(
                        "SELECT public.fn_auth_record_login_result(?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                        (
                            user_id,
                            username,
                            "user",
                            False,
                            MAX_FAILED_LOGIN_ATTEMPTS,
                            ACCOUNT_LOCKOUT_MINUTES,
                            "portal_mismatch",
                            "denied",
                            "admin_in_user_portal",
                            None,
                        ),
                    )
                    pending_error = PortalMismatchError(
                        "Administrator accounts must sign in through the dedicated Admin Portal."
                    )
                elif required_portal == "admin" and user_role != "admin":
                    conn.execute(
                        "SELECT public.fn_auth_record_login_result(?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                        (
                            user_id,
                            username,
                            "admin",
                            False,
                            MAX_FAILED_LOGIN_ATTEMPTS,
                            ACCOUNT_LOCKOUT_MINUTES,
                            "admin_portal_denied",
                            "denied",
                            "non_admin_in_admin_portal",
                            None,
                        ),
                    )
                    pending_error = PortalMismatchError(
                        "Access denied: this portal is restricted to authorized administrators."
                    )
                elif approval_status == "pending":
                    conn.execute(
                        "SELECT public.fn_auth_record_login_result(?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                        (
                            user_id,
                            username,
                            required_portal,
                            False,
                            MAX_FAILED_LOGIN_ATTEMPTS,
                            ACCOUNT_LOCKOUT_MINUTES,
                            "login_blocked_pending",
                            "denied",
                            "pending_approval",
                            None,
                        ),
                    )
                    pending_error = PendingApprovalError(
                        "Account Pending Approval: an administrator must review and approve your "
                        "registration before you can access the User Portal."
                    )
                elif approval_status == "rejected":
                    conn.execute(
                        "SELECT public.fn_auth_record_login_result(?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                        (
                            user_id,
                            username,
                            required_portal,
                            False,
                            MAX_FAILED_LOGIN_ATTEMPTS,
                            ACCOUNT_LOCKOUT_MINUTES,
                            "login_blocked_rejected",
                            "denied",
                            "rejected",
                            None,
                        ),
                    )
                    pending_error = AccountRejectedError(
                        "Account Rejected: registration access was declined."
                    )
                elif approval_status == "suspended" or not bool(row["is_active"]):
                    conn.execute(
                        "SELECT public.fn_auth_record_login_result(?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                        (
                            user_id,
                            username,
                            required_portal,
                            False,
                            MAX_FAILED_LOGIN_ATTEMPTS,
                            ACCOUNT_LOCKOUT_MINUTES,
                            "login_blocked_suspended",
                            "denied",
                            "suspended_or_inactive",
                            None,
                        ),
                    )
                    pending_error = AccountSuspendedError(
                        "Account Suspended: please contact an administrator."
                    )
                elif mfa_enabled and mfa_secret:
                    if not totp_code or not str(totp_code).strip():
                        pending_error = MfaRequiredError(
                            "Enter the 6-digit MFA verification code for this administrator account."
                        )
                    elif not verify_totp_code(mfa_secret, str(totp_code)):
                        conn.execute(
                            "SELECT public.fn_auth_record_login_result(?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                            (
                                user_id,
                                username,
                                required_portal,
                                False,
                                MAX_FAILED_LOGIN_ATTEMPTS,
                                ACCOUNT_LOCKOUT_MINUTES,
                                "mfa_failed",
                                "failure",
                                "invalid_totp",
                                None,
                            ),
                        )
                        pending_error = InvalidMfaCodeError(
                            "Invalid 6-digit multi-factor authentication code."
                        )

                if pending_error is None:
                    event_name = "admin_login_success" if user_role == "admin" else "login_success"
                    conn.execute(
                        "SELECT public.fn_auth_record_login_result(?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                        (
                            user_id,
                            username,
                            required_portal,
                            True,
                            MAX_FAILED_LOGIN_ATTEMPTS,
                            ACCOUNT_LOCKOUT_MINUTES,
                            event_name,
                            "success",
                            "",
                            username,
                        ),
                    )
                    authenticated_user = _row_to_user(row)

        if pending_error is not None:
            raise pending_error
        assert authenticated_user is not None
        return authenticated_user

    with transaction(db_path, immediate=True) as conn:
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


def get_user_by_id(db_path: DbTarget, user_id: int) -> AuthenticatedUser | None:
    """Fetch a user by ID without returning password hashes."""
    with transaction(
        db_path,
        read_only=True,
        context=DbContext(user_id=user_id, role="user"),
    ) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?;", (user_id,)).fetchone()
        return _row_to_user(row) if row is not None else None


def change_password(
    db_path: DbTarget,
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

    new_hash = hash_password(new_password)
    now_iso = utc_now_iso()
    pending_error: AuthError | None = None
    with transaction(
        db_path,
        immediate=True,
        context=DbContext(user_id=user_id, role="user"),
    ) as conn:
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
                if is_postgres_target(db_path):
                    changed_row = conn.execute(
                        "SELECT public.fn_auth_change_password(?, ?) AS ok;",
                        (user_id, new_hash),
                    ).fetchone()
                    if changed_row is None or not bool(changed_row["ok"]):
                        pending_error = AuthenticationError("Invalid credentials.")
                else:
                    conn.execute(
                        "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?;",
                        (new_hash, now_iso, user_id),
                    )
                if pending_error is None:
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
    db_path: DbTarget | None = None,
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
        if db_path is not None and database_exists(db_path):
            with transaction(
                db_path,
                context=DbContext(
                    user_id=user.id if user else None,
                    role=user.role if user else None,
                ),
            ) as audit_conn:
                record_audit_event(
                    audit_conn,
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
    db_path: DbTarget | None = None,
    resource: str = "admin_resource",
) -> AuthenticatedUser:
    """Shortcut RBAC guard permitting administrators only."""
    return require_role(user, ("admin",), db_path=db_path, resource=resource)


def require_owner_or_admin(
    user: AuthenticatedUser | None,
    owner_user_id: int,
    *,
    db_path: DbTarget | None = None,
    resource: str = "user_resource",
) -> AuthenticatedUser:
    """Prevent horizontal privilege escalation (IDOR) across user-owned records."""
    if user is None or not user.is_active or user.approval_status != "approved":
        raise AuthorizationError("Authentication required.")
    if user.role != "admin" and user.id != owner_user_id:
        if db_path is not None and database_exists(db_path):
            with transaction(
                db_path,
                context=DbContext(user_id=user.id, role=user.role),
            ) as audit_conn:
                record_audit_event(
                    audit_conn,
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
    db_path: DbTarget,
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
    with transaction(
        db_path,
        context=DbContext(user_id=actor.id, role=actor.role),
    ) as conn:
        conn.execute(
            "UPDATE users SET mfa_secret = ?, mfa_enabled = ?, updated_at = ? WHERE id = ?;",
            (cleaned_secret, True, now_iso, actor.id),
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
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    current_password: str,
) -> None:
    """Disable TOTP 2FA on an administrator account after verifying current password."""
    require_admin(actor, db_path=db_path, resource="admin_mfa_disable")
    pending_err: AuthError | None = None
    now_iso = utc_now_iso()
    with transaction(
        db_path,
        context=DbContext(user_id=actor.id, role=actor.role),
    ) as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = ?;", (actor.id,)).fetchone()
        if row is None or not verify_password(current_password, str(row["password_hash"])):
            pending_err = AuthenticationError("Current password is incorrect.")
        else:
            conn.execute(
                "UPDATE users SET mfa_secret = NULL, mfa_enabled = ?, updated_at = ? WHERE id = ?;",
                (False, now_iso, actor.id),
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
    db_path: DbTarget,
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
    if is_postgres_target(db_path):
        with transaction(
            db_path,
            context=DbContext(user_id=actor.id, role=actor.role),
        ) as conn:
            ok_row = conn.execute(
                "SELECT public.fn_auth_issue_admin_reset_token(?, ?, ?, ?, ?) AS ok;",
                (actor.id, actor.username, int(target_user_id), token_hash, expires_iso),
            ).fetchone()
            if ok_row is None or not bool(ok_row["ok"]):
                raise KeyError(f"User {target_user_id} not found.")
        return raw_token, expires_iso

    with transaction(db_path, immediate=True) as conn:
        user_row = conn.execute(
            "SELECT id, username FROM users WHERE id = ?;", (int(target_user_id),)
        ).fetchone()
        if user_row is None:
            raise KeyError(f"User {target_user_id} not found.")
        conn.execute(
            "UPDATE password_reset_tokens SET used_at = ?, reset_proof_hash = NULL "
            "WHERE user_id = ? AND used_at IS NULL;",
            (now_iso, int(target_user_id)),
        )
        conn.execute(
            """
            INSERT INTO password_reset_tokens (
                user_id, token_hash, issued_by_user_id, channel, expires_at, created_at
            ) VALUES (?, ?, ?, 'admin_token', ?, ?);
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
    db_path: DbTarget,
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
    new_hash = hash_password(new_password)

    if is_postgres_target(db_path):
        with transaction(db_path) as conn:
            res = conn.execute(
                "SELECT * FROM public.fn_auth_redeem_password_reset(?, ?, ?);",
                (cleaned_id, token_hash, new_hash),
            ).fetchone()
            if res is None or not bool(res["ok"]):
                reason = str(res["reason"]) if res is not None else "invalid_identifier"
                if reason == "expired_token":
                    raise AuthenticationError("Recovery token has expired.")
                if reason == "invalid_or_used_token":
                    raise AuthenticationError("Invalid or already-used recovery token.")
                raise AuthenticationError("Invalid recovery token or account identifier.")
            return _row_to_user(res)

    now = datetime.now(UTC)
    now_iso = now.isoformat(timespec="seconds")
    pending_err: AuthError | None = None
    updated_user: AuthenticatedUser | None = None

    with transaction(db_path, immediate=True) as conn:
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
                WHERE user_id = ? AND token_hash = ? AND channel = 'admin_token';
                """,
                (uid, token_hash),
            ).fetchone()
            expires_dt = _parse_db_datetime(tok_row["expires_at"]) if tok_row is not None else None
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
            elif expires_dt is not None and now > expires_dt:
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
                    "UPDATE password_reset_tokens SET used_at = ?, reset_proof_hash = NULL "
                    "WHERE user_id = ? AND used_at IS NULL;",
                    (now_iso, uid),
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


def _invalidate_otp_challenge(
    db_path: DbTarget,
    *,
    challenge_id: int,
    target_email_hash: str,
    reason: str,
) -> None:
    now_iso = utc_now_iso()
    safe_reason = redact_sensitive_text(reason)[:200]
    if is_postgres_target(db_path):
        with transaction(db_path) as conn:
            conn.execute(
                "SELECT public.fn_auth_invalidate_reset_otp(?, ?, ?);",
                (challenge_id, target_email_hash, safe_reason),
            )
        return
    with transaction(db_path, immediate=True) as conn:
        conn.execute(
            "UPDATE password_reset_tokens SET used_at = ?, reset_proof_hash = NULL "
            "WHERE id = ? AND used_at IS NULL;",
            (now_iso, challenge_id),
        )
        conn.execute(
            """
            INSERT INTO auth_events (
                user_id, identifier_masked, portal, event_type, status, reason, created_at
            ) VALUES (NULL, ?, 'user', 'password_reset_otp_delivery_failed', 'failure', ?, ?);
            """,
            (target_email_hash, safe_reason, now_iso),
        )


def request_password_reset_otp(
    db_path: DbTarget,
    *,
    email: str,
    settings: AppSettings,
    email_provider: EmailDeliveryProvider | None = None,
) -> OtpIssueOutcome:
    """Issue and email a single-use 6-digit password reset OTP with anti-enumeration guards."""
    pepper = settings.require_otp_pepper_bytes()
    norm_email = _normalize_email(email)
    target_email_hash = compute_email_hmac(norm_email, pepper)

    provider = email_provider if email_provider is not None else build_email_provider(settings)
    if isinstance(provider, DisabledEmailProvider):
        raise EmailDeliveryError(
            "Password reset email delivery is not configured on this deployment."
        )

    otp_code = f"{secrets.randbelow(10**PASSWORD_RESET_OTP_LENGTH):0{PASSWORD_RESET_OTP_LENGTH}d}"
    salt = secrets.token_hex(16)
    now = datetime.now(UTC)
    now_iso = now.isoformat(timespec="seconds")
    hour_ago_iso = (now - timedelta(hours=1)).isoformat(timespec="seconds")
    expires_iso = (now + timedelta(minutes=PASSWORD_RESET_OTP_TTL_MINUTES)).isoformat(
        timespec="seconds"
    )

    challenge_id: int | None = None
    should_send = False

    if is_postgres_target(db_path):
        with transaction(db_path) as conn:
            user_row = conn.execute(
                "SELECT id FROM public.fn_auth_lookup_login(?);",
                (norm_email,),
            ).fetchone()
            uid_for_hmac = int(user_row["id"]) if user_row is not None else 0
            token_hash = _hash_reset_otp(otp_code, uid_for_hmac, salt, pepper)
            res = conn.execute(
                "SELECT * FROM public.fn_auth_issue_reset_otp(?, ?, ?, ?, ?, ?, ?);",
                (
                    norm_email,
                    target_email_hash,
                    token_hash,
                    PASSWORD_RESET_OTP_TTL_MINUTES,
                    PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS,
                    PASSWORD_RESET_OTP_HOURLY_LIMIT,
                    PASSWORD_RESET_OTP_GLOBAL_HOURLY_LIMIT,
                ),
            ).fetchone()
            if res is not None and bool(res["should_send"]) and res["challenge_id"] is not None:
                challenge_id = int(res["challenge_id"])
                should_send = True
    else:
        with transaction(db_path, immediate=True) as conn:
            email_stat = conn.execute(
                """
                SELECT COUNT(*) AS cnt, MAX(created_at) AS last_at
                FROM auth_events
                WHERE event_type IN ('password_reset_otp_requested', 'password_reset_otp_sent')
                  AND identifier_masked = ?
                  AND created_at >= ?;
                """,
                (target_email_hash, hour_ago_iso),
            ).fetchone()
            email_cnt = int(email_stat["cnt"]) if email_stat is not None else 0
            last_req_dt = (
                _parse_db_datetime(email_stat["last_at"]) if email_stat is not None else None
            )

            suppression_reason: str | None = None
            if last_req_dt is not None and now < (
                last_req_dt + timedelta(seconds=PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS)
            ):
                suppression_reason = "resend_cooldown"
            elif email_cnt >= PASSWORD_RESET_OTP_HOURLY_LIMIT:
                suppression_reason = "per_email_hourly_limit"

            if suppression_reason is not None:
                conn.execute(
                    """
                    INSERT INTO auth_events (
                        user_id, identifier_masked, portal, event_type, status, reason, created_at
                    ) VALUES (NULL, ?, 'user', 'password_reset_otp_suppressed', 'denied', ?, ?);
                    """,
                    (target_email_hash, suppression_reason, now_iso),
                )
            else:
                u_row = conn.execute(
                    "SELECT id, is_active, approval_status FROM users "
                    "WHERE LOWER(email) = ? LIMIT 1;",
                    (norm_email,),
                ).fetchone()
                if (
                    u_row is None
                    or not bool(u_row["is_active"])
                    or str(u_row["approval_status"]) != "approved"
                ):
                    conn.execute(
                        """
                        INSERT INTO auth_events (
                            user_id, identifier_masked, portal, event_type, status,
                            reason, created_at
                        ) VALUES (
                            NULL, ?, 'user', 'password_reset_otp_requested', 'success', '', ?
                        );
                        """,
                        (target_email_hash, now_iso),
                    )
                    if u_row is None:
                        suppressed_uid = None
                        reason = "unknown_email"
                    else:
                        suppressed_uid = int(u_row["id"])
                        reason = (
                            "inactive_account"
                            if not bool(u_row["is_active"])
                            else f"status_{u_row['approval_status']}"
                        )
                    conn.execute(
                        """
                        INSERT INTO auth_events (
                            user_id, identifier_masked, portal, event_type, status,
                            reason, created_at
                        ) VALUES (
                            ?, ?, 'user', 'password_reset_otp_suppressed', 'denied', ?, ?
                        );
                        """,
                        (suppressed_uid, target_email_hash, reason, now_iso),
                    )
                else:
                    uid = int(u_row["id"])
                    global_row = conn.execute(
                        """
                        SELECT COUNT(*) AS cnt
                        FROM auth_events
                        WHERE event_type = 'password_reset_otp_sent'
                          AND created_at >= ?;
                        """,
                        (hour_ago_iso,),
                    ).fetchone()
                    global_cnt = int(global_row["cnt"]) if global_row is not None else 0
                    if global_cnt >= PASSWORD_RESET_OTP_GLOBAL_HOURLY_LIMIT:
                        conn.execute(
                            """
                            INSERT INTO auth_events (
                                user_id, identifier_masked, portal, event_type, status,
                                reason, created_at
                            ) VALUES (
                                ?, ?, 'user', 'password_reset_otp_suppressed', 'denied',
                                'global_hourly_limit', ?
                            );
                            """,
                            (uid, target_email_hash, now_iso),
                        )
                    else:
                        token_hash = _hash_reset_otp(otp_code, uid, salt, pepper)
                        conn.execute(
                            "UPDATE password_reset_tokens SET used_at = ?, reset_proof_hash = NULL "
                            "WHERE user_id = ? AND channel = 'email_otp' AND used_at IS NULL;",
                            (now_iso, uid),
                        )
                        cur_row = conn.execute(
                            """
                            INSERT INTO password_reset_tokens (
                                user_id, token_hash, issued_by_user_id, channel, target_email_hash,
                                attempt_count, max_attempts, expires_at, created_at
                            ) VALUES (?, ?, NULL, 'email_otp', ?, 0, ?, ?, ?)
                            RETURNING id;
                            """,
                            (
                                uid,
                                token_hash,
                                target_email_hash,
                                PASSWORD_RESET_OTP_MAX_ATTEMPTS,
                                expires_iso,
                                now_iso,
                            ),
                        ).fetchone()
                        if cur_row is not None:
                            challenge_id = int(cur_row["id"])
                            should_send = True
                            conn.execute(
                                """
                                INSERT INTO auth_events (
                                    user_id, identifier_masked, portal, event_type, status,
                                    reason, created_at
                                ) VALUES (
                                    ?, ?, 'user', 'password_reset_otp_sent', 'success', '', ?
                                );
                                """,
                                (uid, target_email_hash, now_iso),
                            )

    if not should_send or challenge_id is None:
        return OtpIssueOutcome(
            neutral_message=OTP_REQUEST_NEUTRAL_MESSAGE,
            delivery_status="suppressed",
        )

    try:
        provider.send_password_reset_otp(
            to_email=norm_email,
            otp_code=otp_code,
            expires_minutes=PASSWORD_RESET_OTP_TTL_MINUTES,
        )
    except Exception as exc:
        _invalidate_otp_challenge(
            db_path,
            challenge_id=challenge_id,
            target_email_hash=target_email_hash,
            reason=str(exc) or "email_delivery_failed",
        )
        return OtpIssueOutcome(
            neutral_message=OTP_REQUEST_NEUTRAL_MESSAGE,
            delivery_status="delivery_failed",
        )

    return OtpIssueOutcome(
        neutral_message=OTP_REQUEST_NEUTRAL_MESSAGE,
        delivery_status="sent",
    )


def verify_password_reset_otp(
    db_path: DbTarget,
    *,
    email: str,
    otp_code: str,
    settings: AppSettings,
) -> str:
    """Verify a single-use 6-digit Email OTP atomically and return a single-use reset proof."""
    pepper = settings.require_otp_pepper_bytes()
    norm_email = _normalize_email(email)
    target_email_hash = compute_email_hmac(norm_email, pepper)
    cleaned_otp = otp_code.strip()
    if len(cleaned_otp) != PASSWORD_RESET_OTP_LENGTH or not cleaned_otp.isdigit():
        raise AuthenticationError("Invalid or expired verification code.")

    reset_proof = secrets.token_urlsafe(32)
    proof_hash = hashlib.sha256(reset_proof.encode("utf-8")).hexdigest()
    now = datetime.now(UTC)
    now_iso = now.isoformat(timespec="seconds")
    pending_err: AuthError | None = None

    if is_postgres_target(db_path):
        with transaction(db_path) as conn:
            chal = conn.execute(
                "SELECT * FROM public.fn_auth_lock_active_otp(?);",
                (target_email_hash,),
            ).fetchone()
            if chal is None:
                conn.execute(
                    "SELECT public.fn_auth_record_otp_verify_outcome(?, ?, ?, ?, ?);",
                    (None, target_email_hash, False, None, "no_active_otp"),
                )
                pending_err = AuthenticationError("Invalid or expired verification code.")
            else:
                chal_id = int(chal["challenge_id"])
                uid = int(chal["user_id"])
                is_expired = bool(chal["is_expired"])
                attempts = int(chal["attempt_count"])
                max_attempts = int(chal["max_attempts"])
                if is_expired or attempts >= max_attempts:
                    conn.execute(
                        "SELECT public.fn_auth_record_otp_verify_outcome(?, ?, ?, ?, ?);",
                        (chal_id, target_email_hash, False, None, "expired_or_exhausted"),
                    )
                    pending_err = AuthenticationError("Invalid or expired verification code.")
                else:
                    matched = _verify_reset_otp_digest(
                        str(chal["token_hash"]),
                        cleaned_otp,
                        uid,
                        pepper,
                    )
                    ok_row = conn.execute(
                        "SELECT public.fn_auth_record_otp_verify_outcome(?, ?, ?, ?, ?) AS ok;",
                        (
                            chal_id,
                            target_email_hash,
                            matched,
                            proof_hash if matched else None,
                            "" if matched else "invalid_otp",
                        ),
                    ).fetchone()
                    if ok_row is None or not bool(ok_row["ok"]):
                        pending_err = AuthenticationError("Invalid or expired verification code.")
    else:
        with transaction(db_path, immediate=True) as conn:
            chal = conn.execute(
                """
                SELECT id, user_id, token_hash, attempt_count, max_attempts, expires_at, used_at
                FROM password_reset_tokens
                WHERE target_email_hash = ?
                  AND channel = 'email_otp'
                  AND used_at IS NULL
                  AND verified_at IS NULL
                ORDER BY id DESC
                LIMIT 1;
                """,
                (target_email_hash,),
            ).fetchone()
            if chal is None:
                conn.execute(
                    """
                    INSERT INTO auth_events (
                        user_id, identifier_masked, portal, event_type, status, reason, created_at
                    ) VALUES (NULL, ?, 'user', 'password_reset_otp_failed', 'failure', 'no_active_otp', ?);
                    """,
                    (target_email_hash, now_iso),
                )
                pending_err = AuthenticationError("Invalid or expired verification code.")
            else:
                chal_id = int(chal["id"])
                uid = int(chal["user_id"])
                attempts = int(chal["attempt_count"])
                max_attempts = int(chal["max_attempts"])
                expires_dt = _parse_db_datetime(chal["expires_at"])
                if expires_dt is None or now > expires_dt or attempts >= max_attempts:
                    conn.execute(
                        "UPDATE password_reset_tokens SET used_at = ?, reset_proof_hash = NULL "
                        "WHERE id = ? AND used_at IS NULL;",
                        (now_iso, chal_id),
                    )
                    conn.execute(
                        """
                        INSERT INTO auth_events (
                            user_id, identifier_masked, portal, event_type, status, reason, created_at
                        ) VALUES (?, ?, 'user', 'password_reset_otp_failed', 'failure', 'expired_or_exhausted', ?);
                        """,
                        (uid, target_email_hash, now_iso),
                    )
                    pending_err = AuthenticationError("Invalid or expired verification code.")
                elif not _verify_reset_otp_digest(str(chal["token_hash"]), cleaned_otp, uid, pepper):
                    next_attempts = attempts + 1
                    exhausted = next_attempts >= max_attempts
                    conn.execute(
                        """
                        UPDATE password_reset_tokens
                        SET attempt_count = attempt_count + 1,
                            used_at = CASE WHEN attempt_count + 1 >= max_attempts THEN ? ELSE used_at END,
                            reset_proof_hash = CASE
                                WHEN attempt_count + 1 >= max_attempts THEN NULL ELSE reset_proof_hash
                            END
                        WHERE id = ? AND used_at IS NULL;
                        """,
                        (now_iso, chal_id),
                    )
                    conn.execute(
                        """
                        INSERT INTO auth_events (
                            user_id, identifier_masked, portal, event_type, status, reason, created_at
                        ) VALUES (?, ?, 'user', 'password_reset_otp_failed', 'failure', ?, ?);
                        """,
                        (
                            uid,
                            target_email_hash,
                            "max_attempts_exceeded" if exhausted else "invalid_otp",
                            now_iso,
                        ),
                    )
                    pending_err = AuthenticationError("Invalid or expired verification code.")
                else:
                    upd = conn.execute(
                        """
                        UPDATE password_reset_tokens
                        SET verified_at = ?, reset_proof_hash = ?
                        WHERE id = ? AND used_at IS NULL AND verified_at IS NULL
                          AND attempt_count < max_attempts;
                        """,
                        (now_iso, proof_hash, chal_id),
                    )
                    if int(upd.rowcount or 0) != 1:
                        pending_err = AuthenticationError("Invalid or expired verification code.")
                    else:
                        conn.execute(
                            """
                            INSERT INTO auth_events (
                                user_id, identifier_masked, portal, event_type, status, reason, created_at
                            ) VALUES (?, ?, 'user', 'password_reset_otp_verified', 'success', '', ?);
                            """,
                            (uid, target_email_hash, now_iso),
                        )

    if pending_err is not None:
        raise pending_err
    return reset_proof


def complete_otp_password_reset(
    db_path: DbTarget,
    *,
    email: str,
    reset_proof: str,
    new_password: str,
    settings: AppSettings,
) -> None:
    """Redeem verified OTP proof atomically, update Argon2id password, and invalidate resets."""
    pepper = settings.require_otp_pepper_bytes()
    norm_email = _normalize_email(email)
    target_email_hash = compute_email_hmac(norm_email, pepper)
    cleaned_proof = reset_proof.strip()
    if not cleaned_proof:
        raise AuthenticationError("Verification expired. Request a new verification code.")

    pw_errors = validate_password_strength(new_password)
    if pw_errors:
        raise AuthValidationError(" ".join(pw_errors))

    # Compute CPU-heavy Argon2id hash before acquiring serialized database locks.
    new_hash = hash_password(new_password)
    proof_hash = hashlib.sha256(cleaned_proof.encode("utf-8")).hexdigest()
    now = datetime.now(UTC)
    now_iso = now.isoformat(timespec="seconds")
    pending_err: AuthError | None = None

    if is_postgres_target(db_path):
        with transaction(db_path) as conn:
            res = conn.execute(
                "SELECT public.fn_auth_complete_otp_reset(?, ?, ?) AS ok;",
                (target_email_hash, proof_hash, new_hash),
            ).fetchone()
            if res is None or not bool(res["ok"]):
                pending_err = AuthenticationError(
                    "Invalid or expired password reset verification."
                )
        if pending_err is not None:
            raise pending_err
        return

    with transaction(db_path, immediate=True) as conn:
        chal = conn.execute(
            """
            SELECT id, user_id, verified_at, reset_proof_hash, attempt_count, max_attempts, expires_at, used_at
            FROM password_reset_tokens
            WHERE target_email_hash = ?
              AND channel = 'email_otp'
              AND used_at IS NULL
            ORDER BY id DESC
            LIMIT 1;
            """,
            (target_email_hash,),
        ).fetchone()
        expires_dt = _parse_db_datetime(chal["expires_at"]) if chal is not None else None
        stored_proof = str(chal["reset_proof_hash"] or "") if chal is not None else ""
        if chal is None:
            conn.execute(
                """
                INSERT INTO auth_events (
                    user_id, identifier_masked, portal, event_type, status, reason, created_at
                ) VALUES (
                    NULL, ?, 'user', 'password_reset_failed', 'failure',
                    'invalid_or_expired_proof', ?
                );
                """,
                (target_email_hash, now_iso),
            )
            pending_err = AuthenticationError("Invalid or expired password reset verification.")
        elif (
            chal["used_at"] is not None
            or expires_dt is None
            or now > expires_dt
            or int(chal["attempt_count"]) >= int(chal["max_attempts"])
        ):
            if chal["used_at"] is None:
                conn.execute(
                    "UPDATE password_reset_tokens SET used_at = ?, reset_proof_hash = NULL "
                    "WHERE id = ? AND used_at IS NULL;",
                    (now_iso, int(chal["id"])),
                )
            conn.execute(
                """
                INSERT INTO auth_events (
                    user_id, identifier_masked, portal, event_type, status, reason, created_at
                ) VALUES (
                    ?, ?, 'user', 'password_reset_failed', 'failure',
                    'expired_or_exhausted', ?
                );
                """,
                (int(chal["user_id"]), target_email_hash, now_iso),
            )
            pending_err = AuthenticationError("Invalid or expired password reset verification.")
        elif chal["verified_at"] is None or not stored_proof:
            conn.execute(
                """
                INSERT INTO auth_events (
                    user_id, identifier_masked, portal, event_type, status, reason, created_at
                ) VALUES (
                    ?, ?, 'user', 'password_reset_failed', 'failure',
                    'unverified_challenge', ?
                );
                """,
                (int(chal["user_id"]), target_email_hash, now_iso),
            )
            pending_err = AuthenticationError("Invalid or expired password reset verification.")
        elif not hmac.compare_digest(stored_proof, proof_hash):
            next_attempts = int(chal["attempt_count"]) + 1
            exhausted = next_attempts >= int(chal["max_attempts"])
            conn.execute(
                """
                UPDATE password_reset_tokens
                SET attempt_count = attempt_count + 1,
                    used_at = CASE WHEN attempt_count + 1 >= max_attempts THEN ? ELSE used_at END,
                    reset_proof_hash = CASE
                        WHEN attempt_count + 1 >= max_attempts THEN NULL ELSE reset_proof_hash
                    END
                WHERE id = ? AND used_at IS NULL;
                """,
                (now_iso, int(chal["id"])),
            )
            conn.execute(
                """
                INSERT INTO auth_events (
                    user_id, identifier_masked, portal, event_type, status, reason, created_at
                ) VALUES (?, ?, 'user', 'password_reset_failed', 'failure', ?, ?);
                """,
                (
                    int(chal["user_id"]),
                    target_email_hash,
                    "proof_max_attempts_exceeded" if exhausted else "invalid_proof",
                    now_iso,
                ),
            )
            pending_err = AuthenticationError("Invalid or expired password reset verification.")
        else:
            uid = int(chal["user_id"])
            u_row = conn.execute(
                "SELECT id, username, is_active, approval_status FROM users WHERE id = ?;",
                (uid,),
            ).fetchone()
            if (
                u_row is None
                or not bool(u_row["is_active"])
                or str(u_row["approval_status"]) != "approved"
            ):
                conn.execute(
                    "UPDATE password_reset_tokens SET used_at = ?, reset_proof_hash = NULL "
                    "WHERE user_id = ? AND used_at IS NULL;",
                    (now_iso, uid),
                )
                pending_err = AuthenticationError("Invalid or expired password reset verification.")
            else:
                uname = str(u_row["username"])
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
                    "UPDATE password_reset_tokens SET used_at = ?, reset_proof_hash = NULL "
                    "WHERE user_id = ? AND used_at IS NULL;",
                    (now_iso, uid),
                )
                record_auth_event(
                    conn,
                    user_id=uid,
                    identifier=uname,
                    portal="user",
                    event_type="password_reset_completed",
                    status="success",
                    reason="email_otp",
                )
                record_audit_event(
                    conn,
                    user_id=uid,
                    actor_username=uname,
                    action="password_reset_completed",
                    resource_type="user",
                    resource_id=str(uid),
                    status="success",
                    details={"channel": "email_otp"},
                )

    if pending_err is not None:
        raise pending_err
