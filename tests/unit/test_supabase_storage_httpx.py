"""Unit & failure-compensation tests for private Supabase Resume Storage over httpx."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from careerlens.config import load_settings
from careerlens.db.connection import transaction
from careerlens.db.repositories import (
    delete_user_account,
    delete_user_resume,
    download_user_resume,
    list_user_resumes,
    reconcile_orphaned_resume_blobs,
)
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.security.audit import list_audit_events, record_audit_event
from careerlens.security.auth import AuthorizationError, register_user
from careerlens.storage.resume_storage import (
    MAX_SIGNED_URL_SECONDS,
    LocalDiskResumeStorage,
    ResumeStorageError,
    SupabaseResumeStorage,
    build_resume_storage,
    build_resume_storage_for_bucket,
)


def test_supabase_storage_httpx_upload_read_delete_and_scrubbing() -> None:
    """SupabaseResumeStorage executes Storage REST v1 endpoints cleanly without SDK."""
    calls: list[tuple[str, str, bytes]] = []
    srv_key = "sb_secret_service_role_key_abcdef123456"

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url), request.content))
        assert request.headers.get("apikey") == srv_key
        assert request.headers.get("Authorization") == f"Bearer {srv_key}"
        if request.method == "POST":
            assert request.headers.get("x-upsert") == "false"
            return httpx.Response(200, json={"Key": "careerlens-resumes/u1_abc.txt"})
        if request.method == "GET":
            return httpx.Response(200, content=b"resume body bytes")
        if request.method == "DELETE" and request.url.path.endswith("/object/careerlens-resumes"):
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["prefixes"] == ["u1_abc.txt", "u1_def.pdf"]
            return httpx.Response(200, json=[])
        if request.method == "DELETE":
            return httpx.Response(200, json={})
        return httpx.Response(404)

    storage = SupabaseResumeStorage(
        supabase_url="https://example.supabase.co",
        service_role_key=srv_key,
        bucket="careerlens-resumes",
        transport=httpx.MockTransport(_handler),
    )
    ref = storage.store_resume_bytes("u1_abc.txt", b"hello resume", "text/plain")
    assert ref == "supabase://careerlens-resumes/u1_abc.txt"
    assert storage.read_resume_bytes("u1_abc.txt") == b"resume body bytes"
    assert storage.delete_resume_object("u1_abc.txt") is True
    assert storage.delete_resume_objects(["u1_abc.txt", "../bad.txt", "u1_def.pdf"]) == 2

    with pytest.raises(ResumeStorageError, match="escapes"):
        storage.store_resume_bytes("../evil.txt", b"bad", "text/plain")

    # HTTP errors must never leak service_role_key
    def _fail_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"Invalid key {srv_key} in Storage backend")

    failing = SupabaseResumeStorage(
        supabase_url="https://example.supabase.co",
        service_role_key=srv_key,
        transport=httpx.MockTransport(_fail_handler),
    )
    with pytest.raises(ResumeStorageError) as exc_info:
        failing.store_resume_bytes("u1_abc.txt", b"hello", "text/plain")
    assert srv_key not in str(exc_info.value)

    # Signed URLs enforce strict 60s cap and scrub secrets on error
    def _sign_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["expiresIn"] <= MAX_SIGNED_URL_SECONDS
        return httpx.Response(200, json={"signedURL": "/object/sign/careerlens-resumes/u1.pdf?t=1"})

    signer = SupabaseResumeStorage(
        supabase_url="https://example.supabase.co",
        service_role_key=srv_key,
        transport=httpx.MockTransport(_sign_handler),
    )
    signed = signer.create_signed_url("u1.pdf", expires_in=60)
    assert signed.startswith("https://example.supabase.co/storage/v1/object/sign/")
    with pytest.raises(ResumeStorageError, match="60"):
        signer.create_signed_url("u1.pdf", expires_in=61)
    with pytest.raises(ResumeStorageError, match="60"):
        signer.create_signed_url("u1.pdf", expires_in=0)

    # Partial batch failure falls back per-key and isolates only failed keys
    def _partial_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE" and request.url.path.endswith("/object/careerlens-resumes"):
            return httpx.Response(502, text="batch temporarily unavailable")
        if request.url.path.endswith("/u1_fail.txt"):
            return httpx.Response(500, text=f"storage error with {srv_key}")
        return httpx.Response(200, json={})

    partial_st = SupabaseResumeStorage(
        supabase_url="https://example.supabase.co",
        service_role_key=srv_key,
        transport=httpx.MockTransport(_partial_handler),
    )
    del_ok, del_failed = partial_st.delete_resume_objects_detailed(["u1_ok.txt", "u1_fail.txt"])
    assert del_ok == ["u1_ok.txt"]
    assert "u1_fail.txt" in del_failed
    assert srv_key not in del_failed["u1_fail.txt"]


def test_build_resume_storage_selection_and_pipeline_rollback_compensation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Selects Supabase storage when configured and cleans up blob if DB insert rolls back."""
    db_path = tmp_path / "storage_rollback.db"
    init_database(db_path)
    user = register_user(
        db_path,
        username="storageu",
        email="storageu@example.in",
        full_name="Storage Test",
        password="StrongPassword123!",
        require_manual_approval=False,
    )

    local_st = build_resume_storage(None, uploads_dir=tmp_path / "uploads")
    assert isinstance(local_st, LocalDiskResumeStorage)

    sb_settings = load_settings(
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_PATH": str(db_path),
            "CAREERLENS_STORAGE_BACKEND": "supabase",
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "sb_secret_service_role_key_abcdef123456",
            "SUPABASE_STORAGE_BUCKET": "careerlens-resumes",
        }
    )
    sb_st = build_resume_storage(sb_settings)
    assert isinstance(sb_st, SupabaseResumeStorage)

    deleted_keys: list[str] = []

    class _CompensatingStorage:
        def store_resume_bytes(self, stored_filename: str, raw_bytes: bytes, mime_type: str) -> str:
            return f"supabase://careerlens-resumes/{stored_filename}"

        def read_resume_bytes(self, stored_filename: str) -> bytes:
            return b""

        def delete_resume_object(self, stored_filename: str) -> bool:
            deleted_keys.append(stored_filename)
            return True

    monkeypatch.setattr(
        "careerlens.nlp.pipeline.build_resume_storage",
        lambda *_a, **_kw: _CompensatingStorage(),
    )

    class _StubMatcher:
        def recommend(self, **_kw):
            return ()

    # Simulate DB insertion failure after blob upload to verify compensating delete runs cleanly
    matcher = _StubMatcher()
    vocab: tuple = ()

    def _boom_transaction(*_a, **_kw):
        raise RuntimeError("Simulated DB transaction abort")

    monkeypatch.setattr("careerlens.nlp.pipeline.transaction", _boom_transaction)
    with pytest.raises(RuntimeError, match="Simulated DB transaction abort"):
        process_and_store_resume(
            db_path,
            tmp_path / "uploads",
            actor=user,
            filename="resume.txt",
            content=b"Python FastAPI SQL Docker developer with 2 years experience.",
            matcher=matcher,  # type: ignore[arg-type]
            vocabulary=vocab,
        )
    assert len(deleted_keys) == 1
    assert deleted_keys[0].endswith(".txt")

    # Deleting a resume locally removes its on-disk blob cleanly
    monkeypatch.undo()
    ok_res = process_and_store_resume(
        db_path,
        tmp_path / "uploads",
        actor=user,
        filename="real.txt",
        content=b"Python FastAPI SQL PostgreSQL Docker developer in Bengaluru India.",
        matcher=matcher,  # type: ignore[arg-type]
        vocabulary=vocab,
    )
    uploaded_files = list((tmp_path / "uploads").glob("u*"))
    assert len(uploaded_files) == 1
    assert (
        delete_user_resume(
            db_path, actor=user, resume_id=ok_res.resume_id, uploads_dir=tmp_path / "uploads"
        )
        is True
    )
    assert list((tmp_path / "uploads").glob("u*")) == []


def test_resume_storage_metadata_proxied_download_and_orphan_reconciliation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify storage_bucket/key persistence, RBAC download, and orphan reconciliation."""
    db_path = tmp_path / "orphan_reconcile.db"
    uploads_dir = tmp_path / "uploads"
    init_database(db_path)

    owner = register_user(
        db_path,
        username="blob_owner",
        email="owner@example.in",
        full_name="Blob Owner",
        password="StrongPassword123!",
        require_manual_approval=False,
    )
    other = register_user(
        db_path,
        username="blob_other",
        email="other@example.in",
        full_name="Other User",
        password="StrongPassword123!",
        require_manual_approval=False,
    )
    admin = register_user(
        db_path,
        username="blob_admin",
        email="admin@example.in",
        full_name="Admin User",
        password="StrongPassword123!",
        role="admin",
        allow_admin_creation=True,
    )

    class _StubMatcher:
        def recommend(self, **_kw):
            return ()

    res1 = process_and_store_resume(
        db_path,
        uploads_dir,
        actor=owner,
        filename="cv_one.txt",
        content=b"Python FastAPI SQL PostgreSQL Docker developer in Bengaluru India.",
        matcher=_StubMatcher(),  # type: ignore[arg-type]
        vocabulary=(),
    )
    res2 = process_and_store_resume(
        db_path,
        uploads_dir,
        actor=owner,
        filename="cv_two.txt",
        content=b"React TypeScript NextJS PostgreSQL developer in Pune India.",
        matcher=_StubMatcher(),  # type: ignore[arg-type]
        vocabulary=(),
    )
    listed = list_user_resumes(db_path, actor=owner, target_user_id=owner.id)
    assert len(listed) == 2
    assert all(r["storage_bucket"] == "local" for r in listed)
    assert {r["storage_object_key"] for r in listed} == {
        res1.stored_filename,
        res2.stored_filename,
    }

    # Backend-proxied download succeeds for owner/admin and blocks other users
    dl_owner = download_user_resume(
        db_path, actor=owner, resume_id=res1.resume_id, uploads_dir=uploads_dir
    )
    assert dl_owner["mime_type"] == "text/plain"
    assert b"FastAPI" in dl_owner["content"]
    with pytest.raises(AuthorizationError):
        download_user_resume(
            db_path, actor=other, resume_id=res1.resume_id, uploads_dir=uploads_dir
        )

    # Simulate remote deletion failure on account deletion -> records orphan for reconciliation
    def _fail_delete(_target, **_kw):
        return (
            "local",
            [],
            {
                res1.stored_filename: "simulated transient outage",
                res2.stored_filename: "simulated transient outage",
            },
        )

    monkeypatch.setattr("careerlens.db.repositories.delete_resume_blobs_detailed", _fail_delete)
    assert delete_user_account(
        db_path, actor=owner, target_user_id=owner.id, uploads_dir=uploads_dir
    )
    failed_audits = list_audit_events(
        db_path, actor=admin, action_filter="resume_blob_delete_failed"
    )
    assert {str(ev["resource_id"]) for ev in failed_audits} == {
        res1.stored_filename,
        res2.stored_filename,
    }
    assert (uploads_dir / res1.stored_filename).is_file()
    assert (uploads_dir / res2.stored_filename).is_file()

    # Restore real deletion -> admin reconciliation removes orphaned blobs & records success
    monkeypatch.undo()
    rec = reconcile_orphaned_resume_blobs(db_path, actor=admin, uploads_dir=uploads_dir)
    assert rec["pending"] == 2
    assert set(rec["reconciled"]) == {res1.stored_filename, res2.stored_filename}
    assert rec["still_failed"] == {}
    assert not (uploads_dir / res1.stored_filename).is_file()
    assert not (uploads_dir / res2.stored_filename).is_file()

    # Second run finds zero pending orphans
    rec_again = reconcile_orphaned_resume_blobs(db_path, actor=admin, uploads_dir=uploads_dir)
    assert rec_again["pending"] == 0


def test_reconcile_discovers_unresolved_beyond_100_and_routes_bucket_and_rejects_tampered_mime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reconcile past 100 entries, route per recorded bucket, and block MIME tampering."""
    db_path = tmp_path / "storage_reliability.db"
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir()
    init_database(db_path)

    admin = register_user(
        db_path,
        username="recadmin",
        email="recadmin@example.in",
        full_name="Rec Admin",
        password="AdminStrongPassword!2026",
        role="admin",
        allow_admin_creation=True,
    )
    owner = register_user(
        db_path,
        username="recowner",
        email="recowner@example.in",
        full_name="Rec Owner",
        password="OwnerStrongPassword!2026",
        require_manual_approval=False,
    )

    # Insert 105 historical reconciled failures before 1 unresolved failure (#106)
    for idx in range(105):
        key = f"reconciled_{idx:03d}.txt"
        record_audit_event(
            db_path,
            user_id=admin.id,
            actor_username=admin.username,
            action="resume_blob_delete_failed",
            resource_type="resume_storage",
            resource_id=key,
            status="failure",
            details={"storage_bucket": "local", "storage_object_key": key},
        )
        record_audit_event(
            db_path,
            user_id=admin.id,
            actor_username=admin.username,
            action="resume_blob_delete_reconciled",
            resource_type="resume_storage",
            resource_id=key,
            status="success",
            details={"storage_bucket": "local", "storage_object_key": key},
        )

    orphan_key = "unresolved_106.txt"
    (uploads_dir / orphan_key).write_text("late orphan", encoding="utf-8")
    record_audit_event(
        db_path,
        user_id=admin.id,
        actor_username=admin.username,
        action="resume_blob_delete_failed",
        resource_type="resume_storage",
        resource_id=orphan_key,
        status="failure",
        details={"storage_bucket": "local", "storage_object_key": orphan_key},
    )

    rec = reconcile_orphaned_resume_blobs(db_path, actor=admin, uploads_dir=uploads_dir, limit=100)
    assert rec["pending"] == 1
    assert rec["reconciled"] == [orphan_key]
    assert rec["still_failed"] == {}
    assert not (uploads_dir / orphan_key).exists()

    # Local vs Supabase bucket routing even when Supabase Storage settings are configured
    sb_settings = load_settings(
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_BACKEND": "sqlite",
            "CAREERLENS_DB_PATH": str(db_path),
            "CAREERLENS_STORAGE_BACKEND": "supabase",
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "sb_secret_router_key_123456",
            "SUPABASE_STORAGE_BUCKET": "careerlens-resumes",
        }
    )
    local_st = build_resume_storage_for_bucket(
        sb_settings, bucket_name="local", uploads_dir=uploads_dir
    )
    remote_st = build_resume_storage_for_bucket(
        sb_settings, bucket_name="careerlens-resumes", uploads_dir=uploads_dir
    )
    assert isinstance(local_st, LocalDiskResumeStorage)
    assert isinstance(remote_st, SupabaseResumeStorage)
    assert remote_st.bucket_name == "careerlens-resumes"

    class _StubMatcher:
        def recommend(self, **_kw):
            return ()

    local_res = process_and_store_resume(
        db_path,
        uploads_dir,
        actor=owner,
        filename="local_cv.txt",
        content=b"Python FastAPI Docker SQL backend developer India.",
        matcher=_StubMatcher(),  # type: ignore[arg-type]
        vocabulary=(),
    )
    # Download via sb_settings must still read local storage when storage_bucket == 'local'
    dl_local = download_user_resume(
        sb_settings, actor=owner, resume_id=local_res.resume_id, uploads_dir=uploads_dir
    )
    assert b"FastAPI" in dl_local["content"]

    # Download of a Supabase-bucketed record routes to SupabaseResumeStorage (not local disk)
    remote_calls: list[str] = []

    class _FakeSupabaseBucket:
        bucket_name = "custom-resumes"

        def read_resume_bytes(self, stored_filename: str) -> bytes:
            remote_calls.append(f"read:{stored_filename}")
            return b"remote supabase resume content"

        def delete_resume_object(self, stored_filename: str) -> bool:
            remote_calls.append(f"del:{stored_filename}")
            return True

    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO resumes (
                user_id, original_filename, stored_filename, storage_bucket,
                storage_object_key, file_ext, mime_type, file_size_bytes,
                sha256_hash, extraction_status, extracted_text, uploaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                owner.id,
                "remote_cv.txt",
                "remote_cv_uuid.txt",
                "custom-resumes",
                "remote_cv_uuid.txt",
                ".txt",
                "text/plain",
                30,
                "0" * 64,
                "success",
                "remote text",
                "2026-12-01T00:00:00+00:00",
            ),
        )
        remote_id = int(
            conn.execute(
                "SELECT id FROM resumes WHERE stored_filename = 'remote_cv_uuid.txt';"
            ).fetchone()["id"]
        )

    def _route_stub(target=None, *, bucket_name=None, uploads_dir=None, http_transport=None):
        del target, http_transport
        if bucket_name == "custom-resumes":
            return _FakeSupabaseBucket()
        return LocalDiskResumeStorage(uploads_dir) if uploads_dir else None

    monkeypatch.setattr("careerlens.db.repositories.build_resume_storage_for_bucket", _route_stub)
    monkeypatch.setattr(
        "careerlens.storage.resume_storage.build_resume_storage_for_bucket", _route_stub
    )
    dl_remote = download_user_resume(
        sb_settings, actor=owner, resume_id=remote_id, uploads_dir=uploads_dir
    )
    assert dl_remote["content"] == b"remote supabase resume content"
    assert delete_user_resume(
        sb_settings, actor=owner, resume_id=remote_id, uploads_dir=uploads_dir
    )
    assert remote_calls == ["read:remote_cv_uuid.txt", "del:remote_cv_uuid.txt"]
    monkeypatch.undo()

    # Tampered MIME type and tampered storage_object_key extension must be rejected
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE resumes SET mime_type = 'text/html' WHERE id = ?;",
            (local_res.resume_id,),
        )
    with pytest.raises(ResumeStorageError, match="MIME"):
        download_user_resume(
            db_path, actor=owner, resume_id=local_res.resume_id, uploads_dir=uploads_dir
        )

    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE resumes SET mime_type = 'text/plain', "
            "storage_object_key = 'evil.html' WHERE id = ?;",
            (local_res.resume_id,),
        )
    with pytest.raises(ResumeStorageError, match="extension"):
        download_user_resume(
            db_path, actor=owner, resume_id=local_res.resume_id, uploads_dir=uploads_dir
        )
