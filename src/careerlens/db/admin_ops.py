"""RBAC-guarded Phase 7 Administrative Operations, User Approval, Taxonomy CRUD & Monitoring."""

from __future__ import annotations

import csv
import io
import json
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from careerlens.config import AppSettings
from careerlens.constants import (
    ACCOUNT_APPROVAL_STATUSES,
    ALLOWED_ISCO_PREFIXES,
    ALLOWED_SPECIAL_ISCO_CODES,
    DEFAULT_ACTIVE_USER_WINDOW_DAYS,
    DEFAULT_SESSION_TIMEOUT_MINUTES,
    IT_CATEGORY_BY_NAME,
    IT_CATEGORY_NAMES,
)
from careerlens.db.connection import (
    DbContext,
    DbTarget,
    database_exists,
    get_connection,
    is_operational_error,
    is_postgres_connection,
    is_postgres_target,
    sql_iso_date_expr,
    transaction,
)
from careerlens.db.repositories import get_taxonomy_quality_summary
from careerlens.security.audit import record_audit_event, utc_now_iso
from careerlens.security.auth import AuthenticatedUser, require_admin

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _admin_ctx(actor: AuthenticatedUser) -> DbContext:
    return DbContext(user_id=actor.id, role=actor.role)


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        return int(path.stat().st_size)
    return int(sum(p.stat().st_size for p in path.rglob("*") if p.is_file()))


# ---------------------------------------------------------------------------
# System Configuration Settings (RBAC-Protected for Writes)
# ---------------------------------------------------------------------------


_SESSION_TIMEOUT_TTL_SECONDS = 60.0
_SESSION_TIMEOUT_LOCK = threading.Lock()
_SESSION_TIMEOUT_CACHE: dict[str, tuple[float, int]] = {}


def _session_timeout_cache_key(db_path: DbTarget) -> str:
    """Return a secret-free key identifying the active database target for timeout caching."""
    if isinstance(db_path, Path):
        return f"sqlite:{db_path.resolve()}"
    if getattr(db_path, "has_postgres_config", False):
        return f"postgres:{db_path.redacted_database_target()}"
    return f"sqlite:{db_path.db_path.resolve()}"


def clear_session_timeout_cache(db_path: DbTarget | None = None) -> None:
    """Invalidate cached non-secret session_timeout_minutes value(s)."""
    with _SESSION_TIMEOUT_LOCK:
        if db_path is None:
            _SESSION_TIMEOUT_CACHE.clear()
        else:
            _SESSION_TIMEOUT_CACHE.pop(_session_timeout_cache_key(db_path), None)


def get_session_timeout_minutes(db_path: DbTarget) -> int:
    """Return validated session_timeout_minutes with a short TTL cache (non-secret setting)."""
    if not database_exists(db_path):
        return DEFAULT_SESSION_TIMEOUT_MINUTES
    cache_key = _session_timeout_cache_key(db_path)
    now_mono = time.monotonic()
    with _SESSION_TIMEOUT_LOCK:
        cached = _SESSION_TIMEOUT_CACHE.get(cache_key)
        if cached is not None and cached[0] > now_mono:
            return cached[1]
    try:
        with transaction(db_path, read_only=True) as conn:
            row = conn.execute(
                "SELECT setting_value FROM system_settings WHERE setting_key = ?;",
                ("session_timeout_minutes",),
            ).fetchone()
            if row and str(row["setting_value"]).isdigit():
                val = max(5, min(1440, int(row["setting_value"])))
                with _SESSION_TIMEOUT_LOCK:
                    _SESSION_TIMEOUT_CACHE[cache_key] = (
                        time.monotonic() + _SESSION_TIMEOUT_TTL_SECONDS,
                        val,
                    )
                return val
    except Exception as exc:
        if is_operational_error(exc) or isinstance(exc, ValueError):
            return DEFAULT_SESSION_TIMEOUT_MINUTES
        raise
    return DEFAULT_SESSION_TIMEOUT_MINUTES


def get_system_settings_map(db_path: DbTarget) -> dict[str, str]:
    """Return current configurable system settings with safe defaults."""
    defaults = {
        "require_manual_user_approval": "0",
        "session_timeout_minutes": str(DEFAULT_SESSION_TIMEOUT_MINUTES),
        "active_user_window_days": str(DEFAULT_ACTIVE_USER_WINDOW_DAYS),
        "password_recovery_enabled": "1",
    }
    if not database_exists(db_path):
        return defaults
    conn = get_connection(db_path, read_only=True, context=DbContext(system_scope=True))
    try:
        rows = conn.execute("SELECT setting_key, setting_value FROM system_settings;").fetchall()
        for row in rows:
            defaults[str(row["setting_key"])] = str(row["setting_value"])
        return defaults
    finally:
        conn.close()


def update_system_setting(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    setting_key: str,
    setting_value: str,
) -> dict[str, str]:
    """Update a validated administrative configuration setting and log audit trail."""
    require_admin(actor, db_path=db_path, resource=f"system_setting:{setting_key}")
    allowed_keys = {
        "require_manual_user_approval",
        "session_timeout_minutes",
        "active_user_window_days",
        "password_recovery_enabled",
    }
    if setting_key not in allowed_keys:
        raise ValueError(f"Unsupported system setting: {setting_key}")

    cleaned_val = setting_value.strip()
    if setting_key in {"require_manual_user_approval", "password_recovery_enabled"}:
        if cleaned_val not in {"0", "1"}:
            raise ValueError(f"{setting_key} must be '0' or '1'.")
    elif setting_key == "session_timeout_minutes":
        if not cleaned_val.isdigit() or not (5 <= int(cleaned_val) <= 1440):
            raise ValueError("session_timeout_minutes must be an integer between 5 and 1440.")
    elif setting_key == "active_user_window_days":
        if not cleaned_val.isdigit() or not (1 <= int(cleaned_val) <= 365):
            raise ValueError("active_user_window_days must be an integer between 1 and 365.")

    now_iso = utc_now_iso()
    with transaction(db_path, context=DbContext(user_id=actor.id, role=actor.role)) as conn:
        conn.execute(
            """
            INSERT INTO system_settings (setting_key, setting_value, updated_by_user_id, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(setting_key) DO UPDATE SET
                setting_value = excluded.setting_value,
                updated_by_user_id = excluded.updated_by_user_id,
                updated_at = excluded.updated_at;
            """,
            (setting_key, cleaned_val, actor.id, now_iso),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="admin_config_change",
            resource_type="system_settings",
            resource_id=setting_key,
            status="success",
            details={"setting_value": cleaned_val},
        )
    if setting_key == "session_timeout_minutes":
        clear_session_timeout_cache(db_path)
    return get_system_settings_map(db_path)


# ---------------------------------------------------------------------------
# Admin Dashboard Metrics & Notifications (Real Database Counts Only)
# ---------------------------------------------------------------------------


def get_extended_admin_dashboard(
    db_path: Path,
    settings: AppSettings,
    *,
    actor: AuthenticatedUser,
) -> dict[str, Any]:
    """Return real aggregated dashboard metrics for Module 5 Administration Dashboard."""
    require_admin(actor, db_path=db_path, resource="admin_extended_dashboard")
    sys_cfg = get_system_settings_map(db_path)
    window_days = max(1, int(sys_cfg.get("active_user_window_days") or 30))
    cutoff_iso = (datetime.now(UTC) - timedelta(days=window_days)).isoformat(timespec="seconds")

    conn = get_connection(db_path, read_only=True, context=_admin_ctx(actor))
    try:
        total_users = conn.execute("SELECT COUNT(*) FROM users;").fetchone()[0]
        approved_users = conn.execute(
            "SELECT COUNT(*) FROM users WHERE approval_status = 'approved';"
        ).fetchone()[0]
        pending_users = conn.execute(
            "SELECT COUNT(*) FROM users WHERE approval_status = 'pending';"
        ).fetchone()[0]
        rejected_users = conn.execute(
            "SELECT COUNT(*) FROM users WHERE approval_status = 'rejected';"
        ).fetchone()[0]
        suspended_users = conn.execute(
            "SELECT COUNT(*) FROM users WHERE approval_status = 'suspended';"
        ).fetchone()[0]
        admin_users = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role = 'admin';"
        ).fetchone()[0]

        # Documented activity definition: approved user with login or activity in window
        active_users = conn.execute(
            """
            SELECT COUNT(DISTINCT u.id)
            FROM users u
            WHERE u.approval_status = 'approved' AND u.is_active = TRUE
              AND (
                  (u.last_login_at IS NOT NULL AND u.last_login_at >= ?)
                  OR EXISTS (
                      SELECT 1 FROM audit_logs al
                      WHERE al.user_id = u.id AND al.created_at >= ?
                  )
                  OR EXISTS (
                      SELECT 1 FROM resumes r
                      WHERE r.user_id = u.id AND r.uploaded_at >= ?
                  )
              );
            """,
            (cutoff_iso, cutoff_iso, cutoff_iso),
        ).fetchone()[0]

        resumes_count = conn.execute("SELECT COUNT(*) FROM resumes;").fetchone()[0]
        recs_count = conn.execute("SELECT COUNT(*) FROM career_recommendations;").fetchone()[0]
        active_occs = conn.execute(
            """
            SELECT COUNT(*) FROM occupations o
            INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
            WHERE dv.validation_status = 'active' AND o.is_active = TRUE;
            """
        ).fetchone()[0]
        active_skills = conn.execute(
            """
            SELECT COUNT(*) FROM skills s
            INNER JOIN dataset_versions dv ON dv.id = s.dataset_version_id
            WHERE dv.validation_status = 'active';
            """
        ).fetchone()[0]
        active_categories = conn.execute("SELECT COUNT(*) FROM it_categories;").fetchone()[0]
        active_vacancies = conn.execute(
            "SELECT COUNT(*) FROM job_vacancies WHERE is_active = TRUE;"
        ).fetchone()[0]
        last_job_sync = conn.execute(
            "SELECT MAX(fetched_at) FROM job_vacancies;"
        ).fetchone()[0]
        api_calls = conn.execute("SELECT COUNT(*) FROM api_usage_log;").fetchone()[0]
        api_errors = conn.execute(
            "SELECT COUNT(*) FROM api_usage_log WHERE success = FALSE;"
        ).fetchone()[0]
        unread_admin_notifs = conn.execute(
            "SELECT COUNT(*) FROM admin_notifications WHERE is_read = FALSE;"
        ).fetchone()[0]
        denied_events = conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE status = 'denied';"
        ).fetchone()[0]
        if is_postgres_connection(conn):
            integrity = "PostgreSQL (managed)"
            fk_violations = 0
        else:
            integrity = str(conn.execute("PRAGMA integrity_check;").fetchone()[0])
            fk_violations = len(conn.execute("PRAGMA foreign_key_check;").fetchall())
        latest_backup = conn.execute(
            "SELECT backup_filename, created_at FROM backup_history ORDER BY id DESC LIMIT 1;"
        ).fetchone()
        recent_admin_actions = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, actor_username, action, resource_type, resource_id, status, created_at
                FROM audit_logs
                WHERE action LIKE 'admin%'
                   OR action LIKE 'user_%'
                   OR action LIKE 'dataset_%'
                   OR action LIKE 'password_recovery%'
                   OR action IN (
                       'rbac_denied',
                       'portal_mismatch',
                       'backup_create',
                       'backup_restore'
                   )
                ORDER BY id DESC
                LIMIT 15;
                """
            ).fetchall()
        ]

        return {
            "total_users": int(total_users),
            "approved_users": int(approved_users),
            "pending_users": int(pending_users),
            "rejected_users": int(rejected_users),
            "suspended_users": int(suspended_users),
            "admin_users": int(admin_users),
            "active_users": int(active_users),
            "active_window_days": window_days,
            "resumes_count": int(resumes_count),
            "recommendations_count": int(recs_count),
            "active_occupations_count": int(active_occs),
            "active_skills_count": int(active_skills),
            "active_categories_count": int(active_categories),
            "active_vacancies_count": int(active_vacancies),
            "last_job_sync": last_job_sync,
            "configured_job_providers": list(settings.configured_job_providers),
            "api_calls_total": int(api_calls),
            "api_errors_total": int(api_errors),
            "ai_configured": settings.has_gemini_credentials,
            "ai_model": settings.gemini_model,
            "unread_admin_notifications": int(unread_admin_notifs),
            "audit_denied_total": int(denied_events),
            "sqlite_integrity": integrity,
            "fk_violations": int(fk_violations),
            "latest_backup": dict(latest_backup) if latest_backup else None,
            "recent_admin_actions": recent_admin_actions,
            "manual_approval_enabled": sys_cfg.get("require_manual_user_approval") == "1",
        }
    finally:
        conn.close()


def list_admin_notifications(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    unread_only: bool = False,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """List administrative alerts (such as pending registrations) cleanly."""
    require_admin(actor, db_path=db_path, resource="admin_notifications")
    where = "WHERE is_read = FALSE" if unread_only else ""
    conn = get_connection(db_path, read_only=True, context=DbContext(user_id=actor.id, role=actor.role))
    try:
        rows = conn.execute(
            f"""
            SELECT id, notif_key, title, message, severity, target_user_id, is_read, created_at
            FROM admin_notifications
            {where}
            ORDER BY id DESC
            LIMIT ?;
            """,  # noqa: S608 - static filter clause
            (max(1, min(int(limit), 100)),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def mark_admin_notification_read(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    notification_id: int,
) -> None:
    """Mark an admin inbox notification as read."""
    require_admin(actor, db_path=db_path, resource=f"admin_notif_read:{notification_id}")
    with transaction(db_path, context=DbContext(user_id=actor.id, role=actor.role)) as conn:
        conn.execute(
            "UPDATE admin_notifications SET is_read = TRUE WHERE id = ?;",
            (int(notification_id),),
        )


# ---------------------------------------------------------------------------
# User Management & Account Approval Workflow (Modules 3 & 6)
# ---------------------------------------------------------------------------


def search_users_admin(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    search_query: str = "",
    status_filter: str = "All",
    role_filter: str = "All",
) -> list[dict[str, Any]]:
    """Filter users safely without ever exposing password hashes or raw resume text."""
    require_admin(actor, db_path=db_path, resource="admin_search_users")
    clauses: list[str] = []
    params: list[Any] = []

    q = search_query.strip()
    if q:
        like_q = f"%{q.lower()}%"
        clauses.append(
            "(CAST(u.id AS TEXT) = ? OR LOWER(u.username) LIKE ? "
            "OR LOWER(u.full_name) LIKE ? OR LOWER(u.email) LIKE ?)"
        )
        params.extend([q, like_q, like_q, like_q])
    if status_filter != "All" and status_filter.lower() in ACCOUNT_APPROVAL_STATUSES:
        clauses.append("u.approval_status = ?")
        params.append(status_filter.lower())
    if role_filter != "All" and role_filter.lower() in {"user", "admin"}:
        clauses.append("u.role = ?")
        params.append(role_filter.lower())

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    conn = get_connection(db_path, read_only=True, context=_admin_ctx(actor))
    try:
        rows = conn.execute(
            f"""
            SELECT
                u.id, u.username, u.email, u.full_name, u.role, u.is_active,
                u.approval_status, u.approval_note, u.approved_at, u.mfa_enabled,
                u.failed_login_attempts, u.created_at, u.last_login_at,
                (SELECT COUNT(*) FROM resumes r WHERE r.user_id = u.id) AS resume_count,
                (SELECT COUNT(*) FROM learning_roadmap_items lr WHERE lr.user_id = u.id)
                    AS roadmap_count
            FROM users u
            {where_sql}
            ORDER BY
                CASE u.approval_status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END,
                u.id ASC;
            """,  # noqa: S608 - static parameterized clauses
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def review_user_account(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    new_status: Literal["approved", "rejected", "suspended"],
    reason: str = "",
) -> dict[str, Any]:
    """Approve, reject, suspend, or reactivate a user account with full audit & history."""
    require_admin(actor, db_path=db_path, resource=f"user_review:{target_user_id}:{new_status}")
    if new_status not in {"approved", "rejected", "suspended"}:
        raise ValueError(f"Unsupported review target status: {new_status}")
    if actor.id == int(target_user_id) and new_status != "approved":
        raise ValueError("Administrators cannot reject or suspend their own active account.")

    clean_reason = " ".join(reason.strip().split())[:240]
    now_iso = utc_now_iso()

    with transaction(db_path, context=_admin_ctx(actor)) as conn:
        target = conn.execute(
            """
            SELECT id, username, role, is_active, approval_status
            FROM users
            WHERE id = ?;
            """,
            (int(target_user_id),),
        ).fetchone()
        if target is None:
            raise KeyError(f"User {target_user_id} not found.")

        if str(target["role"]) == "admin" and new_status != "approved":
            active_admins = conn.execute(
                """
                SELECT COUNT(*) FROM users
                WHERE role = 'admin' AND approval_status = 'approved' AND is_active = TRUE;
                """
            ).fetchone()[0]
            if int(active_admins) <= 1 and str(target["approval_status"]) == "approved":
                raise ValueError("Cannot suspend or deactivate the last active administrator.")

        prev_status = str(target["approval_status"] or "approved")
        is_active_flag = new_status == "approved"
        default_note = (
            f"Approved by @{actor.username}"
            if new_status == "approved"
            else f"{new_status.title()} by @{actor.username}"
        )
        note_text = clean_reason or default_note

        conn.execute(
            """
            UPDATE users
            SET approval_status = ?,
                is_active = ?,
                approved_by_user_id = ?,
                approved_at = ?,
                approval_note = ?,
                updated_at = ?
            WHERE id = ?;
            """,
            (new_status, is_active_flag, actor.id, now_iso, note_text, now_iso, int(target_user_id)),
        )
        conn.execute(
            """
            INSERT INTO user_approval_history (
                target_user_id, actor_user_id, actor_username,
                previous_status, new_status, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (
                int(target_user_id),
                actor.id,
                actor.username,
                prev_status,
                new_status,
                note_text,
                now_iso,
            ),
        )
        conn.execute(
            "UPDATE admin_notifications SET is_read = TRUE WHERE target_user_id = ?;",
            (int(target_user_id),),
        )
        if prev_status in {"suspended", "rejected", "pending"} and new_status == "approved":
            action_name = (
                "user_account_approved" if prev_status == "pending" else "user_account_reactivated"
            )
        elif new_status == "rejected":
            action_name = "user_account_rejected"
        elif new_status == "suspended":
            action_name = "user_account_suspended"
        else:
            action_name = "user_status_change"

        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action=action_name,
            resource_type="user",
            resource_id=str(target_user_id),
            status="success",
            details={
                "target_username": str(target["username"]),
                "previous_status": prev_status,
                "new_status": new_status,
                "reason": note_text,
            },
        )
        row = conn.execute(
            """
            SELECT id, username, email, full_name, role, is_active,
                   approval_status, approval_note, approved_at, created_at, last_login_at
            FROM users WHERE id = ?;
            """,
            (int(target_user_id),),
        ).fetchone()
        assert row is not None
        return dict(row)


def list_user_approval_history(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return audit-backed approval/rejection/suspension history rows."""
    require_admin(actor, db_path=db_path, resource="admin_approval_history")
    params: list[Any] = []
    where = ""
    if target_user_id is not None:
        where = "WHERE h.target_user_id = ?"
        params.append(int(target_user_id))
    params.append(max(1, min(int(limit), 500)))
    conn = get_connection(db_path, read_only=True, context=_admin_ctx(actor))
    try:
        rows = conn.execute(
            f"""
            SELECT h.id, h.target_user_id, u.username AS target_username,
                   h.actor_username, h.previous_status, h.new_status,
                   h.reason, h.created_at
            FROM user_approval_history h
            INNER JOIN users u ON u.id = h.target_user_id
            {where}
            ORDER BY h.id DESC
            LIMIT ?;
            """,  # noqa: S608 - static conditional clause
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def admin_delete_user_account(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    uploads_dir: Path | None = None,
) -> bool:
    """Safely delete a non-last-admin user account (never allows self-deletion)."""
    require_admin(actor, db_path=db_path, resource=f"admin_delete_user:{target_user_id}")
    if actor.id == int(target_user_id):
        raise ValueError("Administrators cannot delete their own active account here.")

    conn = get_connection(db_path, read_only=True, context=_admin_ctx(actor))
    try:
        row = conn.execute(
            "SELECT role, is_active, approval_status FROM users WHERE id = ?;",
            (int(target_user_id),),
        ).fetchone()
        if row is None:
            return False
        if str(row["role"]) == "admin" and str(row["approval_status"]) == "approved":
            admin_cnt = conn.execute(
                """
                SELECT COUNT(*) FROM users
                WHERE role = 'admin' AND approval_status = 'approved' AND is_active = TRUE;
                """
            ).fetchone()[0]
            if int(admin_cnt) <= 1:
                raise ValueError("Cannot delete the last active administrator.")
    finally:
        conn.close()

    from careerlens.db.repositories import delete_user_account

    return delete_user_account(
        db_path,
        actor=actor,
        target_user_id=int(target_user_id),
        uploads_dir=uploads_dir,
    )


# ---------------------------------------------------------------------------
# Career & Skill Reference Data Management (Module 7)
# ---------------------------------------------------------------------------


def _get_active_dataset_id(conn: Any) -> int:
    row = conn.execute(
        "SELECT id FROM dataset_versions WHERE validation_status = 'active' "
        "ORDER BY id DESC LIMIT 1;"
    ).fetchone()
    if row is None:
        raise ValueError("No active taxonomy dataset version is loaded.")
    return int(row["id"])


def add_reference_occupation(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    title: str,
    category_name: str,
    isco_group: str,
    description: str,
    nco_2015_code: str = "",
    alt_labels: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Add a validated new India IT reference role to the active taxonomy dataset."""
    require_admin(actor, db_path=db_path, resource="dataset_role_add")
    clean_title = " ".join(title.strip().split())
    if len(clean_title) < 3:
        raise ValueError("Occupation title must be at least 3 characters.")
    if category_name not in IT_CATEGORY_BY_NAME:
        raise ValueError("Category must belong to the 18 strict India IT domains.")

    clean_isco = isco_group.strip()
    if not (
        any(clean_isco.startswith(p) for p in ALLOWED_ISCO_PREFIXES)
        or clean_isco in ALLOWED_SPECIAL_ISCO_CODES
    ):
        raise ValueError("ISCO group must belong to permitted ICT codes (133x, 25xx, 35xx, 2166).")

    clean_desc = " ".join(description.strip().split())
    if len(clean_desc) < 12:
        raise ValueError("Role description must be at least 12 characters.")

    slug_part = _SLUG_RE.sub("-", clean_title.lower()).strip("-")[:40] or "role"
    alt_clean = [a.strip() for a in alt_labels if str(a).strip()]

    with transaction(db_path, context=_admin_ctx(actor)) as conn:
        ds_id = _get_active_dataset_id(conn)
        dup = conn.execute(
            """
            SELECT id FROM occupations
            WHERE dataset_version_id = ? AND LOWER(title) = LOWER(?);
            """,
            (ds_id, clean_title),
        ).fetchone()
        if dup is not None:
            raise ValueError(f"An active occupation named '{clean_title}' already exists.")

        cat_row = conn.execute(
            "SELECT id FROM it_categories WHERE name = ?;", (category_name,)
        ).fetchone()
        assert cat_row is not None
        cat_id = int(cat_row["id"])

        occ_code = f"custom-{slug_part}"
        row_id = conn.execute(
            """
            INSERT INTO occupations (
                dataset_version_id, occupation_code, isco_group, nco_2015_code,
                title, alt_labels_json, description, category_id, source_attribution, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, TRUE)
            RETURNING id;
            """,
            (
                ds_id,
                occ_code,
                clean_isco,
                nco_2015_code.strip() or None,
                clean_title,
                json.dumps(alt_clean, ensure_ascii=False),
                clean_desc,
                cat_id,
                f"Admin-curated ({actor.username})",
            ),
        ).fetchone()
        assert row_id is not None
        new_id = int(row_id["id"])
        conn.execute(
            """
            UPDATE dataset_versions
            SET record_count = (
                SELECT COUNT(*) FROM occupations WHERE dataset_version_id = ? AND is_active = TRUE
            )
            WHERE id = ?;
            """,
            (ds_id, ds_id),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="dataset_role_add",
            resource_type="occupation",
            resource_id=str(new_id),
            status="success",
            details={"title": clean_title, "category": category_name, "isco_group": clean_isco},
        )
        created = conn.execute("SELECT * FROM occupations WHERE id = ?;", (new_id,)).fetchone()
        assert created is not None
        return dict(created)


def update_reference_occupation(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    occupation_id: int,
    title: str,
    category_name: str,
    description: str,
    isco_group: str | None = None,
    nco_2015_code: str | None = None,
    is_active: bool = True,
) -> dict[str, Any]:
    """Update description, domain, code, or active status on a reference IT occupation."""
    require_admin(actor, db_path=db_path, resource=f"dataset_role_edit:{occupation_id}")
    if category_name not in IT_CATEGORY_BY_NAME:
        raise ValueError("Category must belong to the 18 strict India IT domains.")
    clean_title = " ".join(title.strip().split())
    clean_desc = " ".join(description.strip().split())
    if len(clean_title) < 3 or len(clean_desc) < 10:
        raise ValueError("Title and description must not be empty.")

    with transaction(db_path, context=_admin_ctx(actor)) as conn:
        existing = conn.execute(
            "SELECT * FROM occupations WHERE id = ?;", (int(occupation_id),)
        ).fetchone()
        if existing is None:
            raise KeyError(f"Occupation {occupation_id} not found.")
        cat_row = conn.execute(
            "SELECT id FROM it_categories WHERE name = ?;", (category_name,)
        ).fetchone()
        assert cat_row is not None
        cat_id = int(cat_row["id"])
        final_isco = (isco_group or str(existing["isco_group"])).strip()
        final_nco = (
            nco_2015_code.strip() if nco_2015_code is not None else existing["nco_2015_code"]
        )
        conn.execute(
            """
            UPDATE occupations
            SET title = ?, description = ?, category_id = ?, isco_group = ?,
                nco_2015_code = ?, is_active = ?
            WHERE id = ?;
            """,
            (
                clean_title,
                clean_desc,
                cat_id,
                final_isco,
                final_nco or None,
                bool(is_active),
                int(occupation_id),
            ),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="dataset_role_edit",
            resource_type="occupation",
            resource_id=str(occupation_id),
            status="success",
            details={"title": clean_title, "category": category_name, "is_active": is_active},
        )
        updated = conn.execute(
            "SELECT * FROM occupations WHERE id = ?;", (int(occupation_id),)
        ).fetchone()
        assert updated is not None
        return dict(updated)


def add_or_update_reference_skill(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    preferred_label: str,
    skill_type: Literal["knowledge", "skill/competence", "tool_tech"] = "tool_tech",
    description: str = "",
    reuse_level: str = "sector-specific",
) -> dict[str, Any]:
    """Add a standardized IT skill to active taxonomy or update its metadata."""
    require_admin(actor, db_path=db_path, resource="dataset_skill_upsert")
    clean_label = " ".join(preferred_label.strip().split())
    if len(clean_label) < 2:
        raise ValueError("Skill label must be at least 2 characters.")
    if skill_type not in {"knowledge", "skill/competence", "tool_tech"}:
        raise ValueError("Invalid skill_type.")

    with transaction(db_path, context=_admin_ctx(actor)) as conn:
        ds_id = _get_active_dataset_id(conn)
        existing = conn.execute(
            "SELECT id FROM skills WHERE dataset_version_id = ? "
            "AND LOWER(preferred_label) = LOWER(?);",
            (ds_id, clean_label),
        ).fetchone()
        if existing is not None:
            sid = int(existing["id"])
            conn.execute(
                "UPDATE skills SET skill_type = ?, description = ?, reuse_level = ? WHERE id = ?;",
                (skill_type, description.strip() or None, reuse_level.strip() or None, sid),
            )
            action = "dataset_skill_edit"
        else:
            slug_part = _SLUG_RE.sub("-", clean_label.lower()).strip("-")[:36] or "skill"
            sk_row = conn.execute(
                """
                INSERT INTO skills (
                    dataset_version_id, skill_code, preferred_label, alt_labels_json,
                    skill_type, reuse_level, description, source_attribution
                ) VALUES (?, ?, ?, '[]', ?, ?, ?, ?)
                RETURNING id;
                """,
                (
                    ds_id,
                    f"custom-sk-{slug_part}",
                    clean_label,
                    skill_type,
                    reuse_level.strip() or "sector-specific",
                    description.strip() or None,
                    f"Admin-curated ({actor.username})",
                ),
            ).fetchone()
            assert sk_row is not None
            sid = int(sk_row["id"])
            action = "dataset_skill_add"

        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action=action,
            resource_type="skill",
            resource_id=str(sid),
            status="success",
            details={"preferred_label": clean_label, "skill_type": skill_type},
        )
        row = conn.execute("SELECT * FROM skills WHERE id = ?;", (sid,)).fetchone()
        assert row is not None
        return dict(row)


def upsert_occupation_skill_link(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    occupation_id: int,
    skill_id: int,
    relation_type: Literal["essential", "optional"] = "essential",
) -> None:
    """Link or update an essential/optional skill mapping on an occupation."""
    require_admin(actor, db_path=db_path, resource=f"dataset_skill_link:{occupation_id}:{skill_id}")
    if relation_type not in {"essential", "optional"}:
        raise ValueError("relation_type must be 'essential' or 'optional'.")

    with transaction(db_path, context=_admin_ctx(actor)) as conn:
        occ = conn.execute(
            "SELECT dataset_version_id FROM occupations WHERE id = ?;", (int(occupation_id),)
        ).fetchone()
        if occ is None:
            raise KeyError(f"Occupation {occupation_id} not found.")
        ds_id = int(occ["dataset_version_id"])
        conn.execute(
            """
            INSERT INTO occupation_skill_map (
                dataset_version_id, occupation_id, skill_id, relation_type, weight
            ) VALUES (?, ?, ?, ?, 1.0)
            ON CONFLICT(occupation_id, skill_id) DO UPDATE SET
                relation_type = excluded.relation_type;
            """,
            (ds_id, int(occupation_id), int(skill_id), relation_type),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="dataset_skill_link",
            resource_type="occupation_skill_map",
            resource_id=f"{occupation_id}:{skill_id}",
            status="success",
            details={"relation_type": relation_type},
        )


def remove_occupation_skill_link(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    occupation_id: int,
    skill_id: int,
) -> bool:
    """Unlink a skill from a reference occupation."""
    require_admin(
        actor, db_path=db_path, resource=f"dataset_skill_unlink:{occupation_id}:{skill_id}"
    )
    with transaction(db_path, context=_admin_ctx(actor)) as conn:
        cur = conn.execute(
            "DELETE FROM occupation_skill_map WHERE occupation_id = ? AND skill_id = ?;",
            (int(occupation_id), int(skill_id)),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="dataset_skill_unlink",
            resource_type="occupation_skill_map",
            resource_id=f"{occupation_id}:{skill_id}",
            status="success",
        )
        return int(cur.rowcount) > 0


def list_learning_resources_admin(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
) -> list[dict[str, Any]]:
    """List verified official learning resource mappings."""
    require_admin(actor, db_path=db_path, resource="dataset_learning_resources")
    conn = get_connection(db_path, read_only=True, context=_admin_ctx(actor))
    try:
        rows = conn.execute(
            """
            SELECT id, skill_keyword, resource_label, resource_url, resource_type, updated_at
            FROM learning_resources
            ORDER BY skill_keyword ASC;
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def upsert_learning_resource_admin(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    skill_keyword: str,
    resource_label: str,
    resource_url: str,
    resource_type: str = "official_docs",
) -> None:
    """Create or update a verified learning resource URL mapping."""
    require_admin(actor, db_path=db_path, resource="dataset_learning_resource_upsert")
    kw = " ".join(skill_keyword.strip().lower().split())
    lbl = " ".join(resource_label.strip().split())
    url = resource_url.strip()
    if not kw or not lbl or not url.startswith("https://"):
        raise ValueError("Keyword, label, and HTTPS URL are required.")
    now_iso = utc_now_iso()
    with transaction(db_path, context=DbContext(user_id=actor.id, role=actor.role)) as conn:
        conn.execute(
            """
            INSERT INTO learning_resources (
                skill_keyword, resource_label, resource_url, resource_type,
                updated_by_user_id, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(skill_keyword) DO UPDATE SET
                resource_label = excluded.resource_label,
                resource_url = excluded.resource_url,
                resource_type = excluded.resource_type,
                updated_by_user_id = excluded.updated_by_user_id,
                updated_at = excluded.updated_at;
            """,
            (kw, lbl, url, resource_type.strip() or "official_docs", actor.id, now_iso),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="dataset_resource_update",
            resource_type="learning_resources",
            resource_id=kw,
            status="success",
            details={"resource_label": lbl},
        )


def delete_learning_resource_admin(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    resource_id: int,
) -> bool:
    """Delete a learning resource entry by ID."""
    require_admin(actor, db_path=db_path, resource=f"dataset_resource_del:{resource_id}")
    with transaction(db_path, context=_admin_ctx(actor)) as conn:
        cur = conn.execute("DELETE FROM learning_resources WHERE id = ?;", (int(resource_id),))
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="dataset_resource_delete",
            resource_type="learning_resources",
            resource_id=str(resource_id),
            status="success",
        )
        return int(cur.rowcount) > 0


def export_reference_taxonomy_csv(db_path: Path, *, actor: AuthenticatedUser) -> str:
    """Export non-sensitive active occupations taxonomy as CSV."""
    require_admin(actor, db_path=db_path, resource="dataset_export_csv")
    conn = get_connection(db_path, read_only=True, context=_admin_ctx(actor))
    try:
        rows = conn.execute(
            """
            SELECT o.id, o.occupation_code, o.title, c.name AS category_name,
                   o.isco_group, o.nco_2015_code, o.description, o.source_attribution
            FROM occupations o
            INNER JOIN it_categories c ON c.id = o.category_id
            INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
            WHERE dv.validation_status = 'active' AND o.is_active = TRUE
            ORDER BY c.display_order ASC, o.title ASC;
            """
        ).fetchall()
    finally:
        conn.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id",
            "occupation_code",
            "title",
            "category_name",
            "isco_group",
            "nco_2015_code",
            "description",
            "source_attribution",
        ]
    )
    for r in rows:
        writer.writerow(
            [
                r["id"],
                r["occupation_code"],
                r["title"],
                r["category_name"],
                r["isco_group"],
                r["nco_2015_code"] or "",
                r["description"],
                r["source_attribution"],
            ]
        )
    return buf.getvalue()


def import_reference_occupations_csv(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    csv_bytes: bytes,
) -> dict[str, Any]:
    """Validate and import IT occupations from an uploaded CSV into active dataset version."""
    require_admin(actor, db_path=db_path, resource="dataset_csv_import")
    text = csv_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    required_cols = {"title", "category_name", "isco_group", "description"}
    if not reader.fieldnames or not required_cols.issubset({f.strip() for f in reader.fieldnames}):
        raise ValueError(
            "CSV must contain header columns: title, category_name, isco_group, description"
        )

    inserted = 0
    skipped_dups = 0
    rejected_rows: list[str] = []

    with transaction(db_path, context=_admin_ctx(actor)) as conn:
        ds_id = _get_active_dataset_id(conn)
        existing_titles = {
            str(r["title"]).casefold()
            for r in conn.execute(
                "SELECT title FROM occupations WHERE dataset_version_id = ?;", (ds_id,)
            ).fetchall()
        }
        cats = {
            str(r["name"]): int(r["id"])
            for r in conn.execute("SELECT id, name FROM it_categories;").fetchall()
        }

        for idx, row in enumerate(reader, start=2):
            title = " ".join(str(row.get("title") or "").strip().split())
            cat = " ".join(str(row.get("category_name") or "").strip().split())
            isco = str(row.get("isco_group") or "").strip()
            desc = " ".join(str(row.get("description") or "").strip().split())
            nco = str(row.get("nco_2015_code") or "").strip() or None

            if not title or not desc or cat not in IT_CATEGORY_NAMES:
                rejected_rows.append(f"Row {idx}: invalid title/description or non-IT category.")
                continue
            if not (
                any(isco.startswith(p) for p in ALLOWED_ISCO_PREFIXES)
                or isco in ALLOWED_SPECIAL_ISCO_CODES
            ):
                rejected_rows.append(f"Row {idx}: non-ICT ISCO code '{isco}'.")
                continue
            if title.casefold() in existing_titles:
                skipped_dups += 1
                continue

            existing_titles.add(title.casefold())
            slug_part = _SLUG_RE.sub("-", title.lower()).strip("-")[:38] or f"role-{idx}"
            conn.execute(
                """
                INSERT INTO occupations (
                    dataset_version_id, occupation_code, isco_group, nco_2015_code,
                    title, alt_labels_json, description, category_id, source_attribution, is_active
                ) VALUES (?, ?, ?, ?, ?, '[]', ?, ?, ?, TRUE);
                """,
                (
                    ds_id,
                    f"csv-{slug_part}-{idx}",
                    isco,
                    nco,
                    title,
                    desc,
                    cats[cat],
                    f"Admin CSV Import ({actor.username})",
                ),
            )
            inserted += 1

        conn.execute(
            """
            UPDATE dataset_versions
            SET record_count = (
                SELECT COUNT(*) FROM occupations WHERE dataset_version_id = ? AND is_active = TRUE
            )
            WHERE id = ?;
            """,
            (ds_id, ds_id),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="dataset_csv_import",
            resource_type="dataset_versions",
            resource_id=str(ds_id),
            status="success",
            details={
                "inserted": inserted,
                "skipped_duplicates": skipped_dups,
                "rejected": len(rejected_rows),
            },
        )
    return {
        "inserted": inserted,
        "skipped_duplicates": skipped_dups,
        "rejected_rows": rejected_rows,
    }


def detect_taxonomy_duplicates_admin(db_path: Path, *, actor: AuthenticatedUser) -> dict[str, Any]:
    """Run active taxonomy integrity, duplicate, and coverage report."""
    require_admin(actor, db_path=db_path, resource="dataset_duplicates_audit")
    return get_taxonomy_quality_summary(db_path)


# ---------------------------------------------------------------------------
# Job Feed Admin & AI / System Monitoring (Modules 8 & 9)
# ---------------------------------------------------------------------------


def get_job_feed_admin_details(
    db_path: Path,
    settings: AppSettings,
    *,
    actor: AuthenticatedUser,
) -> dict[str, Any]:
    """Return job feed sync state, duplicates, expired counts & masked provider status."""
    require_admin(actor, db_path=db_path, resource="admin_job_feeds")
    now_iso = utc_now_iso()
    conn = get_connection(db_path, read_only=True, context=_admin_ctx(actor))
    try:
        provider_status = [
            {
                "Provider": "Official Tech Company Feeds",
                "Mode": "Direct Zero-Auth Career JSON (Amazon, AWS, Oracle, AMD, Freshworks, Adobe, Swiggy)",
                "Credentials": "Not Required (Active)",
            },
            {
                "Provider": "JobsForce India",
                "Mode": "Public Zero-Auth API (category=IT)",
                "Credentials": "Not Required (Active)",
            },
            {
                "Provider": "Greenhouse Public API",
                "Mode": "Public Zero-Auth Company Boards",
                "Credentials": "Not Required (Active)",
            },
            {
                "Provider": "Lever Public API",
                "Mode": "Public Zero-Auth Company Postings",
                "Credentials": "Not Required (Active)",
            },
            {
                "Provider": "Remotive",
                "Mode": "Public Zero-Auth API (Remote Tech)",
                "Credentials": "Not Required (Active)",
            },
            {
                "Provider": "Adzuna India",
                "Mode": "API Key Gated",
                "Credentials": (
                    "Configured (Secret Redacted)"
                    if settings.has_adzuna_credentials
                    else "Unconfigured"
                ),
            },
            {
                "Provider": "Jooble India",
                "Mode": "API Key Gated",
                "Credentials": (
                    "Configured (Secret Redacted)"
                    if settings.has_jooble_credentials
                    else "Unconfigured"
                ),
            },
        ]
        by_provider = [
            dict(r)
            for r in conn.execute(
                """
                SELECT provider_name,
                       COUNT(*) AS total_rows,
                       SUM(CASE WHEN expires_at > ? AND is_active = TRUE THEN 1 ELSE 0 END)
                           AS active_rows,
                       SUM(CASE WHEN expires_at <= ? THEN 1 ELSE 0 END) AS expired_rows,
                       MAX(fetched_at) AS last_synced_at
                FROM job_vacancies
                GROUP BY provider_name
                ORDER BY provider_name ASC;
                """,
                (now_iso, now_iso),
            ).fetchall()
        ]
        dup_clusters = conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT dedup_hash FROM job_vacancies
                WHERE is_active = TRUE
                GROUP BY dedup_hash
                HAVING COUNT(*) > 1
            ) AS dup_hash_sub;
            """
        ).fetchone()[0]
        failed_requests = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, provider_name, endpoint, http_status, latency_ms, error_code,
                       requested_at
                FROM api_usage_log
                WHERE success = FALSE
                ORDER BY id DESC
                LIMIT 25;
                """
            ).fetchall()
        ]
        return {
            "provider_status": provider_status,
            "by_provider": by_provider,
            "duplicate_hash_clusters": int(dup_clusters),
            "failed_requests": failed_requests,
        }
    finally:
        conn.close()


def get_ai_and_system_monitoring(
    db_path: Path,
    settings: AppSettings,
    *,
    actor: AuthenticatedUser,
) -> dict[str, Any]:
    """Return privacy-safe AI status, latency, SQLite integrity, storage & sanitized errors."""
    require_admin(actor, db_path=db_path, resource="admin_system_monitoring")
    from careerlens.nlp.ai_coach import get_cached_gemini_status

    gemini_state = get_cached_gemini_status(db_path, settings)
    conn = get_connection(db_path, read_only=True, context=_admin_ctx(actor))
    try:
        coach_total = conn.execute("SELECT COUNT(*) FROM ai_coach_messages;").fetchone()[0]
        coach_assistant = conn.execute(
            "SELECT COUNT(*) FROM ai_coach_messages WHERE role = 'assistant';"
        ).fetchone()[0]
        coach_gemini = conn.execute(
            "SELECT COUNT(*) FROM ai_coach_messages "
            "WHERE role = 'assistant' AND provider_name LIKE '%Gemini%' "
            "AND provider_name NOT LIKE '%Fallback%' AND provider_name NOT LIKE '%Summary%';"
        ).fetchone()[0]
        api_stats = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN success = FALSE THEN 1 ELSE 0 END) AS errors,
                   ROUND(AVG(latency_ms), 1) AS avg_latency_ms
            FROM api_usage_log;
            """
        ).fetchone()
        gemini_stats = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN success = FALSE THEN 1 ELSE 0 END) AS errors,
                   SUM(CASE WHEN error_code IN ('rate_limited', 'quota_exhausted')
                            THEN 1 ELSE 0 END) AS quota_errors,
                   ROUND(AVG(latency_ms), 1) AS avg_latency_ms,
                   MAX(CASE WHEN success = TRUE THEN requested_at ELSE NULL END) AS last_success_at
            FROM api_usage_log
            WHERE provider_name = 'gemini';
            """
        ).fetchone()
        gemini_errors = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, endpoint, http_status, latency_ms, error_code, requested_at
                FROM api_usage_log
                WHERE provider_name = 'gemini' AND success = FALSE
                ORDER BY id DESC
                LIMIT 15;
                """
            ).fetchall()
        ]
        if is_postgres_connection(conn):
            integrity = "PostgreSQL (managed)"
            fk_violations = 0
        else:
            integrity = str(conn.execute("PRAGMA integrity_check;").fetchone()[0])
            fk_violations = len(conn.execute("PRAGMA foreign_key_check;").fetchall())
        error_events = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, actor_username, action, resource_type, status, details_json, created_at
                FROM audit_logs
                WHERE status IN ('failure', 'denied')
                ORDER BY id DESC
                LIMIT 25;
                """
            ).fetchall()
        ]
    finally:
        conn.close()

    return {
        "ai_provider": "Google Gemini API (google-genai)",
        "ai_configured": settings.has_gemini_credentials,
        "ai_connected": bool(gemini_state["connected"]),
        "ai_status": str(gemini_state["last_status"]),
        "ai_model": settings.gemini_model,
        "ai_last_verified_at": gemini_stats["last_success_at"]
        or gemini_state.get("last_verified_at"),
        "ai_last_checked_at": gemini_state.get("last_checked_at"),
        "ai_last_latency_ms": gemini_state.get("last_latency_ms"),
        "ai_avg_latency_ms": float(gemini_stats["avg_latency_ms"] or 0.0),
        "ai_total_requests": int(gemini_stats["total"] or 0),
        "ai_failed_requests": int(gemini_stats["errors"] or 0),
        "ai_quota_errors": int(gemini_stats["quota_errors"] or 0),
        "ai_last_error": gemini_state.get("last_error"),
        "gemini_error_logs": gemini_errors,
        "coach_messages_total": int(coach_total),
        "coach_replies_total": int(coach_assistant),
        "coach_gemini_replies": int(coach_gemini),
        "api_total_requests": int(api_stats["total"] or 0),
        "api_failed_requests": int(api_stats["errors"] or 0),
        "api_avg_latency_ms": float(api_stats["avg_latency_ms"] or 0.0),
        "sqlite_integrity": integrity,
        "fk_violations": int(fk_violations),
        "db_size_bytes": 0 if is_postgres_target(db_path) else _dir_size_bytes(settings.db_path),
        "uploads_size_bytes": _dir_size_bytes(settings.uploads_dir),
        "backups_size_bytes": _dir_size_bytes(settings.backups_dir),
        "logs_size_bytes": _dir_size_bytes(settings.logs_dir),
        "sanitized_error_events": error_events,
    }


# ---------------------------------------------------------------------------
# Admin Analytics & Authentication Event Viewer (Modules 10 & 11)
# ---------------------------------------------------------------------------


def get_admin_analytics_payload(db_path: Path, *, actor: AuthenticatedUser) -> dict[str, Any]:
    """Compute aggregate non-sensitive analytics directly from SQLite tables."""
    require_admin(actor, db_path=db_path, resource="admin_analytics")
    conn = get_connection(db_path, read_only=True, context=_admin_ctx(actor))
    try:
        day_expr = sql_iso_date_expr(conn, "created_at")
        reg_trends = [
            {"date": str(r["day"]), "count": int(r["cnt"])}
            for r in conn.execute(
                f"""
                SELECT {day_expr} AS day, COUNT(*) AS cnt
                FROM users
                GROUP BY {day_expr}
                ORDER BY day ASC;
                """  # noqa: S608 - static dialect expression
            ).fetchall()
        ]
        approval_dist = [
            {"status": str(r["approval_status"]).title(), "count": int(r["cnt"])}
            for r in conn.execute(
                """
                SELECT approval_status, COUNT(*) AS cnt
                FROM users
                GROUP BY approval_status
                ORDER BY cnt DESC;
                """
            ).fetchall()
        ]
        domain_prefs = [
            {"domain": str(r["target_category_name"]), "count": int(r["cnt"])}
            for r in conn.execute(
                """
                SELECT target_category_name, COUNT(*) AS cnt
                FROM user_career_profiles
                GROUP BY target_category_name
                ORDER BY cnt DESC
                LIMIT 12;
                """
            ).fetchall()
        ]
        resume_usage = [
            {"status": str(r["extraction_status"]), "count": int(r["cnt"])}
            for r in conn.execute(
                """
                SELECT extraction_status, COUNT(*) AS cnt
                FROM resumes
                GROUP BY extraction_status
                ORDER BY cnt DESC;
                """
            ).fetchall()
        ]
        roadmap_adoption = [
            {"status": str(r["status"]), "count": int(r["cnt"])}
            for r in conn.execute(
                """
                SELECT status, COUNT(*) AS cnt
                FROM learning_roadmap_items
                GROUP BY status
                ORDER BY cnt DESC;
                """
            ).fetchall()
        ]
        job_usage = [
            {"provider": str(r["provider_name"]), "count": int(r["cnt"])}
            for r in conn.execute(
                """
                SELECT provider_name, COUNT(*) AS cnt
                FROM api_usage_log
                GROUP BY provider_name
                ORDER BY cnt DESC;
                """
            ).fetchall()
        ]
        gap_counts: dict[str, int] = {}
        rec_rows = conn.execute(
            "SELECT missing_essential_skills_json FROM career_recommendations LIMIT 300;"
        ).fetchall()
        for r in rec_rows:
            try:
                skills = json.loads(str(r["missing_essential_skills_json"] or "[]"))
                if isinstance(skills, list):
                    for sk in skills:
                        name = str(sk).strip()
                        if name:
                            gap_counts[name] = gap_counts.get(name, 0) + 1
            except json.JSONDecodeError:
                continue
        top_missing_skills = [
            {"skill": k, "count": v}
            for k, v in sorted(gap_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:12]
        ]

        return {
            "registrations_by_date": reg_trends,
            "approval_status_counts": approval_dist,
            "domain_preferences": domain_prefs,
            "top_missing_skills": top_missing_skills,
            "resume_usage": resume_usage,
            "roadmap_adoption": roadmap_adoption,
            "job_search_usage": job_usage,
        }
    finally:
        conn.close()


def list_auth_events_admin(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    status_filter: str | None = None,
    portal_filter: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """List redacted authentication telemetry events for Module 11 Security Monitoring."""
    require_admin(actor, db_path=db_path, resource="admin_auth_events")
    clauses: list[str] = []
    params: list[Any] = []
    if status_filter and status_filter != "All":
        clauses.append("status = ?")
        params.append(status_filter)
    if portal_filter and portal_filter != "All":
        clauses.append("portal = ?")
        params.append(portal_filter)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(int(limit), 500)))

    conn = get_connection(db_path, read_only=True, context=_admin_ctx(actor))
    try:
        rows = conn.execute(
            f"""
            SELECT id, user_id, identifier_masked, portal, event_type, status, reason, created_at
            FROM auth_events
            {where_sql}
            ORDER BY id DESC
            LIMIT ?;
            """,  # noqa: S608 - static parameterized clauses
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
