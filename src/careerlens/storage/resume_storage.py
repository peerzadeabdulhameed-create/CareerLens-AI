"""Resume blob storage backends using local disk or Supabase Storage REST v1 via httpx."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import httpx

from careerlens.security.logging_utils import redact_sensitive_text

if TYPE_CHECKING:
    from careerlens.config import AppSettings

_LOGGER = logging.getLogger(__name__)
_SAFE_OBJECT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,180}$")
MAX_SIGNED_URL_SECONDS = 60


class ResumeStorageError(Exception):
    """Raised when storing, reading, or deleting resume bytes fails."""


def _validate_object_key(stored_filename: str) -> str:
    cleaned = stored_filename.strip()
    if ".." in cleaned or "/" in cleaned or "\\" in cleaned:
        raise ResumeStorageError(
            "Invalid resume storage object key: path escapes storage boundary."
        )
    if not _SAFE_OBJECT_KEY_RE.match(cleaned):
        raise ResumeStorageError("Invalid resume storage object key.")
    return cleaned


class ResumeStorage(Protocol):
    """Protocol implemented by local disk and Supabase private storage backends."""

    def store_resume_bytes(
        self,
        stored_filename: str,
        raw_bytes: bytes,
        mime_type: str,
    ) -> str:
        """Persist validated resume bytes and return storage reference string."""

    def read_resume_bytes(self, stored_filename: str) -> bytes:
        """Read stored resume bytes cleanly."""

    def delete_resume_object(self, stored_filename: str) -> bool:
        """Delete stored object idempotently; returns True if removed."""


class LocalDiskResumeStorage:
    """Existing local filesystem resume storage confined strictly to uploads_dir."""

    def __init__(self, uploads_dir: Path) -> None:
        self._uploads_dir = uploads_dir.resolve()

    @property
    def bucket_name(self) -> str:
        """Return logical storage bucket identifier for local filesystem blobs."""
        return "local"

    def _resolve_target(self, stored_filename: str) -> Path:
        safe_key = _validate_object_key(stored_filename)
        target = (self._uploads_dir / safe_key).resolve()
        try:
            target.relative_to(self._uploads_dir)
        except ValueError as exc:
            raise ResumeStorageError("Resolved storage path escapes uploads directory.") from exc
        return target

    def store_resume_bytes(
        self,
        stored_filename: str,
        raw_bytes: bytes,
        mime_type: str,  # noqa: ARG002
    ) -> str:
        self._uploads_dir.mkdir(parents=True, exist_ok=True)
        target = self._resolve_target(stored_filename)
        target.write_bytes(raw_bytes)
        return str(target)

    def read_resume_bytes(self, stored_filename: str) -> bytes:
        target = self._resolve_target(stored_filename)
        if not target.is_file():
            raise ResumeStorageError("Stored resume file not found on disk.")
        return target.read_bytes()

    def delete_resume_object(self, stored_filename: str) -> bool:
        try:
            target = self._resolve_target(stored_filename)
        except ResumeStorageError:
            return False
        if target.is_file():
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                raise ResumeStorageError(f"Failed deleting local resume file: {exc}") from exc
            return True
        return False

    def delete_resume_objects_detailed(
        self,
        stored_filenames: list[str] | tuple[str, ...],
    ) -> tuple[list[str], dict[str, str]]:
        """Delete multiple local files cleanly, reporting deleted keys and per-key errors."""
        deleted: list[str] = []
        failed: dict[str, str] = {}
        for name in stored_filenames:
            try:
                safe_key = _validate_object_key(name)
            except ResumeStorageError as exc:
                failed[str(name)] = str(exc)
                continue
            try:
                self.delete_resume_object(safe_key)
                deleted.append(safe_key)
            except ResumeStorageError as exc:
                failed[safe_key] = str(exc)
        return deleted, failed


class SupabaseResumeStorage:
    """Private Supabase Storage REST v1 client built on httpx."""

    def __init__(
        self,
        *,
        supabase_url: str,
        service_role_key: str,
        bucket: str = "careerlens-resumes",
        timeout_seconds: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = supabase_url.strip().rstrip("/")
        self._key = service_role_key.strip()
        self._bucket = bucket.strip() or "careerlens-resumes"
        self._timeout = float(timeout_seconds)
        self._transport = transport

    @property
    def bucket_name(self) -> str:
        """Return configured private Supabase Storage bucket name."""
        return self._bucket

    def _auth_headers(self, *, content_type: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._key}",
            "apikey": self._key,
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def _object_url(self, stored_filename: str, *, authenticated_read: bool = False) -> str:
        safe_key = _validate_object_key(stored_filename)
        prefix = "object/authenticated" if authenticated_read else "object"
        return f"{self._base_url}/storage/v1/{prefix}/{self._bucket}/{safe_key}"

    def _scrub(self, text: str) -> str:
        return redact_sensitive_text(text, extra_secrets=(self._key,))

    def store_resume_bytes(
        self,
        stored_filename: str,
        raw_bytes: bytes,
        mime_type: str,
    ) -> str:
        if not self._base_url or not self._key:
            raise ResumeStorageError("Supabase Storage URL and service_role key are required.")
        url = self._object_url(stored_filename)
        headers = self._auth_headers(content_type=mime_type)
        headers["x-upsert"] = "false"
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.post(url, content=raw_bytes, headers=headers)
        except httpx.HTTPError as exc:
            raise ResumeStorageError(
                f"Supabase Storage upload failed: {self._scrub(str(exc))}"
            ) from exc

        if resp.status_code < 200 or resp.status_code >= 300:
            raise ResumeStorageError(
                f"Supabase Storage upload rejected (HTTP {resp.status_code}): "
                f"{self._scrub(resp.text[:240])}"
            )
        return f"supabase://{self._bucket}/{_validate_object_key(stored_filename)}"

    def read_resume_bytes(self, stored_filename: str) -> bytes:
        url = self._object_url(stored_filename, authenticated_read=True)
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.get(url, headers=self._auth_headers())
        except httpx.HTTPError as exc:
            raise ResumeStorageError(
                f"Supabase Storage read failed: {self._scrub(str(exc))}"
            ) from exc

        if resp.status_code == 404:
            raise ResumeStorageError("Stored resume object not found in private bucket.")
        if resp.status_code < 200 or resp.status_code >= 300:
            raise ResumeStorageError(
                f"Supabase Storage read rejected (HTTP {resp.status_code}): "
                f"{self._scrub(resp.text[:240])}"
            )
        return resp.content

    def create_signed_url(self, stored_filename: str, *, expires_in: int = 60) -> str:
        """Create a short-lived signed URL capped strictly at 60 seconds."""
        if not self._base_url or not self._key:
            raise ResumeStorageError("Supabase Storage URL and service_role key are required.")
        ttl = int(expires_in)
        if ttl < 1 or ttl > MAX_SIGNED_URL_SECONDS:
            raise ResumeStorageError(
                f"Signed URL expiration must be between 1 and {MAX_SIGNED_URL_SECONDS} seconds."
            )
        safe_key = _validate_object_key(stored_filename)
        url = f"{self._base_url}/storage/v1/object/sign/{self._bucket}/{safe_key}"
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.post(
                    url,
                    json={"expiresIn": ttl},
                    headers=self._auth_headers(content_type="application/json"),
                )
        except httpx.HTTPError as exc:
            raise ResumeStorageError(
                f"Supabase Storage sign failed: {self._scrub(str(exc))}"
            ) from exc

        if resp.status_code < 200 or resp.status_code >= 300:
            raise ResumeStorageError(
                f"Supabase Storage sign rejected (HTTP {resp.status_code}): "
                f"{self._scrub(resp.text[:240])}"
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ResumeStorageError("Invalid JSON response from Supabase signed URL API.") from exc
        signed_path = str(payload.get("signedURL") or payload.get("signedUrl") or "").strip()
        if not signed_path:
            raise ResumeStorageError("Supabase Storage sign response omitted signedURL.")
        if signed_path.startswith("http://") or signed_path.startswith("https://"):
            return signed_path
        if signed_path.startswith("/storage/v1"):
            return f"{self._base_url}{signed_path}"
        if signed_path.startswith("/"):
            return f"{self._base_url}/storage/v1{signed_path}"
        return f"{self._base_url}/storage/v1/{signed_path}"

    def delete_resume_object(self, stored_filename: str) -> bool:
        url = self._object_url(stored_filename)
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.delete(url, headers=self._auth_headers())
        except httpx.HTTPError as exc:
            raise ResumeStorageError(
                f"Supabase Storage delete failed: {self._scrub(str(exc))}"
            ) from exc
        if resp.status_code == 404:
            return False
        if resp.status_code < 200 or resp.status_code >= 300:
            raise ResumeStorageError(
                f"Supabase Storage delete rejected (HTTP {resp.status_code}): "
                f"{self._scrub(resp.text[:240])}"
            )
        return True

    def delete_resume_objects_detailed(
        self,
        stored_filenames: list[str] | tuple[str, ...],
    ) -> tuple[list[str], dict[str, str]]:
        """Batch delete objects, falling back per-key on batch failure to isolate failures."""
        safe_keys: list[str] = []
        failed: dict[str, str] = {}
        for name in stored_filenames:
            try:
                safe_keys.append(_validate_object_key(name))
            except ResumeStorageError as exc:
                failed[str(name)] = str(exc)
        if not safe_keys:
            return [], failed

        url = f"{self._base_url}/storage/v1/object/{self._bucket}"
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.request(
                    "DELETE",
                    url,
                    json={"prefixes": safe_keys},
                    headers=self._auth_headers(content_type="application/json"),
                )
        except httpx.HTTPError as exc:
            batch_err = self._scrub(str(exc))
            _LOGGER.warning("Supabase batch delete error (%s); retrying per object", batch_err)
            return self._delete_per_key_fallback(safe_keys, failed)

        if resp.status_code == 404:
            return list(safe_keys), failed
        if resp.status_code < 200 or resp.status_code >= 300:
            _LOGGER.warning(
                "Supabase batch delete rejected (HTTP %s); retrying per object",
                resp.status_code,
            )
            return self._delete_per_key_fallback(safe_keys, failed)

        try:
            body = resp.json()
        except ValueError:
            body = None

        if isinstance(body, list) and body:
            deleted: list[str] = []
            seen: set[str] = set()
            for item in body:
                if not isinstance(item, dict):
                    continue
                raw_name = str(item.get("name") or item.get("Key") or "").strip()
                key_name = raw_name.split("/")[-1] if "/" in raw_name else raw_name
                if not key_name:
                    continue
                seen.add(key_name)
                if item.get("error"):
                    failed[key_name] = self._scrub(str(item.get("error")))[:200]
                else:
                    deleted.append(key_name)
            for k in safe_keys:
                if k not in seen and k not in failed:
                    deleted.append(k)
            return deleted, failed

        return list(safe_keys), failed

    def _delete_per_key_fallback(
        self,
        safe_keys: list[str],
        failed: dict[str, str],
    ) -> tuple[list[str], dict[str, str]]:
        deleted: list[str] = []
        for key in safe_keys:
            try:
                self.delete_resume_object(key)
                deleted.append(key)
            except ResumeStorageError as exc:
                failed[key] = self._scrub(str(exc))[:200]
        return deleted, failed

    def delete_resume_objects(self, stored_filenames: list[str] | tuple[str, ...]) -> int:
        safe_keys = []
        for name in stored_filenames:
            try:
                safe_keys.append(_validate_object_key(name))
            except ResumeStorageError:
                continue
        if not safe_keys:
            return 0
        url = f"{self._base_url}/storage/v1/object/{self._bucket}"
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.request(
                    "DELETE",
                    url,
                    json={"prefixes": safe_keys},
                    headers=self._auth_headers(content_type="application/json"),
                )
        except httpx.HTTPError as exc:
            raise ResumeStorageError(
                f"Supabase Storage batch delete failed: {self._scrub(str(exc))}"
            ) from exc
        if resp.status_code == 404:
            return 0
        if resp.status_code < 200 or resp.status_code >= 300:
            raise ResumeStorageError(
                f"Supabase Storage batch delete rejected (HTTP {resp.status_code}): "
                f"{self._scrub(resp.text[:240])}"
            )
        return len(safe_keys)


def build_resume_storage_for_bucket(
    target: Any = None,
    *,
    bucket_name: str | None = None,
    uploads_dir: Path | None = None,
    http_transport: httpx.BaseTransport | None = None,
) -> ResumeStorage | None:
    """Resolve explicit `storage_bucket` (`local` vs Supabase bucket), or default backend if unset."""
    norm_bucket = (bucket_name or "").strip()
    effective_dir = uploads_dir if uploads_dir is not None else getattr(target, "uploads_dir", None)
    if norm_bucket == "local":
        if isinstance(effective_dir, Path):
            return LocalDiskResumeStorage(effective_dir)
        return None
    if norm_bucket:
        if target is not None and bool(getattr(target, "has_supabase_storage", False)):
            settings: AppSettings = target
            assert settings.supabase_url is not None
            assert settings.supabase_service_role_key is not None
            return SupabaseResumeStorage(
                supabase_url=settings.supabase_url,
                service_role_key=settings.supabase_service_role_key.get_secret_value(),
                bucket=norm_bucket,
                timeout_seconds=max(10.0, settings.http_timeout_seconds),
                transport=http_transport,
            )
        return None
    return build_resume_storage(
        target,
        uploads_dir=uploads_dir,
        http_transport=http_transport,
    )


def build_resume_storage(
    target: Any = None,
    *,
    uploads_dir: Path | None = None,
    http_transport: httpx.BaseTransport | None = None,
) -> ResumeStorage | None:
    """Return SupabaseResumeStorage when configured, else LocalDiskResumeStorage."""
    if target is not None and bool(getattr(target, "has_supabase_storage", False)):
        settings: AppSettings = target
        assert settings.supabase_url is not None
        assert settings.supabase_service_role_key is not None
        return SupabaseResumeStorage(
            supabase_url=settings.supabase_url,
            service_role_key=settings.supabase_service_role_key.get_secret_value(),
            bucket=settings.supabase_storage_bucket,
            timeout_seconds=max(10.0, settings.http_timeout_seconds),
            transport=http_transport,
        )
    effective_dir = uploads_dir if uploads_dir is not None else getattr(target, "uploads_dir", None)
    if isinstance(effective_dir, Path):
        return LocalDiskResumeStorage(effective_dir)
    return None


def resolve_storage_location(
    target: Any = None,
    *,
    stored_filename: str,
    uploads_dir: Path | None = None,
) -> tuple[str | None, str | None]:
    """Return `(storage_bucket, storage_object_key)` for the configured storage backend."""
    if not stored_filename:
        return None, None
    storage = build_resume_storage(target, uploads_dir=uploads_dir)
    if isinstance(storage, SupabaseResumeStorage):
        return storage.bucket_name, stored_filename
    if isinstance(storage, LocalDiskResumeStorage):
        return storage.bucket_name, stored_filename
    return None, None


def delete_resume_blobs_detailed(
    target: Any = None,
    *,
    uploads_dir: Path | None = None,
    stored_filenames: list[str] | tuple[str, ...],
    bucket_name: str | None = None,
    http_transport: httpx.BaseTransport | None = None,
) -> tuple[str, list[str], dict[str, str]]:
    """Delete one or more resume blobs, returning `(bucket, deleted_keys, failed_map)`."""
    keys = [str(k).strip() for k in stored_filenames if str(k).strip()]
    if not keys:
        return "none", [], {}
    storage = build_resume_storage_for_bucket(
        target,
        bucket_name=bucket_name,
        uploads_dir=uploads_dir,
        http_transport=http_transport,
    )
    if storage is None:
        return (
            (bucket_name or "unconfigured"),
            [],
            {k: "Storage backend is not configured." for k in keys},
        )

    bucket = getattr(storage, "bucket_name", "unknown")
    if len(keys) > 1:
        deleted, failed = storage.delete_resume_objects_detailed(keys)  # type: ignore[attr-defined]
        return bucket, deleted, failed

    key = keys[0]
    try:
        storage.delete_resume_object(key)
        return bucket, [key], {}
    except ResumeStorageError as exc:
        return bucket, [], {key: str(exc)[:200]}


def delete_resume_blob(
    target: Any = None,
    *,
    uploads_dir: Path | None = None,
    stored_filename: str,
    bucket_name: str | None = None,
) -> bool:
    """Best-effort delete of one resume blob across configured local or Supabase storage."""
    storage = build_resume_storage_for_bucket(
        target,
        bucket_name=bucket_name,
        uploads_dir=uploads_dir,
    )
    if storage is None or not stored_filename:
        return False
    try:
        return storage.delete_resume_object(stored_filename)
    except ResumeStorageError as exc:
        _LOGGER.warning("Resume blob delete failed for %s: %s", stored_filename, exc)
        return False
