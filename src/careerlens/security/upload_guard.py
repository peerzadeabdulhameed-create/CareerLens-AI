"""Strict file upload validation, magic-byte checks, and safe UUID disk persistence."""

from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from careerlens.constants import (
    ALLOWED_RESUME_EXTENSIONS,
    MAX_RESUME_SIZE_BYTES,
    PDF_MAGIC_BYTES,
)

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


class UploadValidationError(Exception):
    """Raised when an uploaded resume violates extension, size, or content rules."""


class ValidatedUpload(BaseModel):
    """Validated resume file metadata and payload ready for parsing and storage."""

    model_config = ConfigDict(frozen=True)

    original_filename: str
    stored_filename: str
    file_ext: Literal[".pdf", ".txt"]
    mime_type: str
    file_size_bytes: int
    sha256_hash: str
    raw_bytes: bytes


def sanitize_display_filename(filename: str) -> str:
    """Strip directory components and control characters from an uploaded filename."""
    cleaned = _CONTROL_CHARS_RE.sub("", filename.strip())
    # Handle both Windows and POSIX separators safely
    basename = Path(cleaned.replace("\\", "/")).name.strip()
    if not basename or basename in {".", ".."}:
        raise UploadValidationError("Uploaded filename is empty or invalid.")
    return basename[:200]


def _is_valid_text_payload(content: bytes) -> bool:
    """Reject binary payloads disguised as .txt files."""
    if b"\x00" in content:
        return False
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            decoded = content.decode("cp1252")
        except UnicodeDecodeError:
            return False

    if not decoded.strip():
        return True
    printable = sum(1 for ch in decoded if ch.isprintable() or ch in "\r\n\t")
    return (printable / len(decoded)) >= 0.85


def validate_resume_upload(
    filename: str,
    content: bytes,
    *,
    user_id: int | None = None,
    max_bytes: int = MAX_RESUME_SIZE_BYTES,
) -> ValidatedUpload:
    """Validate uploaded resume filename, size, extension, and binary signatures."""
    safe_name = sanitize_display_filename(filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_RESUME_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_RESUME_EXTENSIONS))
        raise UploadValidationError(
            f"Unsupported file type '{ext or 'none'}'. Allowed formats: {allowed}."
        )

    size_bytes = len(content)
    if size_bytes == 0:
        raise UploadValidationError("Uploaded file is empty (0 bytes).")
    if size_bytes > max_bytes:
        limit_mb = max_bytes / (1024 * 1024)
        raise UploadValidationError(
            f"File size ({size_bytes} bytes) exceeds maximum limit of {limit_mb:.1f} MB."
        )

    if ext == ".pdf":
        if not content.startswith(PDF_MAGIC_BYTES):
            raise UploadValidationError(
                "Invalid PDF header: file does not start with a valid %PDF- signature."
            )
        mime_type = "application/pdf"
    else:
        if not _is_valid_text_payload(content):
            raise UploadValidationError(
                "Invalid TXT file: binary or non-text content detected."
            )
        mime_type = "text/plain"

    sha256_hash = hashlib.sha256(content).hexdigest()
    prefix = f"u{user_id}_" if user_id is not None else ""
    stored_filename = f"{prefix}{uuid.uuid4().hex}{ext}"

    return ValidatedUpload(
        original_filename=safe_name,
        stored_filename=stored_filename,
        file_ext=ext,  # type: ignore[arg-type]
        mime_type=mime_type,
        file_size_bytes=size_bytes,
        sha256_hash=sha256_hash,
        raw_bytes=content,
    )


def save_validated_upload(validated: ValidatedUpload, uploads_dir: Path) -> Path:
    """Persist validated upload bytes safely inside uploads_dir using UUID filename."""
    from careerlens.storage.resume_storage import LocalDiskResumeStorage, ResumeStorageError

    try:
        saved = LocalDiskResumeStorage(uploads_dir).store_resume_bytes(
            validated.stored_filename,
            validated.raw_bytes,
            validated.mime_type,
        )
    except ResumeStorageError as exc:
        raise UploadValidationError(str(exc)) from exc
    return Path(saved)
