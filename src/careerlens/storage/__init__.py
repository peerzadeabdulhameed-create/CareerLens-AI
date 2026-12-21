"""Dual resume blob storage backends (local filesystem & Supabase private REST v1)."""

from careerlens.storage.resume_storage import (
    MAX_SIGNED_URL_SECONDS,
    LocalDiskResumeStorage,
    ResumeStorage,
    ResumeStorageError,
    SupabaseResumeStorage,
    build_resume_storage,
    build_resume_storage_for_bucket,
    delete_resume_blob,
    delete_resume_blobs_detailed,
    resolve_storage_location,
)

__all__ = [
    "MAX_SIGNED_URL_SECONDS",
    "LocalDiskResumeStorage",
    "ResumeStorage",
    "ResumeStorageError",
    "SupabaseResumeStorage",
    "build_resume_storage",
    "build_resume_storage_for_bucket",
    "delete_resume_blob",
    "delete_resume_blobs_detailed",
    "resolve_storage_location",
]
