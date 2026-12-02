"""Integration tests for SQLite connection, WAL mode, 15-table schema, and constraints."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from careerlens.constants import IT_CATEGORY_NAMES
from careerlens.db.connection import get_connection, transaction
from careerlens.db.schema import EXPECTED_TABLES, get_table_names, init_database


def test_init_database_creates_all_fifteen_tables_and_wal_mode(tmp_path: Path) -> None:
    """Schema initialization creates expected tables, WAL mode, FK ON, and 18 categories."""
    db_path = tmp_path / "nested" / "careerlens.db"
    init_database(db_path)
    init_database(db_path)  # Verify idempotency on repeat execution

    conn = get_connection(db_path)
    try:
        tables = get_table_names(conn)
        assert len(EXPECTED_TABLES) == 30
        assert set(tables) == set(EXPECTED_TABLES)

        fk_enabled = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert fk_enabled == 1
        assert str(journal_mode).lower() == "wal"

        cat_rows = conn.execute(
            "SELECT name FROM it_categories ORDER BY display_order;"
        ).fetchall()
        assert [row["name"] for row in cat_rows] == list(IT_CATEGORY_NAMES)
    finally:
        conn.close()


def test_foreign_keys_and_check_constraints_reject_invalid_data(tmp_path: Path) -> None:
    """Engine enforces FK integrity, CHECK constraints, and UNIQUE rules."""
    db_path = tmp_path / "constraints.db"
    init_database(db_path)

    conn = get_connection(db_path)
    try:
        # FK violation: non-existent user_id
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO resumes (
                    user_id, original_filename, stored_filename, file_ext,
                    mime_type, file_size_bytes, sha256_hash, extraction_status, uploaded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    9999,
                    "cv.pdf",
                    "uuid.pdf",
                    ".pdf",
                    "application/pdf",
                    100,
                    "abc",
                    "success",
                    "now",
                ),
            )

        # Invalid user role CHECK
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO users (
                    username, email, full_name, password_hash, role, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                ("u1", "u1@example.com", "User One", "hash", "superadmin", "now", "now"),
            )

        # UNIQUE violation on duplicate username
        conn.execute(
            """
            INSERT INTO users (
                username, email, full_name, password_hash, role, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            ("uniq_user", "uniq1@example.com", "User One", "hash", "user", "now", "now"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO users (
                    username, email, full_name, password_hash, role, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                ("uniq_user", "uniq2@example.com", "User Two", "hash", "user", "now", "now"),
            )

        # Invalid job provider CHECK
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO job_vacancies (
                    provider_name, external_job_id, dedup_hash, title, company_name,
                    location_raw, description_snippet, redirect_url, raw_payload_hash,
                    fetched_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "fake_board",
                    "1",
                    "d1",
                    "Dev",
                    "Corp",
                    "Bengaluru",
                    "Snippet",
                    "https://example.com",
                    "h1",
                    "now",
                    "later",
                ),
            )

        # Invalid audit_logs status CHECK
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO audit_logs (actor_username, action, resource_type, status, created_at)
                VALUES (?, ?, ?, ?, ?);
                """,
                ("anon", "login", "auth", "unknown", "now"),
            )
    finally:
        conn.close()


def test_user_cascade_delete_preserves_audit_trail(tmp_path: Path) -> None:
    """Deleting a user cascades to personal resumes/prefs while keeping audit_logs."""
    db_path = tmp_path / "cascade.db"
    init_database(db_path)

    with transaction(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO users (
                username, email, full_name, password_hash, role, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            ("devuser", "dev@example.com", "Dev User", "argon2hash", "user", "t1", "t1"),
        )
        user_id = cur.lastrowid

        conn.execute(
            "INSERT INTO user_privacy_preferences (user_id, updated_at) VALUES (?, ?);",
            (user_id, "t1"),
        )
        r_cur = conn.execute(
            """
            INSERT INTO resumes (
                user_id, original_filename, stored_filename, file_ext,
                mime_type, file_size_bytes, sha256_hash, extraction_status, uploaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (user_id, "r.txt", "uuid1.txt", ".txt", "text/plain", 50, "h", "success", "t1"),
        )
        resume_id = r_cur.lastrowid
        conn.execute(
            """
            INSERT INTO resume_extractions (
                resume_id, user_id, extracted_skills_json, overall_confidence,
                extractor_version, created_at
            ) VALUES (?, ?, ?, ?, ?, ?);
            """,
            (resume_id, user_id, '["Python"]', "high", "v1", "t1"),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (
                user_id, actor_username, action, resource_type, resource_id, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (user_id, "devuser", "resume_upload", "resume", str(resume_id), "success", "t1"),
        )

    with transaction(db_path) as conn:
        conn.execute("DELETE FROM users WHERE id = ?;", (user_id,))

    conn = get_connection(db_path, read_only=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM user_privacy_preferences;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM resumes;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM resume_extractions;").fetchone()[0] == 0
        audit_row = conn.execute("SELECT user_id, action FROM audit_logs;").fetchone()
        assert audit_row is not None
        assert audit_row["user_id"] is None
        assert audit_row["action"] == "resume_upload"
    finally:
        conn.close()


def test_transaction_rolls_back_on_error_and_readonly_blocks_writes(tmp_path: Path) -> None:
    """Failed transaction rolls back cleanly; read-only mode rejects missing DB and writes."""
    missing_db = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        get_connection(missing_db, read_only=True)

    db_path = tmp_path / "tx.db"
    init_database(db_path)

    with pytest.raises(RuntimeError), transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO users (
                username, email, full_name, password_hash, role, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            ("rollback_u", "rb@example.com", "RB", "hash", "user", "t1", "t1"),
        )
        raise RuntimeError("Simulated mid-transaction failure")

    ro_conn = get_connection(db_path, read_only=True)
    try:
        count = ro_conn.execute("SELECT COUNT(*) FROM users;").fetchone()[0]
        assert count == 0
        with pytest.raises(sqlite3.OperationalError):
            ro_conn.execute("DELETE FROM it_categories;")
    finally:
        ro_conn.close()
