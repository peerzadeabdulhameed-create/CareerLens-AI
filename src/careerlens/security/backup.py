"""Atomic SQLite backup creation, SHA-256 verification, and tested restoration."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from careerlens.db.connection import (
    DbContext,
    DbTarget,
    get_connection,
    is_postgres_target,
    transaction,
)
from careerlens.db.schema import EXPECTED_TABLES, get_table_names
from careerlens.security.audit import record_audit_event, utc_now_iso


class BackupVerificationError(Exception):
    """Raised when a backup fails integrity, checksum, or schema validation."""


class BackupVerificationReport(BaseModel):
    """Result of verifying a SQLite backup archive."""

    model_config = ConfigDict(frozen=True)

    backup_path: Path
    sha256_hash: str
    size_bytes: int
    integrity_check: str
    foreign_key_violations: int
    missing_tables: tuple[str, ...]
    is_valid: bool


class BackupResult(BaseModel):
    """Metadata returned after creating and verifying a database backup."""

    model_config = ConfigDict(frozen=True)

    backup_filename: str
    backup_path: Path
    sha256_hash: str
    size_bytes: int
    verified_restore: bool
    created_at: str


def compute_file_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a file in streaming chunks."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_backup_file(
    backup_path: Path,
    *,
    expected_sha256: str | None = None,
) -> BackupVerificationReport:
    """Verify checksum, integrity_check, FK check, and schema completeness on a temp copy."""
    resolved = backup_path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Backup file not found: {resolved}")

    actual_sha = compute_file_sha256(resolved)
    if expected_sha256 and actual_sha.lower() != expected_sha256.strip().lower():
        raise BackupVerificationError("Backup SHA-256 checksum mismatch.")

    size_bytes = resolved.stat().st_size
    if size_bytes == 0:
        raise BackupVerificationError("Backup file is empty (0 bytes).")

    with tempfile.TemporaryDirectory() as tmp_dir:
        temp_copy = Path(tmp_dir) / "restore_verify.db"
        shutil.copy2(resolved, temp_copy)
        conn = sqlite3.connect(temp_copy, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            integrity_row = conn.execute("PRAGMA integrity_check;").fetchone()
            integrity_msg = str(integrity_row[0]) if integrity_row else "unknown"
            fk_violations = len(conn.execute("PRAGMA foreign_key_check;").fetchall())
            present_tables = set(get_table_names(conn))
            missing = tuple(sorted(set(EXPECTED_TABLES) - present_tables))
        except sqlite3.DatabaseError as exc:
            raise BackupVerificationError(
                f"Backup file is corrupted or not a valid SQLite database: {exc}"
            ) from exc
        finally:
            conn.close()

    is_valid = integrity_msg.lower() == "ok" and fk_violations == 0 and len(missing) == 0
    report = BackupVerificationReport(
        backup_path=resolved,
        sha256_hash=actual_sha,
        size_bytes=size_bytes,
        integrity_check=integrity_msg,
        foreign_key_violations=fk_violations,
        missing_tables=missing,
        is_valid=is_valid,
    )
    if not is_valid:
        raise BackupVerificationError(
            f"Backup verification failed: integrity={integrity_msg}, "
            f"fk_violations={fk_violations}, missing_tables={missing}"
        )
    return report


def create_verified_backup(
    db_path: DbTarget,
    backups_dir: Path,
    *,
    created_by_user_id: int | None = None,
    actor_username: str = "system",
) -> BackupResult:
    """Create an online SQLite snapshot via Connection.backup() and verify it immediately."""
    if is_postgres_target(db_path):
        raise BackupVerificationError(
            "Local SQLite backup snapshots are not applicable when PostgreSQL/Supabase is active; "
            "use managed Supabase backups or pg_dump."
        )
    source_path = (db_path if isinstance(db_path, Path) else db_path.db_path).resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"Source database not found: {source_path}")

    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    short_id = uuid.uuid4().hex[:8]
    filename = f"careerlens_backup_{stamp}_{short_id}.db"
    backup_path = (backups_dir / filename).resolve()

    src_conn = get_connection(source_path, read_only=True)
    dst_conn = sqlite3.connect(backup_path, timeout=10.0)
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
    finally:
        dst_conn.close()
        src_conn.close()

    report = verify_backup_file(backup_path)
    created_at = utc_now_iso()

    with transaction(source_path) as conn:
        conn.execute(
            """
            INSERT INTO backup_history (
                backup_filename, backup_path, sha256_hash, size_bytes,
                verified_restore, created_by_user_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (
                filename,
                str(backup_path),
                report.sha256_hash,
                report.size_bytes,
                1 if report.is_valid else 0,
                created_by_user_id,
                created_at,
            ),
        )
        record_audit_event(
            conn,
            user_id=created_by_user_id,
            actor_username=actor_username,
            action="backup_create",
            resource_type="database",
            resource_id=filename,
            status="success",
            details={"sha256": report.sha256_hash, "size_bytes": report.size_bytes},
        )

    return BackupResult(
        backup_filename=filename,
        backup_path=backup_path,
        sha256_hash=report.sha256_hash,
        size_bytes=report.size_bytes,
        verified_restore=report.is_valid,
        created_at=created_at,
    )


def restore_database_from_backup(
    backup_path: Path,
    target_db_path: DbTarget,
    *,
    expected_sha256: str | None = None,
    actor_user_id: int | None = None,
    actor_username: str = "admin",
) -> BackupVerificationReport:
    """Validate a backup archive and atomically restore it to target_db_path."""
    if is_postgres_target(target_db_path):
        raise BackupVerificationError(
            "SQLite backup restore is not applicable when PostgreSQL/Supabase is active."
        )
    report = verify_backup_file(backup_path, expected_sha256=expected_sha256)

    target_resolved = (
        target_db_path if isinstance(target_db_path, Path) else target_db_path.db_path
    ).resolve()
    target_resolved.parent.mkdir(parents=True, exist_ok=True)

    src_conn = sqlite3.connect(f"{report.backup_path.as_uri()}?mode=ro", uri=True, timeout=10.0)
    dst_conn = sqlite3.connect(target_resolved, timeout=10.0)
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
    finally:
        dst_conn.close()
        src_conn.close()

    with transaction(target_resolved) as conn:
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
        if str(integrity).lower() != "ok":
            raise BackupVerificationError(f"Post-restore integrity check failed: {integrity}")
        record_audit_event(
            conn,
            user_id=actor_user_id,
            actor_username=actor_username,
            action="backup_restore",
            resource_type="database",
            resource_id=report.backup_path.name,
            status="success",
            details={"sha256": report.sha256_hash},
        )

    return report


def list_backup_history(db_path: DbTarget, *, limit: int = 50) -> list[dict[str, Any]]:
    """Return recorded backup history rows newest-first."""
    safe_limit = max(1, min(int(limit), 500))
    with transaction(db_path, read_only=True, context=DbContext(role="admin")) as conn:
        rows = conn.execute(
            """
            SELECT id, backup_filename, backup_path, sha256_hash, size_bytes,
                   verified_restore, created_by_user_id, created_at
            FROM backup_history
            ORDER BY id DESC
            LIMIT ?;
            """,
            (safe_limit,),
        ).fetchall()
        return [dict(row) for row in rows]
