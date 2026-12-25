"""Stage 5 P8-A tests: single-transaction resume bundle batching, IDOR, and cleanup."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db import repositories as repo_mod
from careerlens.db.connection import transaction
from careerlens.db.repositories import (
    get_resume_extraction,
    get_resume_text,
    list_user_recommendations,
    load_resume_bundle,
)
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.security.auth import AuthorizationError, get_user_by_id, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_user_with_resume(tmp_path: Path) -> tuple[Path, Any, Any, Any, int]:
    db_path = tmp_path / "p8a.db"
    uploads = tmp_path / "uploads"
    init_database(db_path)
    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={
            "CAREERLENS_DB_PATH": str(db_path),
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_UPLOADS_DIR": str(uploads),
        },
    )
    ensure_active_dataset_loaded(db_path, processed_dir=settings.processed_data_dir)
    user_a = register_user(
        db_path,
        username="p8_user_a",
        full_name="User A",
        email="p8a@example.in",
        password="StrongPassword!123",
        role="user",
    )
    user_b = register_user(
        db_path,
        username="p8_user_b",
        full_name="User B",
        email="p8b@example.in",
        password="StrongPassword!123",
        role="user",
    )
    admin_raw = register_user(
        db_path,
        username="p8_admin",
        full_name="Admin P8",
        email="p8admin@example.in",
        password="StrongPassword!123",
        role="user",
        require_manual_approval=False,
    )
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE users SET role = 'admin', approval_status = 'approved' WHERE id = ?;",
            (admin_raw.id,),
        )
    admin = get_user_by_id(db_path, admin_raw.id)
    assert admin is not None and admin.role == "admin"

    res = process_and_store_resume(
        db_path,
        uploads,
        actor=user_a,
        filename="p8a_cv.txt",
        content=(
            b"User A\nSkills: Python, SQL, FastAPI, Docker, Git\n"
            b"Education: B.Tech CSE 2027\nExperience: 1 year backend developer.\n"
        ),
    )
    return db_path, user_a, user_b, admin, int(res.resume_id)


def test_p8a_bundle_parity_and_single_transaction_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """load_resume_bundle, get_resume_extraction, and list_user_recommendations use 1 tx each."""
    db_path, user_a, _user_b, admin, rid = _seed_user_with_resume(tmp_path)

    tx_calls: list[dict[str, Any]] = []
    orig_tx = repo_mod.transaction

    @contextmanager
    def _spy_tx(*args: Any, **kwargs: Any):
        tx_calls.append({"read_only": kwargs.get("read_only"), "context": kwargs.get("context")})
        with orig_tx(*args, **kwargs) as conn:
            yield conn

    monkeypatch.setattr(repo_mod, "transaction", _spy_tx)

    # 1. load_resume_bundle -> exactly 1 read-only transaction
    bundle = load_resume_bundle(db_path, actor=user_a, resume_id=rid)
    assert len(tx_calls) == 1
    assert tx_calls[0]["read_only"] is True
    assert bundle["exists"] is True
    assert "Python" in (bundle["resume_text"] or "")
    assert bundle["extraction"] is not None
    assert len(bundle["recommendations"]) >= 1

    # 2. get_resume_extraction -> exactly 1 read-only transaction (was 2)
    tx_calls.clear()
    ext = get_resume_extraction(db_path, actor=user_a, resume_id=rid)
    assert len(tx_calls) == 1
    assert ext == bundle["extraction"]

    # 3. list_user_recommendations -> exactly 1 read-only transaction (was 2)
    tx_calls.clear()
    recs = list_user_recommendations(db_path, actor=user_a, resume_id=rid)
    assert len(tx_calls) == 1
    assert recs == bundle["recommendations"]

    # 4. Text parity
    assert get_resume_text(db_path, actor=user_a, resume_id=rid) == bundle["resume_text"]

    # 5. Admin access parity
    tx_calls.clear()
    admin_bundle = load_resume_bundle(db_path, actor=admin, resume_id=rid)
    assert len(tx_calls) == 1
    assert admin_bundle == bundle

    # 6. Optional flags omit unneeded fields cleanly
    slim = load_resume_bundle(
        db_path,
        actor=user_a,
        resume_id=rid,
        include_text=False,
        include_extraction=False,
        include_recommendations=True,
    )
    assert slim["exists"] is True
    assert slim["resume_text"] is None
    assert slim["extraction"] is None
    assert slim["recommendations"] == bundle["recommendations"]


def test_p8a_missing_resume_and_idor_denial_with_separate_audit_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing resumes return empty in 1 tx; IDOR denies BEFORE child reads and logs separately."""
    db_path, _user_a, user_b, _admin, rid = _seed_user_with_resume(tmp_path)

    # Missing resume
    missing = load_resume_bundle(db_path, actor=user_b, resume_id=999999)
    assert missing == {
        "exists": False,
        "resume_text": None,
        "extraction": None,
        "recommendations": [],
    }
    assert get_resume_extraction(db_path, actor=user_b, resume_id=999999) is None
    assert list_user_recommendations(db_path, actor=user_b, resume_id=999999) == []

    # Verify child fetch helpers are NEVER executed on IDOR denial
    child_calls = 0

    def _fail_child(*args: Any, **kwargs: Any) -> Any:
        nonlocal child_calls
        child_calls += 1
        raise AssertionError("Must not read extraction/recommendations before ownership check")

    monkeypatch.setattr(repo_mod, "_fetch_resume_extraction_on_conn", _fail_child)
    monkeypatch.setattr(repo_mod, "_fetch_recommendations_on_conn", _fail_child)

    with pytest.raises(AuthorizationError):
        load_resume_bundle(db_path, actor=user_b, resume_id=rid)
    with pytest.raises(AuthorizationError):
        get_resume_extraction(db_path, actor=user_b, resume_id=rid)
    with pytest.raises(AuthorizationError):
        list_user_recommendations(db_path, actor=user_b, resume_id=rid)
    assert child_calls == 0

    # Separate audit writes recorded all 3 idor_denied events
    with transaction(db_path, read_only=True) as conn:
        rows = conn.execute(
            """
            SELECT resource_id FROM audit_logs
            WHERE user_id = ? AND action = 'idor_denied'
            ORDER BY id ASC;
            """,
            (user_b.id,),
        ).fetchall()
    resources = [str(r["resource_id"]) for r in rows]
    assert f"resume_bundle:{rid}" in resources
    assert f"extraction:{rid}" in resources
    assert f"recommendations:{rid}" in resources


def test_p8a_error_inside_bundle_closes_connection_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Query failure inside load_resume_bundle rolls back/closes connection and propagates error."""
    db_path, user_a, _user_b, _admin, rid = _seed_user_with_resume(tmp_path)

    closed_flags: list[bool] = []
    orig_tx = repo_mod.transaction

    @contextmanager
    def _tracking_tx(*args: Any, **kwargs: Any):
        try:
            with orig_tx(*args, **kwargs) as conn:
                yield conn
        finally:
            closed_flags.append(True)

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("simulated query failure")

    monkeypatch.setattr(repo_mod, "transaction", _tracking_tx)
    monkeypatch.setattr(repo_mod, "_fetch_resume_extraction_on_conn", _boom)

    with pytest.raises(RuntimeError, match="simulated query failure"):
        load_resume_bundle(db_path, actor=user_a, resume_id=rid)
    assert closed_flags == [True]
