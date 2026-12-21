"""Database-backed security audit logging with automatic secret redaction."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from careerlens.db.connection import (
    DbConnection,
    DbContext,
    DbTarget,
    is_db_connection,
    transaction,
)
from careerlens.security.logging_utils import REDACTED, redact_sensitive_text

if TYPE_CHECKING:
    from careerlens.security.auth import AuthenticatedUser

AuditStatus = Literal["success", "failure", "denied"]

_SENSITIVE_DETAIL_KEYS: frozenset[str] = frozenset(
    {
        "app_id",
        "app_key",
        "api_key",
        "apikey",
        "x_api_key",
        "password",
        "passwd",
        "db_password",
        "smtp_password",
        "secret",
        "mfa_secret",
        "token",
        "access_token",
        "refresh_token",
        "token_hash",
        "password_hash",
        "authorization",
        "cookie",
        "set_cookie",
        "otp",
        "otp_code",
        "otp_pepper",
        "pepper",
        "careerlens_otp_pepper",
        "reset_proof",
        "reset_proof_hash",
        "target_email_hash",
        "resend_api_key",
        "service_role_key",
        "supabase_service_role_key",
        "db_url",
        "db_owner_url",
        "owner_url",
        "database_url",
        "careerlens_db_url",
        "careerlens_db_owner_url",
    }
)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format (second precision)."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _sanitize_detail_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): (
                REDACTED
                if str(k).strip().lower() in _SENSITIVE_DETAIL_KEYS
                else _sanitize_detail_value(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_detail_value(item) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value


def _insert_audit_row(
    conn: DbConnection,
    *,
    user_id: int | None,
    actor_username: str,
    action: str,
    resource_type: str,
    resource_id: str | None,
    status: AuditStatus,
    details: dict[str, Any] | None,
) -> int:
    sanitized_details = _sanitize_detail_value(details or {})
    serialized = json.dumps(sanitized_details, ensure_ascii=False, default=str)
    redacted_actor = redact_sensitive_text(actor_username.strip() or "anonymous")[:64]

    safe_user_id = user_id
    if safe_user_id is not None:
        exists = conn.execute("SELECT 1 FROM users WHERE id = ?;", (safe_user_id,)).fetchone()
        if exists is None:
            safe_user_id = None

    row = conn.execute(
        """
        INSERT INTO audit_logs (
            user_id, actor_username, action, resource_type,
            resource_id, status, details_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id;
        """,
        (
            safe_user_id,
            redacted_actor,
            action.strip(),
            resource_type.strip(),
            resource_id,
            status,
            serialized,
            utc_now_iso(),
        ),
    ).fetchone()
    return int(row["id"] or 0) if row is not None else 0


def record_audit_event(
    target: DbConnection | DbTarget,
    *,
    actor_username: str,
    action: str,
    resource_type: str,
    status: AuditStatus,
    user_id: int | None = None,
    resource_id: str | None = None,
    details: dict[str, Any] | None = None,
    context: DbContext | None = None,
) -> int:
    """Persist a security audit event using parameterized SQL and secret redaction."""
    if is_db_connection(target):
        return _insert_audit_row(
            target,  # type: ignore[arg-type]
            user_id=user_id,
            actor_username=actor_username,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            status=status,
            details=details,
        )

    with transaction(target, context=context) as conn:  # type: ignore[arg-type]
        return _insert_audit_row(
            conn,
            user_id=user_id,
            actor_username=actor_username,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            status=status,
            details=details,
        )


def list_audit_events(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser | None = None,
    context: DbContext | None = None,
    limit: int = 100,
    status_filter: AuditStatus | None = None,
    action_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch recent audit log records newest-first with optional parameterized filters."""
    safe_limit = max(1, min(int(limit), 1000))
    clauses: list[str] = []
    params: list[Any] = []

    if status_filter is not None:
        clauses.append("status = ?")
        params.append(status_filter)
    if action_filter is not None and action_filter.strip():
        clauses.append("action = ?")
        params.append(action_filter.strip())

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(safe_limit)

    eff_ctx = (
        DbContext(user_id=actor.id, role=actor.role)
        if actor is not None
        else context
    )
    with transaction(db_path, read_only=True, context=eff_ctx) as conn:
        rows = conn.execute(
            f"""
            SELECT id, user_id, actor_username, action, resource_type,
                   resource_id, status, details_json, created_at
            FROM audit_logs
            {where_sql}
            ORDER BY id DESC
            LIMIT ?;
            """,  # noqa: S608 - clauses constructed strictly from static literals
            params,
        ).fetchall()
        return [
            {
                "id": row["id"],
                "user_id": row["user_id"],
                "actor_username": row["actor_username"],
                "action": row["action"],
                "resource_type": row["resource_type"],
                "resource_id": row["resource_id"],
                "status": row["status"],
                "details": json.loads(row["details_json"] or "{}"),
                "created_at": row["created_at"],
            }
            for row in rows
        ]
