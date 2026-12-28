"""Parameterized user-scoped, taxonomy, and admin database repositories."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from careerlens.constants import IT_CATEGORY_NAMES
from careerlens.db.connection import (
    DbContext,
    DbTarget,
    get_connection,
    get_table_columns,
    is_postgres_connection,
    transaction,
)
from careerlens.security.audit import record_audit_event, utc_now_iso
from careerlens.security.auth import (
    AuthenticatedUser,
    require_admin,
    require_owner_or_admin,
)
from careerlens.telemetry import current_perf_trace, record_perf_ms
from careerlens.storage import (
    ResumeStorageError,
    build_resume_storage_for_bucket,
    delete_resume_blobs_detailed,
)

_LOGGER = logging.getLogger(__name__)
_ALLOWED_RESUME_MIME_BY_EXT: dict[str, str] = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
}

_ALLOWED_REMOTE_PREFS: frozenset[str] = frozenset({"onsite", "hybrid", "remote", "any"})
_ALLOWED_EXP_LEVELS: frozenset[str] = frozenset({"student", "fresher", "junior", "mid", "senior"})
_ALLOWED_ROADMAP_STATUS: frozenset[str] = frozenset({"not_started", "in_progress", "completed"})
_ALLOWED_APPLICATION_STATUS: tuple[str, ...] = (
    "Saved",
    "Applied",
    "Interview scheduled",
    "Offer received",
    "Rejected",
)
_ALLOWED_INTERVIEW_TYPES: frozenset[str] = frozenset(
    {"technical", "coding", "hr", "behavioral", "project", "company"}
)


def _actor_ctx(actor: AuthenticatedUser) -> DbContext:
    return DbContext(user_id=actor.id, role=actor.role)


def _delete_storage_blobs_with_tracking(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    targets: list[tuple[str, str | None, str | None]],
    uploads_dir: Path | None = None,
    user_deleted: bool = False,
) -> dict[str, Any]:
    """Delete resume blobs via batch/single storage APIs and record failures for reconciliation."""
    keys_by_bucket: dict[str | None, list[str]] = {}
    meta_by_key: dict[str, tuple[str, str | None]] = {}
    for stored_filename, storage_bucket, storage_object_key in targets:
        key = str(storage_object_key or stored_filename or "").strip()
        if not key:
            continue
        raw_bucket = (str(storage_bucket).strip() if storage_bucket is not None else "")
        bucket_key: str | None = None if raw_bucket in ("", "unknown") else raw_bucket
        keys_by_bucket.setdefault(bucket_key, []).append(key)
        meta_by_key[key] = (str(stored_filename), bucket_key)

    if not keys_by_bucket:
        return {"deleted": [], "failed": {}}

    eff_target = (
        db_path
        if (not isinstance(db_path, Path) and bool(getattr(db_path, "has_supabase_storage", False)))
        else None
    )
    if eff_target is None and uploads_dir is None:
        return {"deleted": [], "failed": {}}

    all_deleted: list[str] = []
    all_failed: dict[str, str] = {}
    resolved_buckets: dict[str, str] = {}
    for bucket_key, group_keys in keys_by_bucket.items():
        bucket_used, deleted_keys, failed_map = delete_resume_blobs_detailed(
            eff_target,
            uploads_dir=uploads_dir,
            stored_filenames=group_keys,
            bucket_name=bucket_key,
        )
        all_deleted.extend(deleted_keys)
        for obj_key, err_msg in failed_map.items():
            all_failed[obj_key] = err_msg
            resolved_buckets[obj_key] = bucket_key or bucket_used

    if all_failed:
        audit_uid = None if user_deleted else actor.id
        audit_ctx = _actor_ctx(actor)
        for obj_key, err_msg in all_failed.items():
            stored_name, recorded_bucket = meta_by_key.get(obj_key, (obj_key, None))
            eff_bucket = recorded_bucket or resolved_buckets.get(obj_key, "unknown")
            _LOGGER.warning(
                "Resume storage deletion failed (bucket=%s, key=%s): %s",
                eff_bucket,
                obj_key,
                err_msg,
            )
            try:
                record_audit_event(
                    db_path,
                    user_id=audit_uid,
                    actor_username=actor.username,
                    action="resume_blob_delete_failed",
                    resource_type="resume_storage",
                    resource_id=obj_key,
                    status="failure",
                    details={
                        "storage_bucket": eff_bucket,
                        "storage_object_key": obj_key,
                        "stored_filename": stored_name,
                        "error": err_msg,
                    },
                    context=audit_ctx,
                )
            except Exception as audit_exc:
                _LOGGER.warning(
                    "Unable to record orphan storage audit row for %s (%s)",
                    obj_key,
                    type(audit_exc).__name__,
                )
    return {"deleted": all_deleted, "failed": all_failed}


def reconcile_orphaned_resume_blobs(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    uploads_dir: Path | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Retry unresolved resume_blob_delete_failed entries cleanly and audit reconciled objects."""
    require_admin(actor, db_path=db_path, resource="storage_orphan_reconcile")
    safe_limit = max(1, min(int(limit), 500))
    with transaction(db_path, read_only=True, context=_actor_ctx(actor)) as conn:
        unresolved_rows = conn.execute(
            """
            SELECT f.id, f.resource_id, f.details_json
            FROM audit_logs f
            WHERE f.action = 'resume_blob_delete_failed'
              AND f.id IN (
                  SELECT MAX(f2.id)
                  FROM audit_logs f2
                  WHERE f2.action = 'resume_blob_delete_failed'
                    AND f2.resource_id IS NOT NULL
                    AND f2.resource_id <> ''
                  GROUP BY f2.resource_id
              )
              AND NOT EXISTS (
                  SELECT 1
                  FROM audit_logs r
                  WHERE r.action = 'resume_blob_delete_reconciled'
                    AND r.resource_id = f.resource_id
                    AND r.id > f.id
              )
            ORDER BY f.id ASC
            LIMIT ?;
            """,
            (safe_limit,),
        ).fetchall()

    keys_by_bucket: dict[str | None, list[str]] = {}
    pending_count = 0
    for row in unresolved_rows:
        key = str(row["resource_id"] or "").strip()
        if not key:
            continue
        details = json.loads(row["details_json"] or "{}")
        raw_bucket = str(details.get("storage_bucket") or "").strip()
        bucket_key: str | None = None if raw_bucket in ("", "unknown") else raw_bucket
        keys_by_bucket.setdefault(bucket_key, []).append(key)
        pending_count += 1

    if pending_count == 0:
        return {"pending": 0, "reconciled": [], "still_failed": {}}

    eff_target = (
        db_path
        if (not isinstance(db_path, Path) and bool(getattr(db_path, "has_supabase_storage", False)))
        else None
    )
    all_reconciled: list[str] = []
    all_still_failed: dict[str, str] = {}
    for bucket_key, group_keys in keys_by_bucket.items():
        bucket_used, deleted_keys, failed_map = delete_resume_blobs_detailed(
            eff_target,
            uploads_dir=uploads_dir,
            stored_filenames=group_keys,
            bucket_name=bucket_key,
        )
        recorded_bucket = bucket_key or bucket_used
        for k in deleted_keys:
            all_reconciled.append(k)
            record_audit_event(
                db_path,
                user_id=actor.id,
                actor_username=actor.username,
                action="resume_blob_delete_reconciled",
                resource_type="resume_storage",
                resource_id=k,
                status="success",
                details={"storage_bucket": recorded_bucket, "storage_object_key": k},
                context=_actor_ctx(actor),
            )
        for k, err_msg in failed_map.items():
            all_still_failed[k] = err_msg
            _LOGGER.warning("Orphan resume blob reconciliation failed for %s: %s", k, err_msg)

    return {
        "pending": pending_count,
        "reconciled": all_reconciled,
        "still_failed": all_still_failed,
    }


# ---------------------------------------------------------------------------
# Public / Authenticated Taxonomy & Data Explorer Queries (Reference Data Only)
# ---------------------------------------------------------------------------


def list_it_categories(db_path: DbTarget) -> list[dict[str, Any]]:
    """Return all 18 India IT categories in canonical display order."""
    conn = get_connection(db_path, read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT id, slug, name, description, display_order
            FROM it_categories
            ORDER BY display_order ASC;
            """
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def list_active_occupations(
    db_path: DbTarget,
    *,
    category_name: str | None = None,
    search_query: str | None = None,
) -> list[dict[str, Any]]:
    """List active India IT reference occupations with essential/optional skill counts."""
    clauses = ["dv.validation_status = 'active'", "o.is_active = TRUE"]
    params: list[Any] = []

    if category_name and category_name.strip() and category_name.strip() != "All":
        clauses.append("c.name = ?")
        params.append(category_name.strip())

    if search_query and search_query.strip():
        like = f"%{search_query.strip().lower()}%"
        clauses.append(
            "(LOWER(o.title) LIKE ? OR LOWER(o.alt_labels_json) LIKE ? "
            "OR LOWER(o.description) LIKE ?)"
        )
        params.extend([like, like, like])

    where_sql = " AND ".join(clauses)
    conn = get_connection(db_path, read_only=True)
    try:
        occ_cols = get_table_columns(conn, "occupations")
        domain_expr = (
            "o.career_domain" if "career_domain" in occ_cols else "'' AS career_domain"
        )
        origin_expr = (
            "o.role_origin"
            if "role_origin" in occ_cols
            else "'official_occupation' AS role_origin"
        )
        meta_expr = (
            "o.profile_metadata_json"
            if "profile_metadata_json" in occ_cols
            else "'{}' AS profile_metadata_json"
        )
        rows = conn.execute(
            f"""
            SELECT
                o.id,
                o.occupation_code,
                o.isco_group,
                o.nco_2015_code,
                o.title,
                o.alt_labels_json,
                o.description,
                {domain_expr},
                {origin_expr},
                {meta_expr},
                c.name AS category_name,
                c.slug AS category_slug,
                o.source_attribution,
                dv.version_tag,
                COALESCE(SUM(CASE WHEN osm.relation_type = 'essential' THEN 1 ELSE 0 END), 0)
                    AS essential_skill_count,
                COALESCE(SUM(CASE WHEN osm.relation_type = 'optional' THEN 1 ELSE 0 END), 0)
                    AS optional_skill_count
            FROM occupations o
            INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
            INNER JOIN it_categories c ON c.id = o.category_id
            LEFT JOIN occupation_skill_map osm ON osm.occupation_id = o.id
            WHERE {where_sql}
            GROUP BY o.id, c.id, c.name, c.slug, c.display_order, dv.id, dv.version_tag
            ORDER BY c.display_order ASC, o.title ASC;
            """,  # noqa: S608 - clauses composed exclusively of static SQL predicates
            params,
        ).fetchall()

        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["alt_labels"] = json.loads(item.pop("alt_labels_json") or "[]")
            item["career_domain"] = str(item.get("career_domain") or item.get("category_name") or "")
            item["role_origin"] = str(item.get("role_origin") or "official_occupation")
            raw_meta = item.pop("profile_metadata_json", "{}") or "{}"
            try:
                parsed_meta = json.loads(raw_meta)
                item["profile_metadata"] = parsed_meta if isinstance(parsed_meta, dict) else {}
            except Exception:
                item["profile_metadata"] = {}
            results.append(item)
        return results
    finally:
        conn.close()


def get_occupation_detail(db_path: DbTarget, occupation_id: int) -> dict[str, Any] | None:
    """Return full occupation details and separate essential/optional skills."""
    conn = get_connection(db_path, read_only=True)
    try:
        occ_cols = get_table_columns(conn, "occupations")
        domain_expr = (
            "o.career_domain" if "career_domain" in occ_cols else "'' AS career_domain"
        )
        origin_expr = (
            "o.role_origin"
            if "role_origin" in occ_cols
            else "'official_occupation' AS role_origin"
        )
        meta_expr = (
            "o.profile_metadata_json"
            if "profile_metadata_json" in occ_cols
            else "'{}' AS profile_metadata_json"
        )
        occ_row = conn.execute(
            f"""
            SELECT
                o.id, o.occupation_code, o.isco_group, o.nco_2015_code, o.title,
                o.alt_labels_json, o.description, o.source_attribution,
                {domain_expr}, {origin_expr}, {meta_expr},
                c.name AS category_name, dv.version_tag
            FROM occupations o
            INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
            INNER JOIN it_categories c ON c.id = o.category_id
            WHERE o.id = ? AND dv.validation_status = 'active' AND o.is_active = TRUE;
            """,  # noqa: S608 - static schema-guarded column expressions
            (occupation_id,),
        ).fetchone()
        if occ_row is None:
            return None

        skill_rows = conn.execute(
            """
            SELECT
                s.id, s.skill_code, s.preferred_label, s.alt_labels_json,
                s.skill_type, s.reuse_level, s.description, s.source_attribution,
                osm.relation_type, osm.weight
            FROM occupation_skill_map osm
            INNER JOIN skills s ON s.id = osm.skill_id
            WHERE osm.occupation_id = ?
            ORDER BY osm.relation_type ASC, s.preferred_label ASC;
            """,
            (occupation_id,),
        ).fetchall()

        essential_skills: list[dict[str, Any]] = []
        optional_skills: list[dict[str, Any]] = []
        for srow in skill_rows:
            sdict = dict(srow)
            sdict["alt_labels"] = json.loads(sdict.pop("alt_labels_json") or "[]")
            if sdict["relation_type"] == "essential":
                essential_skills.append(sdict)
            else:
                optional_skills.append(sdict)

        detail = dict(occ_row)
        detail["alt_labels"] = json.loads(detail.pop("alt_labels_json") or "[]")
        detail["career_domain"] = str(detail.get("career_domain") or detail.get("category_name") or "")
        detail["role_origin"] = str(detail.get("role_origin") or "official_occupation")
        raw_meta = detail.pop("profile_metadata_json", "{}") or "{}"
        try:
            parsed_meta = json.loads(raw_meta)
            detail["profile_metadata"] = parsed_meta if isinstance(parsed_meta, dict) else {}
        except Exception:
            detail["profile_metadata"] = {}
        detail["essential_skills"] = essential_skills
        detail["optional_skills"] = optional_skills
        return detail
    finally:
        conn.close()


def list_active_skills(
    db_path: Path,
    *,
    search_query: str | None = None,
    skill_type: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Return skills belonging to the active IT taxonomy."""
    safe_limit = max(1, min(int(limit), 2000))
    clauses = ["dv.validation_status = 'active'"]
    params: list[Any] = []

    if skill_type and skill_type.strip() and skill_type.strip() != "All":
        clauses.append("s.skill_type = ?")
        params.append(skill_type.strip())

    if search_query and search_query.strip():
        like = f"%{search_query.strip().lower()}%"
        clauses.append("(LOWER(s.preferred_label) LIKE ? OR LOWER(s.alt_labels_json) LIKE ?)")
        params.extend([like, like])

    where_sql = " AND ".join(clauses)
    params.append(safe_limit)

    conn = get_connection(db_path, read_only=True)
    try:
        rows = conn.execute(
            f"""
            SELECT
                s.id, s.skill_code, s.preferred_label, s.alt_labels_json,
                s.skill_type, s.reuse_level, s.description, s.source_attribution
            FROM skills s
            INNER JOIN dataset_versions dv ON dv.id = s.dataset_version_id
            WHERE {where_sql}
            ORDER BY s.preferred_label ASC
            LIMIT ?;
            """,  # noqa: S608 - static SQL clauses with parameterized bindings
            params,
        ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["alt_labels"] = json.loads(item.pop("alt_labels_json") or "[]")
            results.append(item)
        return results
    finally:
        conn.close()


def get_active_dataset_metadata(db_path: DbTarget) -> dict[str, Any] | None:
    """Return metadata for the currently active taxonomy dataset version, if any."""
    conn = get_connection(db_path, read_only=True)
    try:
        row = conn.execute(
            """
            SELECT id, dataset_name, source_name, source_url, license_name,
                   version_tag, record_count, published_at, activated_at
            FROM dataset_versions
            WHERE validation_status = 'active'
            ORDER BY activated_at DESC, id DESC
            LIMIT 1;
            """
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def get_active_taxonomy_counts(db_path: DbTarget) -> dict[str, int]:
    """Return reference counts for categories, active IT occupations, and skills."""
    conn = get_connection(db_path, read_only=True)
    try:
        categories_count = conn.execute("SELECT COUNT(*) FROM it_categories;").fetchone()[0]
        occupations_count = conn.execute(
            """
            SELECT COUNT(*) FROM occupations o
            INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
            WHERE dv.validation_status = 'active' AND o.is_active = TRUE;
            """
        ).fetchone()[0]
        skills_count = conn.execute(
            """
            SELECT COUNT(*) FROM skills s
            INNER JOIN dataset_versions dv ON dv.id = s.dataset_version_id
            WHERE dv.validation_status = 'active';
            """
        ).fetchone()[0]
        return {
            "categories": int(categories_count),
            "occupations": int(occupations_count),
            "skills": int(skills_count),
        }
    finally:
        conn.close()


def get_taxonomy_quality_summary(db_path: DbTarget) -> dict[str, Any]:
    """Compute reference taxonomy completeness, missing-field, and duplicate metrics."""
    conn = get_connection(db_path, read_only=True)
    try:
        occ_total = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM occupations o
                INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
                WHERE dv.validation_status = 'active' AND o.is_active = TRUE;
                """
            ).fetchone()[0]
        )
        skill_total = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM skills s
                INNER JOIN dataset_versions dv ON dv.id = s.dataset_version_id
                WHERE dv.validation_status = 'active';
                """
            ).fetchone()[0]
        )
        rel_counts = {
            str(r["relation_type"]): int(r["cnt"])
            for r in conn.execute(
                """
                SELECT osm.relation_type, COUNT(*) AS cnt
                FROM occupation_skill_map osm
                INNER JOIN dataset_versions dv ON dv.id = osm.dataset_version_id
                WHERE dv.validation_status = 'active'
                GROUP BY osm.relation_type;
                """
            ).fetchall()
        }
        missing_nco = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM occupations o
                INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
                WHERE dv.validation_status = 'active' AND o.is_active = TRUE
                  AND COALESCE(TRIM(o.nco_2015_code), '') = '';
                """
            ).fetchone()[0]
        )
        missing_occ_alt = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM occupations o
                INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
                WHERE dv.validation_status = 'active' AND o.is_active = TRUE
                  AND COALESCE(TRIM(o.alt_labels_json), '[]') IN ('', '[]');
                """
            ).fetchone()[0]
        )
        missing_skill_desc = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM skills s
                INNER JOIN dataset_versions dv ON dv.id = s.dataset_version_id
                WHERE dv.validation_status = 'active'
                  AND COALESCE(TRIM(s.description), '') = '';
                """
            ).fetchone()[0]
        )
        dup_occ_titles = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT LOWER(TRIM(o.title)) AS t, COUNT(*) AS c
                    FROM occupations o
                    INNER JOIN dataset_versions dv ON dv.id = o.dataset_version_id
                    WHERE dv.validation_status = 'active' AND o.is_active = TRUE
                    GROUP BY LOWER(TRIM(o.title))
                    HAVING COUNT(*) > 1
                ) AS dup_occ_sub;
                """
            ).fetchone()[0]
        )
        dup_skill_labels = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT LOWER(TRIM(s.preferred_label)) AS lbl, COUNT(*) AS c
                    FROM skills s
                    INNER JOIN dataset_versions dv ON dv.id = s.dataset_version_id
                    WHERE dv.validation_status = 'active'
                    GROUP BY LOWER(TRIM(s.preferred_label))
                    HAVING COUNT(*) > 1
                ) AS dup_skill_sub;
                """
            ).fetchone()[0]
        )
        return {
            "occupations_count": occ_total,
            "skills_count": skill_total,
            "essential_relations": rel_counts.get("essential", 0),
            "optional_relations": rel_counts.get("optional", 0),
            "total_relations": sum(rel_counts.values()),
            "missing_nco_2015_code": missing_nco,
            "missing_occ_alt_labels": missing_occ_alt,
            "missing_skill_description": missing_skill_desc,
            "duplicate_occupation_titles": dup_occ_titles,
            "duplicate_skill_labels": dup_skill_labels,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# User-Scoped Privacy, Resume & Recommendation Repositories (IDOR-Guarded)
# ---------------------------------------------------------------------------


def _fetch_privacy_preferences_on_conn(conn: Any, target_user_id: int) -> dict[str, Any]:
    """Fetch user privacy preferences on an existing connection (caller verifies authz)."""
    row = conn.execute(
        """
        SELECT user_id, consent_resume_storage, consent_analytics_aggregation,
               COALESCE(consent_external_ai, FALSE) AS consent_external_ai,
               retention_days, updated_at
        FROM user_privacy_preferences
        WHERE user_id = ?;
        """,
        (target_user_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"Privacy preferences not found for user_id={target_user_id}")
    return {
        "user_id": int(row["user_id"]),
        "consent_resume_storage": bool(row["consent_resume_storage"]),
        "consent_analytics_aggregation": bool(row["consent_analytics_aggregation"]),
        "consent_external_ai": bool(row["consent_external_ai"]),
        "retention_days": int(row["retention_days"]),
        "updated_at": row["updated_at"],
    }


def get_privacy_preferences(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
) -> dict[str, Any]:
    """Fetch user privacy preferences enforcing owner-or-admin authorization."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"privacy:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_privacy_preferences_on_conn(conn, target_user_id)
    finally:
        conn.close()


def update_privacy_preferences(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    consent_resume_storage: bool,
    consent_analytics_aggregation: bool,
    retention_days: int,
    consent_external_ai: bool | None = None,
) -> dict[str, Any]:
    """Update user privacy consent preferences with validation and audit logging."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"privacy:{target_user_id}"
    )
    if retention_days < 1 or retention_days > 3650:
        raise ValueError("retention_days must be between 1 and 3650.")

    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        if consent_external_ai is None:
            conn.execute(
                """
                UPDATE user_privacy_preferences
                SET consent_resume_storage = ?,
                    consent_analytics_aggregation = ?,
                    retention_days = ?,
                    updated_at = ?
                WHERE user_id = ?;
                """,
                (
                    bool(consent_resume_storage),
                    bool(consent_analytics_aggregation),
                    int(retention_days),
                    now_iso,
                    target_user_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE user_privacy_preferences
                SET consent_resume_storage = ?,
                    consent_analytics_aggregation = ?,
                    consent_external_ai = ?,
                    retention_days = ?,
                    updated_at = ?
                WHERE user_id = ?;
                """,
                (
                    bool(consent_resume_storage),
                    bool(consent_analytics_aggregation),
                    bool(consent_external_ai),
                    int(retention_days),
                    now_iso,
                    target_user_id,
                ),
            )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="privacy_update",
            resource_type="user_privacy_preferences",
            resource_id=str(target_user_id),
            status="success",
            details={"retention_days": int(retention_days)},
        )

    return get_privacy_preferences(db_path, actor=actor, target_user_id=target_user_id)


def _fetch_user_resumes_on_conn(conn: Any, target_user_id: int) -> list[dict[str, Any]]:
    """Return resumes owned by target_user_id on an existing connection (caller verifies authz)."""
    rows = conn.execute(
        """
        SELECT id, user_id, original_filename, stored_filename, storage_bucket,
               storage_object_key, file_ext, mime_type, file_size_bytes, sha256_hash,
               word_count, extraction_status, extraction_warnings_json, uploaded_at
        FROM resumes
        WHERE user_id = ?
        ORDER BY uploaded_at DESC, id DESC;
        """,
        (target_user_id,),
    ).fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["extraction_warnings"] = json.loads(item.pop("extraction_warnings_json") or "[]")
        results.append(item)
    return results


def list_user_resumes(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
) -> list[dict[str, Any]]:
    """Return resumes owned by target_user_id (enforcing owner-or-admin access)."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"resumes:user:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_user_resumes_on_conn(conn, target_user_id)
    finally:
        conn.close()


def _is_owner_or_admin_authorized(actor: AuthenticatedUser | None, owner_id: int) -> bool:
    """Return True when actor satisfies require_owner_or_admin without mutating audit logs."""
    return (
        actor is not None
        and actor.is_active
        and actor.approval_status == "approved"
        and (actor.role == "admin" or actor.id == owner_id)
    )


def _fetch_resume_extraction_on_conn(conn: Any, resume_id: int) -> dict[str, Any] | None:
    """Read and decode latest extraction row for an already-authorized resume_id."""
    row = conn.execute(
        """
        SELECT id, resume_id, user_id, extracted_skills_json, experience_years_min,
               experience_years_max, experience_snippets_json, education_json,
               overall_confidence, extractor_version, created_at
        FROM resume_extractions
        WHERE resume_id = ?
        ORDER BY id DESC
        LIMIT 1;
        """,
        (resume_id,),
    ).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["extracted_skills"] = json.loads(item.pop("extracted_skills_json") or "[]")
    item["experience_snippets"] = json.loads(item.pop("experience_snippets_json") or "[]")
    item["education"] = json.loads(item.pop("education_json") or "[]")
    return item


def _fetch_recommendations_on_conn(conn: Any, resume_id: int) -> list[dict[str, Any]]:
    """Read and decode ranked career recommendations for an already-authorized resume_id."""
    occ_cols = get_table_columns(conn, "occupations")
    domain_expr = (
        "o.career_domain" if "career_domain" in occ_cols else "'' AS career_domain"
    )
    origin_expr = (
        "o.role_origin"
        if "role_origin" in occ_cols
        else "'official_occupation' AS role_origin"
    )
    rows = conn.execute(
        f"""
        SELECT
            cr.id, cr.resume_id, cr.user_id, cr.occupation_id,
            o.title AS occupation_title, o.isco_group, o.nco_2015_code,
            {domain_expr}, {origin_expr},
            c.name AS category_name,
            cr.tfidf_similarity, cr.essential_coverage, cr.optional_coverage,
            cr.overall_match_score, cr.matched_skills_json,
            cr.missing_essential_skills_json, cr.missing_optional_skills_json,
            cr.explanation_json, cr.model_version, cr.created_at
        FROM career_recommendations cr
        INNER JOIN occupations o ON o.id = cr.occupation_id
        INNER JOIN it_categories c ON c.id = o.category_id
        WHERE cr.resume_id = ?
        ORDER BY cr.overall_match_score DESC, cr.id ASC;
        """,  # noqa: S608 - static PRAGMA-guarded column expressions
        (resume_id,),
    ).fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["career_domain"] = str(item.get("career_domain") or item.get("category_name") or "")
        item["role_origin"] = str(item.get("role_origin") or "official_occupation")
        item["matched_skills"] = json.loads(item.pop("matched_skills_json") or "[]")
        item["missing_essential_skills"] = json.loads(
            item.pop("missing_essential_skills_json") or "[]"
        )
        item["missing_optional_skills"] = json.loads(
            item.pop("missing_optional_skills_json") or "[]"
        )
        item["explanation"] = json.loads(item.pop("explanation_json") or "{}")
        results.append(item)
    return results


def get_resume_extraction(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    resume_id: int,
) -> dict[str, Any] | None:
    """Return extracted skills/experience/education for resume_id in one read-only tx."""
    denied_owner_id: int | None = None
    result: dict[str, Any] | None = None
    with transaction(db_path, read_only=True, context=_actor_ctx(actor)) as conn:
        owner_row = conn.execute(
            "SELECT user_id FROM resumes WHERE id = ?;", (resume_id,)
        ).fetchone()
        if owner_row is None:
            return None
        owner_id = int(owner_row["user_id"])
        if not _is_owner_or_admin_authorized(actor, owner_id):
            denied_owner_id = owner_id
        else:
            result = _fetch_resume_extraction_on_conn(conn, resume_id)

    if denied_owner_id is not None:
        require_owner_or_admin(
            actor,
            denied_owner_id,
            db_path=db_path,
            resource=f"extraction:{resume_id}",
        )
    return result


def get_resume_text(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    resume_id: int,
) -> str | None:
    """Return stored extracted_text for resume_id after strict ownership enforcement."""
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        row = conn.execute(
            "SELECT user_id, extracted_text FROM resumes WHERE id = ?;",
            (resume_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return None
    owner_id = int(row["user_id"])
    require_owner_or_admin(actor, owner_id, db_path=db_path, resource=f"resume_text:{resume_id}")
    return str(row["extracted_text"]) if row["extracted_text"] is not None else None


def list_user_recommendations(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    resume_id: int,
) -> list[dict[str, Any]]:
    """Return career recommendations for resume_id in one read-only transaction."""
    denied_owner_id: int | None = None
    results: list[dict[str, Any]] = []
    with transaction(db_path, read_only=True, context=_actor_ctx(actor)) as conn:
        owner_row = conn.execute(
            "SELECT user_id FROM resumes WHERE id = ?;", (resume_id,)
        ).fetchone()
        if owner_row is None:
            return []
        owner_id = int(owner_row["user_id"])
        if not _is_owner_or_admin_authorized(actor, owner_id):
            denied_owner_id = owner_id
        else:
            results = _fetch_recommendations_on_conn(conn, resume_id)

    if denied_owner_id is not None:
        require_owner_or_admin(
            actor,
            denied_owner_id,
            db_path=db_path,
            resource=f"recommendations:{resume_id}",
        )
    return results


def load_resume_bundle(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    resume_id: int,
    include_text: bool = True,
    include_extraction: bool = True,
    include_recommendations: bool = True,
) -> dict[str, Any]:
    """Load resume text, extraction, and recommendations in one authorized read-only tx."""
    denied_owner_id: int | None = None
    bundle: dict[str, Any] = {
        "exists": False,
        "resume_text": None,
        "extraction": None,
        "recommendations": [],
    }
    select_cols = "user_id, extracted_text" if include_text else "user_id"
    with transaction(db_path, read_only=True, context=_actor_ctx(actor)) as conn:
        owner_row = conn.execute(
            f"SELECT {select_cols} FROM resumes WHERE id = ?;",  # noqa: S608 - static columns
            (resume_id,),
        ).fetchone()
        if owner_row is None:
            return bundle
        owner_id = int(owner_row["user_id"])
        if not _is_owner_or_admin_authorized(actor, owner_id):
            denied_owner_id = owner_id
        else:
            bundle["exists"] = True
            if include_text:
                raw_text = owner_row["extracted_text"]
                bundle["resume_text"] = str(raw_text) if raw_text is not None else None
            if include_extraction:
                bundle["extraction"] = _fetch_resume_extraction_on_conn(conn, resume_id)
            if include_recommendations:
                bundle["recommendations"] = _fetch_recommendations_on_conn(conn, resume_id)

    if denied_owner_id is not None:
        require_owner_or_admin(
            actor,
            denied_owner_id,
            db_path=db_path,
            resource=f"resume_bundle:{resume_id}",
        )
    return bundle


def delete_user_resume(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    resume_id: int,
    uploads_dir: Path | None = None,
) -> bool:
    """Delete one user resume (and cascaded extractions/recommendations) safely."""
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        row = conn.execute(
            """
            SELECT user_id, stored_filename, storage_bucket, storage_object_key
            FROM resumes WHERE id = ?;
            """,
            (resume_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return False

    owner_id = int(row["user_id"])
    stored_filename = str(row["stored_filename"])
    storage_bucket = str(row["storage_bucket"]) if row["storage_bucket"] is not None else None
    storage_object_key = (
        str(row["storage_object_key"]) if row["storage_object_key"] is not None else None
    )
    require_owner_or_admin(actor, owner_id, db_path=db_path, resource=f"resume:{resume_id}")

    with transaction(db_path, context=_actor_ctx(actor)) as tx_conn:
        tx_conn.execute("DELETE FROM resumes WHERE id = ?;", (resume_id,))
        record_audit_event(
            tx_conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="resume_delete",
            resource_type="resume",
            resource_id=str(resume_id),
            status="success",
            details={
                "owner_user_id": owner_id,
                "storage_bucket": storage_bucket or "local",
                "storage_object_key": storage_object_key or stored_filename,
            },
        )

    _delete_storage_blobs_with_tracking(
        db_path,
        actor=actor,
        targets=[(stored_filename, storage_bucket, storage_object_key)],
        uploads_dir=uploads_dir,
        user_deleted=False,
    )
    return True


def download_user_resume(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    resume_id: int,
    uploads_dir: Path | None = None,
) -> dict[str, Any]:
    """Backend-proxied resume download enforcing ownership, MIME verification, and audit trail."""
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        row = conn.execute(
            """
            SELECT id, user_id, original_filename, stored_filename, storage_bucket,
                   storage_object_key, file_ext, mime_type
            FROM resumes
            WHERE id = ?;
            """,
            (resume_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        raise FileNotFoundError(f"Resume {resume_id} not found.")

    owner_id = int(row["user_id"])
    require_owner_or_admin(
        actor,
        owner_id,
        db_path=db_path,
        resource=f"resume_download:{resume_id}",
    )

    file_ext = str(row["file_ext"]).lower()
    expected_mime = _ALLOWED_RESUME_MIME_BY_EXT.get(file_ext)
    mime_type = str(row["mime_type"]).lower()
    if expected_mime is None or mime_type != expected_mime:
        raise ResumeStorageError("Stored resume MIME type does not match permitted PDF/TXT formats.")

    object_key = str(row["storage_object_key"] or row["stored_filename"] or "").strip()
    if Path(object_key).suffix.lower() != file_ext:
        raise ResumeStorageError(
            "Stored resume object extension does not match permitted PDF/TXT format."
        )

    recorded_bucket = (
        str(row["storage_bucket"]).strip() if row["storage_bucket"] is not None else ""
    )
    bucket_arg = None if recorded_bucket in ("", "unknown") else recorded_bucket
    storage = build_resume_storage_for_bucket(
        db_path if not isinstance(db_path, Path) else None,
        bucket_name=bucket_arg,
        uploads_dir=uploads_dir,
    )
    if storage is None:
        raise ResumeStorageError("Resume storage backend is not configured.")

    raw_bytes = storage.read_resume_bytes(object_key)
    record_audit_event(
        db_path,
        user_id=actor.id,
        actor_username=actor.username,
        action="resume_download",
        resource_type="resume",
        resource_id=str(resume_id),
        status="success",
        details={"owner_user_id": owner_id, "mime_type": mime_type},
        context=_actor_ctx(actor),
    )
    return {
        "resume_id": int(row["id"]),
        "filename": str(row["original_filename"]),
        "mime_type": mime_type,
        "file_ext": file_ext,
        "content": raw_bytes,
    }


def export_user_data(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
) -> dict[str, Any]:
    """Export user's profile (no password hash), privacy prefs, resumes, and analyses."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"export:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        user_row = conn.execute(
            """
            SELECT id, username, email, full_name, role, is_active, created_at, last_login_at
            FROM users
            WHERE id = ?;
            """,
            (target_user_id,),
        ).fetchone()
        if user_row is None:
            raise KeyError(f"User {target_user_id} not found.")

        extractions = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, resume_id, extracted_skills_json, experience_years_min,
                       experience_years_max, experience_snippets_json, education_json,
                       overall_confidence, extractor_version, created_at
                FROM resume_extractions
                WHERE user_id = ?
                ORDER BY id DESC;
                """,
                (target_user_id,),
            ).fetchall()
        ]
    finally:
        conn.close()

    prefs = get_privacy_preferences(db_path, actor=actor, target_user_id=target_user_id)
    career_profile = get_user_career_profile(db_path, actor=actor, target_user_id=target_user_id)
    resumes = list_user_resumes(db_path, actor=actor, target_user_id=target_user_id)
    recommendations: list[dict[str, Any]] = []
    for res in resumes:
        recommendations.extend(
            list_user_recommendations(db_path, actor=actor, resume_id=int(res["id"]))
        )
    roadmap_items = list_learning_roadmap_items(db_path, actor=actor, target_user_id=target_user_id)
    assessments = list_skill_assessments(db_path, actor=actor, target_user_id=target_user_id)
    readiness = list_readiness_history(db_path, actor=actor, target_user_id=target_user_id)
    saved = list_saved_jobs(db_path, actor=actor, target_user_id=target_user_id)
    applications = list_job_applications(db_path, actor=actor, target_user_id=target_user_id)
    interviews = list_interview_practice_logs(db_path, actor=actor, target_user_id=target_user_id)
    interview_sessions = list_interview_sessions(db_path, actor=actor, target_user_id=target_user_id)
    coding_subs = list_coding_submissions(db_path, actor=actor, target_user_id=target_user_id)
    notifications = list_user_notifications(db_path, actor=actor, target_user_id=target_user_id)
    coach_chat = list_ai_coach_messages(db_path, actor=actor, target_user_id=target_user_id)

    record_audit_event(
        db_path,
        user_id=actor.id,
        actor_username=actor.username,
        action="privacy_export",
        resource_type="user",
        resource_id=str(target_user_id),
        status="success",
    )

    return {
        "exported_at": utc_now_iso(),
        "user": dict(user_row),
        "privacy_preferences": prefs,
        "career_profile": career_profile,
        "resumes": resumes,
        "extractions": extractions,
        "skill_assessments": assessments,
        "career_recommendations": recommendations,
        "learning_roadmap_items": roadmap_items,
        "readiness_history": readiness,
        "saved_jobs": saved,
        "job_applications": applications,
        "interview_practice_logs": interviews,
        "interview_sessions": interview_sessions,
        "coding_submissions": coding_subs,
        "notifications": notifications,
        "ai_coach_messages": coach_chat,
    }


def _fetch_user_career_profile_on_conn(conn: Any, target_user_id: int) -> dict[str, Any]:
    """Return user's saved career profile on an existing connection (caller verifies authz)."""
    row = conn.execute(
        """
        SELECT user_id, target_category_name, preferred_city, remote_preference,
               experience_level, weekly_study_hours, self_assessed_skills_json,
               career_goal_note, onboarding_completed, onboarding_user_type, updated_at
        FROM user_career_profiles
        WHERE user_id = ?;
        """,
        (target_user_id,),
    ).fetchone()
    if row is None:
        return {
            "user_id": int(target_user_id),
            "target_category_name": None,
            "preferred_city": "Bengaluru",
            "remote_preference": "hybrid",
            "experience_level": "fresher",
            "weekly_study_hours": 10,
            "self_assessed_skills": [],
            "career_goal_note": "",
            "onboarding_completed": False,
            "onboarding_user_type": None,
            "updated_at": None,
        }
    item = dict(row)
    item["onboarding_completed"] = bool(item.get("onboarding_completed"))
    item["self_assessed_skills"] = json.loads(item.pop("self_assessed_skills_json") or "[]")
    return item


def get_user_career_profile(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
) -> dict[str, Any]:
    """Return user's saved career profile and self-assessment (with sensible defaults)."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"career_profile:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_user_career_profile_on_conn(conn, target_user_id)
    finally:
        conn.close()


def upsert_user_career_profile(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    target_category_name: str | None,
    preferred_city: str,
    remote_preference: str,
    experience_level: str,
    weekly_study_hours: int,
    self_assessed_skills: list[str] | tuple[str, ...],
    career_goal_note: str = "",
) -> dict[str, Any]:
    """Validate and save user career preferences and skill self-assessment."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"career_profile:{target_user_id}"
    )
    cleaned_cat = target_category_name.strip() if target_category_name else None
    if cleaned_cat and cleaned_cat not in IT_CATEGORY_NAMES:
        raise ValueError(f"Unsupported IT category: {cleaned_cat}")

    cleaned_city = " ".join(preferred_city.strip().split()) or "Bengaluru"
    if len(cleaned_city) > 80:
        raise ValueError("preferred_city must be at most 80 characters.")

    if remote_preference not in _ALLOWED_REMOTE_PREFS:
        raise ValueError("Invalid remote_preference.")
    if experience_level not in _ALLOWED_EXP_LEVELS:
        raise ValueError("Invalid experience_level.")
    hours = int(weekly_study_hours)
    if hours < 1 or hours > 60:
        raise ValueError("weekly_study_hours must be between 1 and 60.")

    dedup_skills: list[str] = []
    seen_low: set[str] = set()
    for raw_sk in self_assessed_skills:
        clean_sk = " ".join(str(raw_sk).strip().split())[:100]
        if clean_sk and clean_sk.lower() not in seen_low:
            seen_low.add(clean_sk.lower())
            dedup_skills.append(clean_sk)
    if len(dedup_skills) > 60:
        raise ValueError("At most 60 self-assessed skills can be stored.")

    note_clean = " ".join(career_goal_note.strip().split())[:400]
    now_iso = utc_now_iso()

    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        conn.execute(
            """
            INSERT INTO user_career_profiles (
                user_id, target_category_name, preferred_city, remote_preference,
                experience_level, weekly_study_hours, self_assessed_skills_json,
                career_goal_note, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                target_category_name = excluded.target_category_name,
                preferred_city = excluded.preferred_city,
                remote_preference = excluded.remote_preference,
                experience_level = excluded.experience_level,
                weekly_study_hours = excluded.weekly_study_hours,
                self_assessed_skills_json = excluded.self_assessed_skills_json,
                career_goal_note = excluded.career_goal_note,
                updated_at = excluded.updated_at;
            """,
            (
                target_user_id,
                cleaned_cat,
                cleaned_city,
                remote_preference,
                experience_level,
                hours,
                json.dumps(dedup_skills, ensure_ascii=False),
                note_clean,
                now_iso,
            ),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="career_profile_update",
            resource_type="user_career_profiles",
            resource_id=str(target_user_id),
            status="success",
            details={
                "target_category": cleaned_cat,
                "experience_level": experience_level,
                "skills_count": len(dedup_skills),
            },
        )
    return get_user_career_profile(db_path, actor=actor, target_user_id=target_user_id)


_ONBOARDING_USER_TYPE_MAP: dict[str, str] = {
    "College Student": "student",
    "School Student": "student",
    "Working Professional": "mid",
    "Other": "fresher",
}


def complete_user_onboarding(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    full_name: str,
    user_type: str,
) -> dict[str, Any]:
    """Persist short 4-step onboarding name and user type cleanly to user profile."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"career_profile:{target_user_id}"
    )
    clean_name = " ".join(str(full_name).strip().split())
    if not clean_name or len(clean_name) > 120:
        raise ValueError("Please enter a valid full name (1 to 120 characters).")
    clean_type = " ".join(str(user_type).strip().split())
    mapped_exp = _ONBOARDING_USER_TYPE_MAP.get(clean_type)
    if mapped_exp is None:
        raise ValueError("Unsupported onboarding selection.")

    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        conn.execute(
            "UPDATE users SET full_name = ?, updated_at = ? WHERE id = ?;",
            (clean_name, now_iso, target_user_id),
        )
        conn.execute(
            """
            INSERT INTO user_career_profiles (
                user_id, target_category_name, preferred_city, remote_preference,
                experience_level, weekly_study_hours, self_assessed_skills_json,
                career_goal_note, onboarding_completed, onboarding_user_type, updated_at
            ) VALUES (?, NULL, 'Bengaluru', 'hybrid', ?, 10, '[]', '', TRUE, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                experience_level = excluded.experience_level,
                onboarding_completed = TRUE,
                onboarding_user_type = excluded.onboarding_user_type,
                updated_at = excluded.updated_at;
            """,
            (target_user_id, mapped_exp, clean_type, now_iso),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="onboarding_completed",
            resource_type="user_career_profiles",
            resource_id=str(target_user_id),
            status="success",
            details={"onboarding_user_type": clean_type, "experience_level": mapped_exp},
        )
    return get_user_career_profile(db_path, actor=actor, target_user_id=target_user_id)


def _fetch_learning_roadmap_items_on_conn(
    conn: Any,
    target_user_id: int,
    *,
    occupation_id: int | None = None,
) -> list[dict[str, Any]]:
    """Return personalized learning roadmap items on an existing connection (caller verifies authz)."""
    clauses = ["lr.user_id = ?"]
    params: list[Any] = [target_user_id]
    if occupation_id is not None:
        clauses.append("lr.occupation_id = ?")
        params.append(int(occupation_id))
    where_sql = " AND ".join(clauses)

    rows = conn.execute(
        f"""
        SELECT
            lr.id, lr.user_id, lr.occupation_id, lr.resume_id,
            o.title AS occupation_title, c.name AS category_name,
            lr.skill_code, lr.skill_name, lr.skill_type,
            lr.priority_tier, lr.phase_order, lr.estimated_hours,
            lr.guidance_text, lr.status, lr.notes, lr.created_at, lr.updated_at
        FROM learning_roadmap_items lr
        INNER JOIN occupations o ON o.id = lr.occupation_id
        INNER JOIN it_categories c ON c.id = o.category_id
        WHERE {where_sql}
        ORDER BY lr.occupation_id ASC, lr.phase_order ASC,
                 CASE lr.priority_tier WHEN 'essential' THEN 0 ELSE 1 END,
                 lr.skill_name ASC;
        """,  # noqa: S608 - static SQL predicates with parameterized bindings
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def list_learning_roadmap_items(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    occupation_id: int | None = None,
) -> list[dict[str, Any]]:
    """Return personalized learning roadmap items joined with occupation title & category."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"roadmap:user:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_learning_roadmap_items_on_conn(
            conn, target_user_id, occupation_id=occupation_id
        )
    finally:
        conn.close()


def save_learning_roadmap_items(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    occupation_id: int,
    resume_id: int | None,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Persist personalized roadmap items for an occupation while preserving tracked progress."""
    require_owner_or_admin(
        actor,
        target_user_id,
        db_path=db_path,
        resource=f"roadmap_save:{target_user_id}:{occupation_id}",
    )
    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        existing_rows = conn.execute(
            """
            SELECT skill_name, status, notes, created_at
            FROM learning_roadmap_items
            WHERE user_id = ? AND occupation_id = ?;
            """,
            (target_user_id, int(occupation_id)),
        ).fetchall()
        preserved = {
            str(r["skill_name"]).casefold(): {
                "status": str(r["status"]),
                "notes": str(r["notes"]),
                "created_at": str(r["created_at"]),
            }
            for r in existing_rows
        }

        conn.execute(
            "DELETE FROM learning_roadmap_items WHERE user_id = ? AND occupation_id = ?;",
            (target_user_id, int(occupation_id)),
        )

        if items:
            conn.executemany(
                """
                INSERT INTO learning_roadmap_items (
                    user_id, occupation_id, resume_id, skill_code, skill_name,
                    skill_type, priority_tier, phase_order, estimated_hours,
                    guidance_text, status, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                [
                    (
                        target_user_id,
                        int(occupation_id),
                        resume_id,
                        item.get("skill_code"),
                        str(item["skill_name"]),
                        str(item.get("skill_type") or "knowledge"),
                        str(item["priority_tier"]),
                        int(item.get("phase_order") or 1),
                        int(item.get("estimated_hours") or 8),
                        str(item["guidance_text"]),
                        preserved.get(str(item["skill_name"]).casefold(), {}).get(
                            "status", str(item.get("status") or "not_started")
                        ),
                        preserved.get(str(item["skill_name"]).casefold(), {}).get(
                            "notes", str(item.get("notes") or "")
                        ),
                        preserved.get(str(item["skill_name"]).casefold(), {}).get(
                            "created_at", now_iso
                        ),
                        now_iso,
                    )
                    for item in items
                ],
            )

        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="roadmap_generate",
            resource_type="learning_roadmap",
            resource_id=f"{target_user_id}:{occupation_id}",
            status="success",
            details={"items_count": len(items)},
        )

    return list_learning_roadmap_items(
        db_path,
        actor=actor,
        target_user_id=target_user_id,
        occupation_id=occupation_id,
    )


def update_roadmap_item_progress(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    item_id: int,
    status: str,
    notes: str | None = None,
) -> dict[str, Any]:
    """Update status and optional study notes on one roadmap item (IDOR-guarded)."""
    if status not in _ALLOWED_ROADMAP_STATUS:
        raise ValueError(f"Unsupported roadmap status: {status}")

    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        owner_row = conn.execute(
            "SELECT user_id, occupation_id, notes FROM learning_roadmap_items WHERE id = ?;",
            (int(item_id),),
        ).fetchone()
    finally:
        conn.close()

    if owner_row is None:
        raise KeyError(f"Learning roadmap item {item_id} not found.")

    owner_id = int(owner_row["user_id"])
    require_owner_or_admin(actor, owner_id, db_path=db_path, resource=f"roadmap_item:{item_id}")

    cleaned_notes = (
        " ".join(notes.strip().split())[:400]
        if notes is not None
        else str(owner_row["notes"] or "")
    )
    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as tx_conn:
        tx_conn.execute(
            """
            UPDATE learning_roadmap_items
            SET status = ?, notes = ?, updated_at = ?
            WHERE id = ?;
            """,
            (status, cleaned_notes, now_iso, int(item_id)),
        )
        record_audit_event(
            tx_conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="roadmap_progress_update",
            resource_type="learning_roadmap_item",
            resource_id=str(item_id),
            status="success",
            details={"status": status},
        )

    items = list_learning_roadmap_items(
        db_path,
        actor=actor,
        target_user_id=owner_id,
        occupation_id=int(owner_row["occupation_id"]),
    )
    return next(item for item in items if int(item["id"]) == int(item_id))


def delete_learning_roadmap(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    occupation_id: int,
) -> int:
    """Remove persisted roadmap items for one target occupation cleanly."""
    require_owner_or_admin(
        actor,
        target_user_id,
        db_path=db_path,
        resource=f"roadmap_delete:{target_user_id}:{occupation_id}",
    )
    with transaction(db_path, context=_actor_ctx(actor)) as tx_conn:
        cur = tx_conn.execute(
            "DELETE FROM learning_roadmap_items WHERE user_id = ? AND occupation_id = ?;",
            (target_user_id, int(occupation_id)),
        )
        removed = int(cur.rowcount)
        record_audit_event(
            tx_conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="roadmap_delete",
            resource_type="learning_roadmap",
            resource_id=f"{target_user_id}:{occupation_id}",
            status="success",
            details={"deleted_items": removed},
        )
    return removed


def delete_user_account(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    uploads_dir: Path | None = None,
) -> bool:
    """Delete a user account and all personal records/files while preserving audit logs."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"account_delete:{target_user_id}"
    )

    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        user_row = conn.execute(
            "SELECT username FROM users WHERE id = ?;", (target_user_id,)
        ).fetchone()
        if user_row is None:
            return False
        target_username = str(user_row["username"])
        files: list[tuple[str, str | None, str | None]] = [
            (
                str(r["stored_filename"]),
                str(r["storage_bucket"]) if r["storage_bucket"] is not None else None,
                str(r["storage_object_key"]) if r["storage_object_key"] is not None else None,
            )
            for r in conn.execute(
                """
                SELECT stored_filename, storage_bucket, storage_object_key
                FROM resumes
                WHERE user_id = ?;
                """,
                (target_user_id,),
            ).fetchall()
        ]
    finally:
        conn.close()

    with transaction(db_path, context=_actor_ctx(actor)) as tx_conn:
        tx_conn.execute("DELETE FROM users WHERE id = ?;", (target_user_id,))
        record_audit_event(
            tx_conn,
            user_id=None if actor.id == target_user_id else actor.id,
            actor_username=actor.username,
            action="account_delete",
            resource_type="user",
            resource_id=str(target_user_id),
            status="success",
            details={
                "deleted_username": target_username,
                "files_removed": len(files),
                "storage_object_keys": [k or s for s, _b, k in files],
            },
        )

    _delete_storage_blobs_with_tracking(
        db_path,
        actor=actor,
        targets=files,
        uploads_dir=uploads_dir,
        user_deleted=(actor.id == target_user_id),
    )
    return True


def update_resume_extracted_skills(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    resume_id: int,
    confirmed_skills: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Persist user-confirmed or edited resume skills on the latest extraction row."""
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        row = conn.execute(
            """
            SELECT re.id, re.user_id
            FROM resume_extractions re
            WHERE re.resume_id = ?
            ORDER BY re.id DESC
            LIMIT 1;
            """,
            (int(resume_id),),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return None

    owner_id = int(row["user_id"])
    require_owner_or_admin(actor, owner_id, db_path=db_path, resource=f"extraction:{resume_id}")

    cleaned_payload: list[dict[str, Any]] = []
    seen_low: set[str] = set()
    for item in confirmed_skills[:80]:
        canon = " ".join(str(item.get("canonical_label") or "").strip().split())[:120]
        if not canon or canon.casefold() in seen_low:
            continue
        seen_low.add(canon.casefold())
        slug = "".join(ch if ch.isalnum() else "_" for ch in canon.casefold()).strip("_")[:40]
        raw_code = str(item.get("skill_code") or "").strip() or f"user:{slug or 'skill'}"
        raw_type = str(item.get("skill_type") or "").strip()
        if raw_type not in {"skill", "knowledge", "tool_tech"}:
            raw_type = "skill"
        cleaned_payload.append(
            {
                "skill_code": raw_code[:80],
                "canonical_label": canon,
                "display_name": " ".join(str(item.get("display_name") or canon).strip().split())[
                    :120
                ],
                "skill_type": raw_type,
                "match_type": str(item.get("match_type") or "user_confirmed"),
                "confidence": str(item.get("confidence") or "high"),
                "section": str(item.get("section") or "user_review"),
                "matched_terms": list(item.get("matched_terms") or [canon])[:5],
                "evidence_snippet": str(item.get("evidence_snippet") or "Confirmed by user review")[
                    :180
                ],
            }
        )

    with transaction(db_path, context=_actor_ctx(actor)) as tx_conn:
        tx_conn.execute(
            "UPDATE resume_extractions SET extracted_skills_json = ? WHERE id = ?;",
            (json.dumps(cleaned_payload, ensure_ascii=False), int(row["id"])),
        )
        record_audit_event(
            tx_conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="resume_skills_confirm",
            resource_type="resume_extractions",
            resource_id=str(resume_id),
            status="success",
            details={"skills_count": len(cleaned_payload)},
        )

    return get_resume_extraction(db_path, actor=actor, resume_id=resume_id)


def save_skill_assessment(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    category_name: str,
    responses: dict[str, int],
    average_score: float,
    strengths: list[str] | tuple[str, ...],
    improvement_areas: list[str] | tuple[str, ...],
    assessed_skills: list[str] | tuple[str, ...],
    disclaimer_note: str,
) -> dict[str, Any]:
    """Persist one completed structured skill self-assessment (IDOR-guarded)."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"assessment:{target_user_id}"
    )
    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as tx_conn:
        row = tx_conn.execute(
            """
            INSERT INTO skill_assessments (
                user_id, category_name, responses_json, average_score,
                strengths_json, improvement_areas_json, assessed_skills_json,
                disclaimer_note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id;
            """,
            (
                target_user_id,
                category_name,
                json.dumps(responses, ensure_ascii=False),
                float(average_score),
                json.dumps(list(strengths), ensure_ascii=False),
                json.dumps(list(improvement_areas), ensure_ascii=False),
                json.dumps(list(assessed_skills), ensure_ascii=False),
                disclaimer_note,
                now_iso,
            ),
        ).fetchone()
        assert row is not None
        new_id = int(row["id"])
        record_audit_event(
            tx_conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="skill_assessment_submit",
            resource_type="skill_assessments",
            resource_id=str(new_id),
            status="success",
            details={"category": category_name, "average_score": float(average_score)},
        )

    return list_skill_assessments(db_path, actor=actor, target_user_id=target_user_id)[0]


def _fetch_skill_assessments_on_conn(
    conn: Any,
    target_user_id: int,
    *,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Return user's skill self-assessment history on an existing connection (caller verifies authz)."""
    rows = conn.execute(
        """
        SELECT id, user_id, category_name, responses_json, average_score,
               strengths_json, improvement_areas_json, assessed_skills_json,
               disclaimer_note, created_at
        FROM skill_assessments
        WHERE user_id = ?
        ORDER BY id DESC
        LIMIT ?;
        """,
        (target_user_id, max(1, min(int(limit), 100))),
    ).fetchall()
    results: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["responses"] = json.loads(item.pop("responses_json") or "{}")
        item["strengths"] = json.loads(item.pop("strengths_json") or "[]")
        item["improvement_areas"] = json.loads(item.pop("improvement_areas_json") or "[]")
        item["assessed_skills"] = json.loads(item.pop("assessed_skills_json") or "[]")
        results.append(item)
    return results


def list_skill_assessments(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Return a user's persisted skill self-assessment history (most recent first)."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"assessment:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_skill_assessments_on_conn(conn, target_user_id, limit=limit)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Admin-Only Telemetry & User Management Repositories (RBAC-Guarded)
# ---------------------------------------------------------------------------


def get_admin_system_stats(db_path: DbTarget, *, actor: AuthenticatedUser) -> dict[str, Any]:
    """Return system-wide telemetry for Module 10 Administrator Dashboard."""
    require_admin(actor, db_path=db_path, resource="admin_stats")
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        total_users = conn.execute("SELECT COUNT(*) FROM users;").fetchone()[0]
        active_users = conn.execute("SELECT COUNT(*) FROM users WHERE is_active = TRUE;").fetchone()[0]
        admin_users = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin';").fetchone()[0]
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
        vacancies_count = conn.execute(
            "SELECT COUNT(*) FROM job_vacancies WHERE is_active = TRUE;"
        ).fetchone()[0]
        api_calls = conn.execute("SELECT COUNT(*) FROM api_usage_log;").fetchone()[0]
        api_errors = conn.execute(
            "SELECT COUNT(*) FROM api_usage_log WHERE success = FALSE;"
        ).fetchone()[0]
        denied_events = conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE status = 'denied';"
        ).fetchone()[0]
        latest_backup = conn.execute(
            "SELECT backup_filename, created_at FROM backup_history ORDER BY id DESC LIMIT 1;"
        ).fetchone()

        return {
            "total_users": int(total_users),
            "active_users": int(active_users),
            "admin_users": int(admin_users),
            "resumes_count": int(resumes_count),
            "recommendations_count": int(recs_count),
            "active_occupations_count": int(active_occs),
            "active_skills_count": int(active_skills),
            "active_vacancies_count": int(vacancies_count),
            "api_calls_total": int(api_calls),
            "api_errors_total": int(api_errors),
            "audit_denied_total": int(denied_events),
            "latest_backup": dict(latest_backup) if latest_backup else None,
        }
    finally:
        conn.close()


def list_users_admin(db_path: DbTarget, *, actor: AuthenticatedUser) -> list[dict[str, Any]]:
    """List all users for admin management without exposing password hashes."""
    require_admin(actor, db_path=db_path, resource="admin_user_list")
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        rows = conn.execute(
            """
            SELECT id, username, email, full_name, role, is_active, approval_status,
                   approval_note, approved_at, mfa_enabled,
                   failed_login_attempts, locked_until, created_at, last_login_at
            FROM users
            ORDER BY id ASC;
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def set_user_active_status(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    is_active: bool,
) -> None:
    """Enable or deactivate a user account (guards last active admin & syncs approval_status)."""
    require_admin(actor, db_path=db_path, resource=f"admin_user_status:{target_user_id}")
    if actor.id == target_user_id and not is_active:
        raise ValueError("Administrators cannot deactivate their own active account.")

    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        target = conn.execute(
            "SELECT role, is_active, approval_status FROM users WHERE id = ?;",
            (target_user_id,),
        ).fetchone()
        if target is None:
            raise KeyError(f"User {target_user_id} not found.")
        if str(target["role"]) == "admin" and not is_active:
            active_admins = conn.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_active = TRUE "
                "AND approval_status = 'approved';"
            ).fetchone()[0]
            if int(active_admins) <= 1 and bool(target["is_active"]):
                raise ValueError("Cannot suspend or remove the last active administrator.")

        prev_status = str(target["approval_status"] or "approved")
        new_status = "approved" if is_active else "suspended"
        conn.execute(
            """
            UPDATE users
            SET is_active = ?, approval_status = ?, approved_by_user_id = ?,
                approved_at = ?, updated_at = ?
            WHERE id = ?;
            """,
            (bool(is_active), new_status, actor.id, now_iso, now_iso, target_user_id),
        )
        conn.execute(
            """
            INSERT INTO user_approval_history (
                target_user_id, actor_user_id, actor_username,
                previous_status, new_status, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (
                target_user_id,
                actor.id,
                actor.username,
                prev_status,
                new_status,
                "Status updated by administrator",
                now_iso,
            ),
        )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="user_status_change",
            resource_type="user",
            resource_id=str(target_user_id),
            status="success",
            details={"is_active": is_active, "approval_status": new_status},
        )


# ---------------------------------------------------------------------------
# Phase 6 Workspace Repositories: Readiness, Saved/Tracked Jobs, Interview,
# Notifications, Activity Feed & AI Career Coach History (IDOR-Guarded)
# ---------------------------------------------------------------------------


def save_readiness_snapshot(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    resume_id: int | None,
    occupation_id: int | None,
    readiness_score: float,
    required_cov: float,
    optional_cov: float,
    project_score: float,
    experience_score: float,
    completeness_score: float,
    explanation: dict[str, Any],
) -> dict[str, Any]:
    """Persist one Career Readiness Score snapshot cleanly."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"readiness:{target_user_id}"
    )
    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        conn.execute(
            """
            INSERT INTO readiness_history (
                user_id, resume_id, occupation_id, readiness_score,
                required_cov, optional_cov, project_score, experience_score,
                completeness_score, explanation_json, computed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                target_user_id,
                resume_id,
                occupation_id,
                round(float(readiness_score), 2),
                round(float(required_cov), 4),
                round(float(optional_cov), 4),
                round(float(project_score), 4),
                round(float(experience_score), 4),
                round(float(completeness_score), 4),
                json.dumps(explanation, ensure_ascii=False),
                now_iso,
            ),
        )
    return list_readiness_history(db_path, actor=actor, target_user_id=target_user_id, limit=1)[0]


def _fetch_readiness_history_on_conn(
    conn: Any,
    target_user_id: int,
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """List user's historical Career Readiness snapshots on an existing connection (caller verifies authz)."""
    rows = conn.execute(
        """
        SELECT id, user_id, resume_id, occupation_id, readiness_score,
               required_cov, optional_cov, project_score, experience_score,
               completeness_score, explanation_json, computed_at
        FROM readiness_history
        WHERE user_id = ?
        ORDER BY id DESC
        LIMIT ?;
        """,
        (target_user_id, max(1, min(int(limit), 100))),
    ).fetchall()
    results: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["explanation"] = json.loads(item.pop("explanation_json") or "{}")
        results.append(item)
    return results


def list_readiness_history(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """List user's historical Career Readiness snapshots."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"readiness:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_readiness_history_on_conn(conn, target_user_id, limit=limit)
    finally:
        conn.close()


def save_user_job(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    provider_name: str,
    external_job_id: str,
    dedup_hash: str,
    title: str,
    company_name: str,
    location_raw: str,
    is_remote: bool,
    category_tag: str | None,
    redirect_url: str,
    salary_text: str,
    skill_match_pct: float,
) -> dict[str, Any]:
    """Save a verified external job vacancy for a user and ensure a Saved tracker row."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"saved_job:{target_user_id}"
    )
    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        conn.execute(
            """
            INSERT INTO saved_jobs (
                user_id, provider_name, external_job_id, dedup_hash, title,
                company_name, location_raw, is_remote, category_tag, redirect_url,
                salary_text, skill_match_pct, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, dedup_hash) DO UPDATE SET
                skill_match_pct = excluded.skill_match_pct,
                salary_text = excluded.salary_text;
            """,
            (
                target_user_id,
                provider_name,
                external_job_id,
                dedup_hash,
                title[:200],
                company_name[:160],
                location_raw[:160],
                bool(is_remote),
                category_tag,
                redirect_url,
                salary_text[:120],
                round(float(skill_match_pct), 1),
                now_iso,
            ),
        )
        saved_row = conn.execute(
            "SELECT id FROM saved_jobs WHERE user_id = ? AND dedup_hash = ?;",
            (target_user_id, dedup_hash),
        ).fetchone()
        saved_id = int(saved_row["id"]) if saved_row else None

        existing_app = conn.execute(
            "SELECT id FROM job_applications WHERE user_id = ? AND saved_job_id = ?;",
            (target_user_id, saved_id),
        ).fetchone()
        if existing_app is None:
            conn.execute(
                """
                INSERT INTO job_applications (
                    user_id, saved_job_id, job_title, company_name, location_raw,
                    source_name, redirect_url, status, notes, applied_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Saved', '', NULL, ?);
                """,
                (
                    target_user_id,
                    saved_id,
                    title[:200],
                    company_name[:160],
                    location_raw[:160],
                    provider_name,
                    redirect_url,
                    now_iso,
                ),
            )
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="job_saved",
            resource_type="saved_jobs",
            resource_id=str(saved_id),
            status="success",
            details={"title": title[:80], "provider": provider_name},
        )
    return list_saved_jobs(db_path, actor=actor, target_user_id=target_user_id)[0]


def _fetch_saved_jobs_on_conn(conn: Any, target_user_id: int) -> list[dict[str, Any]]:
    """Return all saved verified jobs for a user on an existing connection (caller verifies authz)."""
    rows = conn.execute(
        "SELECT * FROM saved_jobs WHERE user_id = ? ORDER BY id DESC;",
        (target_user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_saved_jobs(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
) -> list[dict[str, Any]]:
    """Return all saved verified jobs for a user."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"saved_job:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_saved_jobs_on_conn(conn, target_user_id)
    finally:
        conn.close()


def remove_saved_job(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    saved_job_id: int,
) -> bool:
    """Delete one saved job enforcing strict ownership."""
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        row = conn.execute(
            "SELECT user_id FROM saved_jobs WHERE id = ?;", (int(saved_job_id),)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return False
    require_owner_or_admin(
        actor, int(row["user_id"]), db_path=db_path, resource=f"saved_job:{saved_job_id}"
    )
    with transaction(db_path, context=_actor_ctx(actor)) as tx_conn:
        cur = tx_conn.execute("DELETE FROM saved_jobs WHERE id = ?;", (int(saved_job_id),))
        return cur.rowcount > 0


def _fetch_job_applications_on_conn(
    conn: Any,
    target_user_id: int,
) -> list[dict[str, Any]]:
    """Return user's tracked job applications on an existing connection (caller verifies authz)."""
    rows = conn.execute(
        "SELECT * FROM job_applications WHERE user_id = ? ORDER BY updated_at DESC, id DESC;",
        (target_user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_job_applications(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
) -> list[dict[str, Any]]:
    """Return user's tracked job applications ordered by latest update."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"application:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_job_applications_on_conn(conn, target_user_id)
    finally:
        conn.close()


def update_job_application_status(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    application_id: int,
    status: str,
    notes: str = "",
) -> dict[str, Any]:
    """Update status and notes on a tracked application (IDOR-guarded)."""
    if status not in _ALLOWED_APPLICATION_STATUS:
        raise ValueError(f"Unsupported application status: {status}")

    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        row = conn.execute(
            "SELECT user_id, applied_at FROM job_applications WHERE id = ?;",
            (int(application_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise KeyError(f"Application {application_id} not found.")
    owner_id = int(row["user_id"])
    require_owner_or_admin(
        actor, owner_id, db_path=db_path, resource=f"application:{application_id}"
    )

    now_iso = utc_now_iso()
    applied_at = row["applied_at"] or (now_iso if status == "Applied" else None)
    notes_clean = " ".join(notes.strip().split())[:400]
    with transaction(db_path, context=_actor_ctx(actor)) as tx_conn:
        tx_conn.execute(
            """
            UPDATE job_applications
            SET status = ?, notes = ?, applied_at = ?, updated_at = ?
            WHERE id = ?;
            """,
            (status, notes_clean, applied_at, now_iso, int(application_id)),
        )
        record_audit_event(
            tx_conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="application_status_update",
            resource_type="job_applications",
            resource_id=str(application_id),
            status="success",
            details={"status": status},
        )
    apps = list_job_applications(db_path, actor=actor, target_user_id=owner_id)
    return next(a for a in apps if int(a["id"]) == int(application_id))


def log_interview_practice(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    occupation_id: int | None,
    role_title: str,
    question_type: str,
    question_text: str,
    confidence_rating: int = 3,
    user_notes: str = "",
) -> dict[str, Any]:
    """Record a completed interview prep practice question."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"interview:{target_user_id}"
    )
    if question_type not in _ALLOWED_INTERVIEW_TYPES:
        raise ValueError(f"Unsupported interview question_type: {question_type}")
    rating = max(1, min(int(confidence_rating), 5))
    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        row = conn.execute(
            """
            INSERT INTO interview_practice_logs (
                user_id, occupation_id, role_title, question_type, question_text,
                completed, confidence_rating, user_notes, practiced_at
            ) VALUES (?, ?, ?, ?, ?, TRUE, ?, ?, ?)
            RETURNING id;
            """,
            (
                target_user_id,
                occupation_id,
                role_title[:160],
                question_type,
                question_text[:500],
                rating,
                " ".join(user_notes.strip().split())[:400],
                now_iso,
            ),
        ).fetchone()
        assert row is not None
        log_id = int(row["id"])
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="interview_practice",
            resource_type="interview_practice_logs",
            resource_id=str(log_id),
            status="success",
            details={"role_title": role_title[:80], "question_type": question_type},
        )
    return list_interview_practice_logs(db_path, actor=actor, target_user_id=target_user_id)[0]


def _fetch_interview_practice_logs_on_conn(
    conn: Any,
    target_user_id: int,
    *,
    limit: int = 50,
    ascending: bool = False,
) -> list[dict[str, Any]]:
    """Fetch user's interview practice logs on an existing connection (caller verifies authz)."""
    if ascending:
        rows = conn.execute(
            "SELECT * FROM interview_practice_logs WHERE user_id = ? ORDER BY id ASC;",
            (target_user_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    rows = conn.execute(
        """
        SELECT * FROM interview_practice_logs
        WHERE user_id = ?
        ORDER BY id DESC
        LIMIT ?;
        """,
        (target_user_id, max(1, min(int(limit), 200))),
    ).fetchall()
    return [dict(r) for r in rows]


def list_interview_practice_logs(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List user's interview practice logs."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"interview:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_interview_practice_logs_on_conn(conn, target_user_id, limit=limit)
    finally:
        conn.close()


def sync_user_notifications(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    notifications: list[dict[str, str]],
) -> list[dict[str, Any]]:
    """Idempotently upsert actionable workspace notifications while preserving read state."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"notifications:{target_user_id}"
    )
    now_iso = utc_now_iso()
    active_keys = [n["notif_key"] for n in notifications if n.get("notif_key")]
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        for n in notifications:
            sev = (
                n.get("severity") if n.get("severity") in {"info", "warning", "success"} else "info"
            )
            conn.execute(
                """
                INSERT INTO user_notifications (
                    user_id, notif_key, title, message, severity,
                    target_url_path, is_read, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, FALSE, ?)
                ON CONFLICT(user_id, notif_key) DO UPDATE SET
                    title = excluded.title,
                    message = excluded.message,
                    severity = excluded.severity,
                    target_url_path = excluded.target_url_path;
                """,
                (
                    target_user_id,
                    n["notif_key"],
                    n["title"][:120],
                    n["message"][:320],
                    sev,
                    n.get("target_url_path", ""),
                    now_iso,
                ),
            )
        existing_keys = {
            row["notif_key"]
            for row in conn.execute(
                "SELECT notif_key FROM user_notifications WHERE user_id = ?;",
                (target_user_id,),
            ).fetchall()
        }
        stale_keys = [key for key in existing_keys if key not in active_keys]
        for stale_key in stale_keys:
            conn.execute(
                "DELETE FROM user_notifications WHERE user_id = ? AND notif_key = ?;",
                (target_user_id, stale_key),
            )
    return list_user_notifications(db_path, actor=actor, target_user_id=target_user_id)


def _fetch_user_notifications_on_conn(conn: Any, target_user_id: int) -> list[dict[str, Any]]:
    """Return persisted notifications (unread first) on an existing connection (caller verifies authz)."""
    rows = conn.execute(
        """
        SELECT * FROM user_notifications
        WHERE user_id = ?
        ORDER BY is_read ASC, id DESC;
        """,
        (target_user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_user_notifications(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
) -> list[dict[str, Any]]:
    """Return persisted notifications for a user (unread first)."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"notifications:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_user_notifications_on_conn(conn, target_user_id)
    finally:
        conn.close()


def mark_notification_read(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    notification_id: int,
    is_read: bool = True,
) -> bool:
    """Toggle read state on one user notification (IDOR-guarded)."""
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        row = conn.execute(
            "SELECT user_id FROM user_notifications WHERE id = ?;", (int(notification_id),)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return False
    require_owner_or_admin(
        actor, int(row["user_id"]), db_path=db_path, resource=f"notifications:{notification_id}"
    )
    with transaction(db_path, context=_actor_ctx(actor)) as tx_conn:
        cur = tx_conn.execute(
            "UPDATE user_notifications SET is_read = ? WHERE id = ?;",
            (bool(is_read), int(notification_id)),
        )
        return cur.rowcount > 0


def _derive_conversation_title(message_text: str) -> str:
    """Derive a concise, readable conversation title from the first user message."""
    lines = [" ".join(ln.split()) for ln in (message_text or "").splitlines()]
    first_line = next((ln for ln in lines if ln), "")
    if not first_line:
        return "Career Coaching Session"
    if len(first_line) <= 55:
        return first_line
    clipped = first_line[:52].rsplit(" ", 1)[0].strip() or first_line[:52].strip()
    return f"{clipped}..."


def append_ai_coach_message(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    role: str,
    provider_name: str,
    message_text: str,
    used_context: dict[str, Any] | None = None,
    visual_payload: dict[str, Any] | None = None,
    conversation_id: str = "default",
    conversation_title: str | None = None,
) -> dict[str, Any]:
    """Append a user or assistant turn to persisted AI Career Coach history."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"coach:{target_user_id}"
    )
    if role not in {"user", "assistant"}:
        raise ValueError("Invalid chat role.")
    now_iso = utc_now_iso()
    conv_id = (" ".join(conversation_id.strip().split())[:64]) or "default"
    clean_msg = message_text.strip()[:8000]
    title_val = " ".join((conversation_title or "").strip().split())[:90]
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        if not title_val:
            existing_row = conn.execute(
                """
                SELECT conversation_title FROM ai_coach_messages
                WHERE user_id = ? AND conversation_id = ?
                ORDER BY id ASC LIMIT 1;
                """,
                (target_user_id, conv_id),
            ).fetchone()
            if existing_row and str(existing_row["conversation_title"] or "").strip():
                title_val = str(existing_row["conversation_title"])
            else:
                title_val = _derive_conversation_title(clean_msg)
        row = conn.execute(
            """
            INSERT INTO ai_coach_messages (
                user_id, conversation_id, conversation_title,
                role, provider_name, message_text, used_context_json,
                visual_payload_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id;
            """,
            (
                target_user_id,
                conv_id,
                title_val or "Career Coaching Session",
                role,
                provider_name[:60],
                clean_msg,
                json.dumps(used_context or {}, ensure_ascii=False),
                json.dumps(visual_payload or {}, ensure_ascii=False)[:64000],
                now_iso,
                now_iso,
            ),
        ).fetchone()
        assert row is not None
        mid = int(row["id"])
        conn.execute(
            """
            UPDATE ai_coach_messages
            SET updated_at = ?
            WHERE user_id = ? AND conversation_id = ?;
            """,
            (now_iso, target_user_id, conv_id),
        )
    return next(
        m
        for m in list_ai_coach_messages(
            db_path, actor=actor, target_user_id=target_user_id, conversation_id=conv_id
        )
        if int(m["id"]) == mid
    )


def _fetch_ai_coach_messages_on_conn(
    conn: Any,
    target_user_id: int,
    *,
    limit: int = 100,
    conversation_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return user's AI Career Coach messages on an existing connection (caller verifies authz)."""
    if conversation_id is not None:
        conv_clean = (" ".join(conversation_id.strip().split())[:64]) or "default"
        rows = conn.execute(
            """
            SELECT * FROM ai_coach_messages
            WHERE user_id = ? AND conversation_id = ?
            ORDER BY id ASC
            LIMIT ?;
            """,
            (target_user_id, conv_clean, max(1, min(int(limit), 200))),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM ai_coach_messages
            WHERE user_id = ?
            ORDER BY id ASC
            LIMIT ?;
            """,
            (target_user_id, max(1, min(int(limit), 200))),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["used_context"] = json.loads(item.pop("used_context_json") or "{}")
        raw_visual = item.pop("visual_payload_json", "{}") or "{}"
        try:
            parsed_visual = json.loads(raw_visual)
            item["visual_payload"] = parsed_visual if isinstance(parsed_visual, dict) else {}
        except Exception:
            item["visual_payload"] = {}
        out.append(item)
    return out


def list_ai_coach_messages(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    limit: int = 100,
    conversation_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return user's AI Career Coach conversation history in chronological order."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"coach:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_ai_coach_messages_on_conn(
            conn, target_user_id, limit=limit, conversation_id=conversation_id
        )
    finally:
        conn.close()


def _fetch_ai_coach_conversations_on_conn(
    conn: Any,
    target_user_id: int,
    *,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """Return distinct AI Coach conversations on an existing connection (caller verifies authz)."""
    last_updated_expr = (
        "MAX(COALESCE(updated_at, created_at))"
        if is_postgres_connection(conn)
        else "MAX(COALESCE(NULLIF(updated_at, ''), created_at))"
    )
    rows = conn.execute(
        f"""
        SELECT conversation_id,
               MAX(conversation_title) AS title,
               COUNT(*) AS message_count,
               MIN(created_at) AS created_at,
               {last_updated_expr} AS last_updated_at
        FROM ai_coach_messages
        WHERE user_id = ?
        GROUP BY conversation_id
        ORDER BY last_updated_at DESC, MAX(id) DESC
        LIMIT ?;
        """,  # noqa: S608 - static dialect expression
        (target_user_id, max(1, min(int(limit), 100))),
    ).fetchall()
    return [dict(r) for r in rows]


def list_ai_coach_conversations(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """Return distinct AI Coach conversations for a user ordered newest first."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"coach:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_ai_coach_conversations_on_conn(conn, target_user_id, limit=limit)
    finally:
        conn.close()


def rename_ai_coach_conversation(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    conversation_id: str,
    new_title: str,
) -> int:
    """Rename a user's persisted AI Career Coach conversation."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"coach:{target_user_id}"
    )
    clean_title = " ".join(new_title.strip().split())[:90]
    if not clean_title:
        raise ValueError("Conversation title cannot be empty.")
    conv_clean = (" ".join(conversation_id.strip().split())[:64]) or "default"
    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        cur = conn.execute(
            """
            UPDATE ai_coach_messages
            SET conversation_title = ?, updated_at = ?
            WHERE user_id = ? AND conversation_id = ?;
            """,
            (clean_title, now_iso, target_user_id, conv_clean),
        )
        return int(cur.rowcount)


def update_ai_coach_message_visual_payload(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    message_id: int,
    visual_payload: dict[str, Any],
) -> bool:
    """Persist interactive visual state (e.g. checklist ticks or saved roadmap link)."""
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        row = conn.execute(
            "SELECT user_id FROM ai_coach_messages WHERE id = ?;",
            (int(message_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return False
    owner_id = int(row["user_id"])
    require_owner_or_admin(actor, owner_id, db_path=db_path, resource=f"coach:{owner_id}")
    encoded = json.dumps(visual_payload or {}, ensure_ascii=False)[:64000]
    with transaction(db_path, context=_actor_ctx(actor)) as tx_conn:
        tx_conn.execute(
            "UPDATE ai_coach_messages SET visual_payload_json = ? WHERE id = ? AND user_id = ?;",
            (encoded, int(message_id), owner_id),
        )
    return True


def delete_ai_coach_messages_after(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    conversation_id: str,
    min_message_id_inclusive: int,
) -> int:
    """Delete messages at/after a specific ID inside one user's conversation (for regenerate)."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"coach:{target_user_id}"
    )
    conv_clean = (" ".join(conversation_id.strip().split())[:64]) or "default"
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        cur = conn.execute(
            """
            DELETE FROM ai_coach_messages
            WHERE user_id = ? AND conversation_id = ? AND id >= ?;
            """,
            (target_user_id, conv_clean, int(min_message_id_inclusive)),
        )
        return int(cur.rowcount)


def clear_ai_coach_messages(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    conversation_id: str | None = None,
) -> int:
    """Clear a user's persisted AI Career Coach conversation(s)."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"coach:{target_user_id}"
    )
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        if conversation_id is not None:
            conv_clean = (" ".join(conversation_id.strip().split())[:64]) or "default"
            cur = conn.execute(
                "DELETE FROM ai_coach_messages WHERE user_id = ? AND conversation_id = ?;",
                (target_user_id, conv_clean),
            )
        else:
            cur = conn.execute(
                "DELETE FROM ai_coach_messages WHERE user_id = ?;",
                (target_user_id,),
            )
        return int(cur.rowcount)


def list_user_activity(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return recent user-scoped career workspace activities from audit_logs."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"activity:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        rows = conn.execute(
            """
            SELECT id, action, resource_type, resource_id, status, details_json, created_at
            FROM audit_logs
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?;
            """,
            (target_user_id, max(1, min(int(limit), 100))),
        ).fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["details"] = json.loads(d.pop("details_json") or "{}")
            items.append(d)
        return items
    finally:
        conn.close()


def _hydrate_interview_session(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["final_report"] = json.loads(d.pop("final_report_json", "{}") or "{}")
    return d


def _hydrate_interview_turn(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["strengths"] = json.loads(d.pop("strengths_json", "[]") or "[]")
    d["missing_points"] = json.loads(d.pop("missing_points_json", "[]") or "[]")
    d["improvement_tips"] = json.loads(d.pop("improvement_tips_json", "[]") or "[]")
    return d


def create_interview_session(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    occupation_id: int | None,
    role_title: str,
    experience_level: str,
    category: str,
    question_limit_seconds: int = 180,
    total_questions: int = 5,
) -> dict[str, Any]:
    """Create a user-scoped mock interview session cleanly."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"interview_session:{target_user_id}"
    )
    cat_clean = category.strip().lower()
    if cat_clean not in _ALLOWED_INTERVIEW_TYPES:
        raise ValueError(f"Unsupported interview category: {category}")
    exp_clean = " ".join(experience_level.strip().lower().split())[:30] or "fresher"
    limit_sec = max(30, min(int(question_limit_seconds), 1800))
    total_q = max(1, min(int(total_questions), 20))
    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        row = conn.execute(
            """
            INSERT INTO interview_sessions (
                user_id, occupation_id, role_title, experience_level, category,
                status, question_limit_seconds, total_questions, answered_count,
                elapsed_seconds, avg_score, final_report_json, started_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, 0, 0, 0.0, '{}', ?, ?)
            RETURNING id;
            """,
            (
                target_user_id,
                occupation_id,
                role_title[:160],
                exp_clean,
                cat_clean,
                limit_sec,
                total_q,
                now_iso,
                now_iso,
            ),
        ).fetchone()
        assert row is not None
        sid = int(row["id"])
        record_audit_event(
            conn,
            user_id=actor.id,
            actor_username=actor.username,
            action="interview_session_create",
            resource_type="interview_sessions",
            resource_id=str(sid),
            status="success",
            details={"category": cat_clean, "role": role_title[:80]},
        )
    row = get_interview_session(db_path, actor=actor, session_id=sid)
    if row is None:
        raise RuntimeError(f"Failed to reload created interview session {sid}")
    return row


def get_interview_session(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    session_id: int,
) -> dict[str, Any] | None:
    """Fetch a single mock interview session with strict owner-or-admin authorization."""
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        row = conn.execute(
            "SELECT * FROM interview_sessions WHERE id = ?;",
            (int(session_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    require_owner_or_admin(
        actor,
        int(row["user_id"]),
        db_path=db_path,
        resource=f"interview_session:{session_id}",
    )
    return _hydrate_interview_session(row)


def list_interview_sessions(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List mock interview sessions belonging strictly to target_user_id."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"interview_session:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        rows = conn.execute(
            """
            SELECT * FROM interview_sessions
            WHERE user_id = ?
            ORDER BY id ASC;
            """,
            (target_user_id,),
        ).fetchall()
        hydrated = []
        for idx, r in enumerate(rows, start=1):
            d = _hydrate_interview_session(r)
            d["session_number"] = idx
            hydrated.append(d)
        hydrated.reverse()
        return hydrated[: max(1, min(int(limit), 200))]
    finally:
        conn.close()


def update_interview_session_state(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    session_id: int,
    status: str | None = None,
    elapsed_seconds: int | None = None,
    final_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Update status ('active'|'paused'|'completed'|'ended'), elapsed timer, or final report."""
    existing = get_interview_session(db_path, actor=actor, session_id=session_id)
    if existing is None:
        raise ValueError(f"Interview session not found: {session_id}")
    next_status = existing["status"]
    if status is not None:
        st_clean = status.strip().lower()
        if st_clean not in {"active", "paused", "completed", "ended"}:
            raise ValueError(f"Invalid session status: {status}")
        next_status = st_clean
    next_elapsed = (
        max(0, int(elapsed_seconds))
        if elapsed_seconds is not None
        else int(existing["elapsed_seconds"])
    )
    next_report_json = (
        json.dumps(final_report, ensure_ascii=False)
        if final_report is not None
        else json.dumps(existing["final_report"], ensure_ascii=False)
    )
    now_iso = utc_now_iso()
    completed_at = existing.get("completed_at")
    if next_status in {"completed", "ended"} and not completed_at:
        completed_at = now_iso
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        conn.execute(
            """
            UPDATE interview_sessions
            SET status = ?, elapsed_seconds = ?, final_report_json = ?,
                updated_at = ?, completed_at = ?
            WHERE id = ?;
            """,
            (next_status, next_elapsed, next_report_json, now_iso, completed_at, int(session_id)),
        )
    updated = get_interview_session(db_path, actor=actor, session_id=session_id)
    if updated is None:
        raise RuntimeError(f"Failed to reload updated interview session {session_id}")
    return updated


def record_interview_turn(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    session_id: int,
    turn_index: int,
    category: str,
    focus_topic: str,
    difficulty: str,
    question_text: str,
    answer_text: str,
    input_mode: str,
    time_spent_seconds: int,
    timed_out: bool,
    score: float,
    technical_accuracy: float,
    relevance_score: float,
    clarity_score: float,
    strengths: list[str],
    missing_points: list[str],
    suggested_answer: str,
    improvement_tips: list[str],
    evaluation_source: str,
    evaluation_note: str = "",
) -> dict[str, Any]:
    """Persist one mock interview Q&A turn + detailed evaluation and update session aggregates."""
    sess = get_interview_session(db_path, actor=actor, session_id=session_id)
    if sess is None:
        raise ValueError(f"Interview session not found: {session_id}")
    owner_id = int(sess["user_id"])
    mode_clean = "voice" if str(input_mode).lower() == "voice" else "text"
    cat_clean = category.strip().lower()
    if cat_clean not in _ALLOWED_INTERVIEW_TYPES:
        cat_clean = "technical"
    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        turn_row = conn.execute(
            """
            INSERT INTO interview_turns (
                session_id, user_id, turn_index, category, focus_topic, difficulty,
                question_text, answer_text, input_mode, time_spent_seconds, timed_out,
                score, technical_accuracy, relevance_score, clarity_score,
                strengths_json, missing_points_json, suggested_answer,
                improvement_tips_json, evaluation_source, evaluation_note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id;
            """,
            (
                int(session_id),
                owner_id,
                max(1, int(turn_index)),
                cat_clean,
                focus_topic[:100],
                difficulty[:20] or "medium",
                question_text[:1000],
                answer_text[:4000],
                mode_clean,
                max(0, int(time_spent_seconds)),
                bool(timed_out),
                round(max(0.0, min(float(score), 100.0)), 1),
                round(max(0.0, min(float(technical_accuracy), 100.0)), 1),
                round(max(0.0, min(float(relevance_score), 100.0)), 1),
                round(max(0.0, min(float(clarity_score), 100.0)), 1),
                json.dumps(list(strengths)[:6], ensure_ascii=False),
                json.dumps(list(missing_points)[:6], ensure_ascii=False),
                suggested_answer[:2000],
                json.dumps(list(improvement_tips)[:6], ensure_ascii=False),
                evaluation_source[:40],
                evaluation_note[:300],
                now_iso,
            ),
        ).fetchone()
        assert turn_row is not None
        turn_id = int(turn_row["id"])
        agg = conn.execute(
            """
            SELECT COUNT(*) AS cnt, COALESCE(AVG(score), 0.0) AS avg_s,
                   COALESCE(SUM(time_spent_seconds), 0) AS total_sec
            FROM interview_turns
            WHERE session_id = ?;
            """,
            (int(session_id),),
        ).fetchone()
        cnt = int(agg["cnt"]) if agg else 1
        avg_s = round(float(agg["avg_s"]) if agg else float(score), 1)
        total_sec = int(agg["total_sec"]) if agg else max(0, int(time_spent_seconds))
        conn.execute(
            """
            UPDATE interview_sessions
            SET answered_count = ?, avg_score = ?,
                elapsed_seconds = CASE WHEN elapsed_seconds >= ? THEN elapsed_seconds ELSE ? END,
                updated_at = ?
            WHERE id = ?;
            """,
            (cnt, avg_s, total_sec, total_sec, now_iso, int(session_id)),
        )
    turns = list_interview_turns(db_path, actor=actor, session_id=session_id)
    return next(t for t in turns if int(t["id"]) == turn_id)


def list_interview_turns(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    session_id: int,
) -> list[dict[str, Any]]:
    """Return ordered Q&A turns for a specific mock interview session."""
    sess = get_interview_session(db_path, actor=actor, session_id=session_id)
    if sess is None:
        return []
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        rows = conn.execute(
            """
            SELECT * FROM interview_turns
            WHERE session_id = ?
            ORDER BY turn_index ASC, id ASC;
            """,
            (int(session_id),),
        ).fetchall()
        return [_hydrate_interview_turn(r) for r in rows]
    finally:
        conn.close()


def log_coding_submission(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    problem_id: str,
    language: str,
    difficulty: str,
    title: str,
    action_type: str,
    submitted_code: str,
    execution_status: str,
    passed_tests: int,
    total_tests: int,
    error_message: str = "",
    results: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Persist user-scoped coding practice run or submit record."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"coding:{target_user_id}"
    )
    lang_clean = language.strip().lower()
    if lang_clean not in {"python", "java", "sql", "dsa"}:
        raise ValueError(f"Unsupported coding language: {language}")
    diff_clean = difficulty.strip().lower()
    if diff_clean not in {"easy", "medium", "hard"}:
        diff_clean = "medium"
    act_clean = "submit" if action_type.strip().lower() == "submit" else "run"
    st_clean = execution_status.strip().lower()
    if st_clean not in {"passed", "failed", "error", "unavailable"}:
        st_clean = "unavailable"
    now_iso = utc_now_iso()
    with transaction(db_path, context=_actor_ctx(actor)) as conn:
        row = conn.execute(
            """
            INSERT INTO coding_submissions (
                user_id, problem_id, language, difficulty, title, action_type,
                submitted_code, execution_status, passed_tests, total_tests,
                error_message, results_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id;
            """,
            (
                target_user_id,
                problem_id[:80],
                lang_clean,
                diff_clean,
                title[:160],
                act_clean,
                submitted_code[:20000],
                st_clean,
                max(0, int(passed_tests)),
                max(0, int(total_tests)),
                error_message[:1000],
                json.dumps(list(results or [])[:20], ensure_ascii=False),
                now_iso,
            ),
        ).fetchone()
        assert row is not None
        sub_id = int(row["id"])
    subs = list_coding_submissions(db_path, actor=actor, target_user_id=target_user_id)
    return next(s for s in subs if int(s["id"]) == sub_id)


def list_coding_submissions(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List user-scoped coding practice submissions ordered newest first."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"coding:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        rows = conn.execute(
            """
            SELECT * FROM coding_submissions
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?;
            """,
            (target_user_id, max(1, min(int(limit), 200))),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["results"] = json.loads(d.pop("results_json", "[]") or "[]")
            out.append(d)
        return out
    finally:
        conn.close()


def _fetch_interview_performance_summary_on_conn(
    conn: Any,
    target_user_id: int,
    *,
    practice_logs_asc: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute genuine interview performance summary on an existing connection."""
    sess_rows = conn.execute(
        "SELECT * FROM interview_sessions WHERE user_id = ? ORDER BY id ASC;",
        (target_user_id,),
    ).fetchall()
    turn_rows = conn.execute(
        "SELECT * FROM interview_turns WHERE user_id = ? ORDER BY id ASC;",
        (target_user_id,),
    ).fetchall()
    if practice_logs_asc is None:
        practice_logs = _fetch_interview_practice_logs_on_conn(
            conn, target_user_id, ascending=True
        )
    else:
        practice_logs = practice_logs_asc
    code_rows = conn.execute(
        "SELECT * FROM coding_submissions WHERE user_id = ? ORDER BY id ASC;",
        (target_user_id,),
    ).fetchall()

    sessions = []
    for idx, r in enumerate(sess_rows, start=1):
        s_dict = _hydrate_interview_session(r)
        s_dict["session_number"] = idx
        sessions.append(s_dict)
    turns = [_hydrate_interview_turn(r) for r in turn_rows]
    coding_subs = [dict(r) for r in code_rows]

    completed_sessions = sum(
        1
        for s in sessions
        if s["status"] == "completed"
        and int(s["answered_count"] or 0) >= int(s["total_questions"] or 1)
    )
    ended_early_sessions = sum(
        1
        for s in sessions
        if s["status"] == "ended"
        or (
            s["status"] == "completed"
            and int(s["answered_count"] or 0) < int(s["total_questions"] or 1)
        )
    )
    in_progress_sessions = sum(
        1 for s in sessions if s["status"] in {"active", "paused"}
    )
    avg_mock_score = (
        round(sum(float(t["score"]) for t in turns) / len(turns), 1) if turns else 0.0
    )
    avg_confidence = (
        round(sum(float(r["confidence_rating"]) for r in practice_logs) / len(practice_logs), 2)
        if practice_logs
        else 0.0
    )

    cat_buckets: dict[str, dict[str, Any]] = {}
    for t in turns:
        c = str(t["category"] or "technical")
        b = cat_buckets.setdefault(c, {"category": c, "scores": [], "practice_count": 0})
        b["scores"].append(float(t["score"]))
    for pl in practice_logs:
        c = str(pl["question_type"] or "technical")
        b = cat_buckets.setdefault(c, {"category": c, "scores": [], "practice_count": 0})
        b["practice_count"] += 1

    category_performance: list[dict[str, Any]] = []
    for cat_key, bucket in sorted(cat_buckets.items()):
        sc = bucket["scores"]
        category_performance.append(
            {
                "category": cat_key,
                "label": cat_key.replace("_", " ").title(),
                "mock_answers": len(sc),
                "avg_score": round(sum(sc) / len(sc), 1) if sc else None,
                "practice_logs": int(bucket["practice_count"]),
            }
        )

    topic_scores: dict[str, list[float]] = {}
    for t in turns:
        topic = str(t["focus_topic"] or t["category"] or "General").strip()
        topic_scores.setdefault(topic, []).append(float(t["score"]))
    ranked_topics = sorted(
        (
            {"topic": k, "avg_score": round(sum(v) / len(v), 1), "attempts": len(v)}
            for k, v in topic_scores.items()
        ),
        key=lambda row: (-row["avg_score"], -row["attempts"], row["topic"]),
    )
    strongest_topics = [r for r in ranked_topics if r["avg_score"] >= 60.0][:5]
    if not strongest_topics and ranked_topics:
        strongest_topics = ranked_topics[:3]
    weakest_topics = sorted(
        (r for r in ranked_topics if r["avg_score"] < 70.0),
        key=lambda row: (row["avg_score"], -row["attempts"], row["topic"]),
    )[:5]

    score_timeline = [
        {
            "date": str(t["created_at"])[:16].replace("T", " "),
            "turn": idx + 1,
            "score": float(t["score"]),
            "category": str(t["category"]),
            "topic": str(t["focus_topic"] or t["category"]),
        }
        for idx, t in enumerate(turns)
    ]
    confidence_timeline = [
        {
            "date": str(r["practiced_at"])[:16].replace("T", " "),
            "entry": idx + 1,
            "confidence": int(r["confidence_rating"]),
            "type": str(r["question_type"]),
        }
        for idx, r in enumerate(practice_logs)
    ]

    coding_passed = sum(
        1 for c in coding_subs if c["execution_status"] == "passed" and c["action_type"] == "submit"
    )
    return {
        "total_sessions": len(sessions),
        "completed_sessions": completed_sessions,
        "ended_early_sessions": ended_early_sessions,
        "in_progress_sessions": in_progress_sessions,
        "total_mock_answers": len(turns),
        "total_bank_practiced": len(practice_logs),
        "total_questions_practiced": len(turns) + len(practice_logs),
        "avg_mock_score": avg_mock_score,
        "avg_confidence": avg_confidence,
        "category_performance": category_performance,
        "strongest_topics": strongest_topics,
        "weakest_topics": weakest_topics,
        "score_timeline": score_timeline,
        "confidence_timeline": confidence_timeline,
        "coding_attempts": len(coding_subs),
        "coding_passed": coding_passed,
        "recent_sessions": list(reversed(sessions))[:20],
        "recent_coding": list(reversed(coding_subs))[:15],
    }


def compute_interview_performance_summary(
    db_path: Path,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
) -> dict[str, Any]:
    """Compute genuine performance analytics strictly from stored DB interview & coding records."""
    require_owner_or_admin(
        actor, target_user_id, db_path=db_path, resource=f"interview:{target_user_id}"
    )
    conn = get_connection(db_path, read_only=True, context=_actor_ctx(actor))
    try:
        return _fetch_interview_performance_summary_on_conn(conn, target_user_id)
    finally:
        conn.close()


def load_user_workspace_bundle(
    db_path: DbTarget,
    *,
    actor: AuthenticatedUser,
    target_user_id: int,
    include_profile: bool = False,
    include_privacy_prefs: bool = False,
    include_resumes: bool = False,
    include_resume_bundle: bool = False,
    resume_id: int | None = None,
    preferred_resume_id: int | None = None,
    only_successful_resume: bool = False,
    include_resume_text: bool = True,
    include_resume_extraction: bool = True,
    include_resume_recommendations: bool = True,
    include_roadmap_items: bool = False,
    roadmap_occupation_id: int | None = None,
    include_assessments: bool = False,
    assessments_limit: int = 20,
    include_applications: bool = False,
    include_saved_jobs: bool = False,
    include_notifications: bool = False,
    include_readiness_history: bool = False,
    readiness_history_limit: int = 20,
    include_interview_logs: bool = False,
    interview_logs_limit: int = 50,
    include_interview_summary: bool = False,
    include_coach_conversations: bool = False,
    coach_conversations_limit: int = 40,
    include_coach_messages: bool = False,
    coach_conversation_id: str | None = None,
    coach_messages_limit: int = 100,
) -> dict[str, Any]:
    """Load requested user workspace sections in one authorized read-only transaction.

    Security contract:
    - Verifies owner-or-admin authorization for target_user_id before opening any read tx
      or querying child tables; denial runs require_owner_or_admin() in its own write tx.
    - Verifies explicit resume_id ownership inside the same read-only tx; IDOR denial exits
      the read-only tx before logging the audit event via require_owner_or_admin().
    - preferred_resume_id is matched strictly against target_user_id's own resumes list
      (never queried directly), so stale or foreign UI session-state IDs fall back safely.
    - Never performs a second SELECT on resumes when ownership was already verified in the tx
      (extracted_text is fetched only for the single selected resume when requested).
    - Never caches user-specific bundles across users or sessions.
    """
    if not _is_owner_or_admin_authorized(actor, target_user_id):
        require_owner_or_admin(
            actor,
            target_user_id,
            db_path=db_path,
            resource=f"workspace_bundle:{target_user_id}",
        )

    _perf_t0 = time.perf_counter() if current_perf_trace() is not None else None

    result: dict[str, Any] = {
        "profile": None,
        "privacy_prefs": None,
        "resumes": [],
        "selected_resume_id": None,
        "resume_bundle": {
            "exists": False,
            "resume_text": None,
            "extraction": None,
            "recommendations": [],
        },
        "roadmap_items": [],
        "assessments": [],
        "applications": [],
        "saved_jobs": [],
        "notifications": [],
        "readiness_history": [],
        "interview_logs": [],
        "interview_summary": None,
        "coach_conversations": [],
        "coach_messages": [],
        "selected_coach_conversation_id": None,
    }
    denied_resume_owner_id: int | None = None
    eff_logs_limit = max(1, min(int(interview_logs_limit), 200))

    with transaction(db_path, read_only=True, context=_actor_ctx(actor)) as conn:
        if include_profile:
            result["profile"] = _fetch_user_career_profile_on_conn(conn, target_user_id)
        if include_privacy_prefs:
            result["privacy_prefs"] = _fetch_privacy_preferences_on_conn(conn, target_user_id)

        resumes_list: list[dict[str, Any]] = []
        if include_resumes or (include_resume_bundle and resume_id is None):
            resumes_list = _fetch_user_resumes_on_conn(conn, target_user_id)
            if include_resumes:
                result["resumes"] = resumes_list

        if include_resume_bundle:
            selected_rid: int | None = None
            verified_in_resumes = False
            resume_text_val: str | None = None

            if resume_id is not None:
                cand_rid = int(resume_id)
                if any(int(r["id"]) == cand_rid for r in resumes_list):
                    selected_rid = cand_rid
                    verified_in_resumes = True
                else:
                    cols = "user_id, extracted_text" if include_resume_text else "user_id"
                    owner_row = conn.execute(
                        f"SELECT {cols} FROM resumes WHERE id = ?;",  # noqa: S608 - static columns
                        (cand_rid,),
                    ).fetchone()
                    if owner_row is not None:
                        owner_id = int(owner_row["user_id"])
                        if not _is_owner_or_admin_authorized(actor, owner_id):
                            denied_resume_owner_id = owner_id
                        else:
                            selected_rid = cand_rid
                            if include_resume_text:
                                raw_text = owner_row["extracted_text"]
                                resume_text_val = str(raw_text) if raw_text is not None else None
            else:
                candidates = (
                    [r for r in resumes_list if r["extraction_status"] == "success"]
                    if only_successful_resume
                    else resumes_list
                )
                if candidates:
                    cand_ids = [int(r["id"]) for r in candidates]
                    if (
                        preferred_resume_id is not None
                        and not isinstance(preferred_resume_id, bool)
                        and isinstance(preferred_resume_id, int)
                        and preferred_resume_id in cand_ids
                    ):
                        selected_rid = preferred_resume_id
                    else:
                        selected_rid = cand_ids[0]
                    verified_in_resumes = True

            if denied_resume_owner_id is None and selected_rid is not None:
                if verified_in_resumes and include_resume_text:
                    text_row = conn.execute(
                        "SELECT extracted_text FROM resumes WHERE id = ?;",
                        (selected_rid,),
                    ).fetchone()
                    raw_text = text_row["extracted_text"] if text_row is not None else None
                    resume_text_val = str(raw_text) if raw_text is not None else None

                result["selected_resume_id"] = selected_rid
                result["resume_bundle"] = {
                    "exists": True,
                    "resume_text": resume_text_val if include_resume_text else None,
                    "extraction": (
                        _fetch_resume_extraction_on_conn(conn, selected_rid)
                        if include_resume_extraction
                        else None
                    ),
                    "recommendations": (
                        _fetch_recommendations_on_conn(conn, selected_rid)
                        if include_resume_recommendations
                        else []
                    ),
                }

        if denied_resume_owner_id is None:
            if include_roadmap_items:
                result["roadmap_items"] = _fetch_learning_roadmap_items_on_conn(
                    conn, target_user_id, occupation_id=roadmap_occupation_id
                )
            if include_assessments:
                result["assessments"] = _fetch_skill_assessments_on_conn(
                    conn, target_user_id, limit=assessments_limit
                )
            if include_applications:
                result["applications"] = _fetch_job_applications_on_conn(conn, target_user_id)
            if include_saved_jobs:
                result["saved_jobs"] = _fetch_saved_jobs_on_conn(conn, target_user_id)
            if include_notifications:
                result["notifications"] = _fetch_user_notifications_on_conn(conn, target_user_id)
            if include_readiness_history:
                result["readiness_history"] = _fetch_readiness_history_on_conn(
                    conn, target_user_id, limit=readiness_history_limit
                )

            if include_interview_logs and include_interview_summary:
                all_logs_asc = _fetch_interview_practice_logs_on_conn(
                    conn, target_user_id, ascending=True
                )
                result["interview_logs"] = list(reversed(all_logs_asc))[:eff_logs_limit]
                result["interview_summary"] = _fetch_interview_performance_summary_on_conn(
                    conn, target_user_id, practice_logs_asc=all_logs_asc
                )
            elif include_interview_logs:
                result["interview_logs"] = _fetch_interview_practice_logs_on_conn(
                    conn, target_user_id, limit=eff_logs_limit
                )
            elif include_interview_summary:
                result["interview_summary"] = _fetch_interview_performance_summary_on_conn(
                    conn, target_user_id
                )

            if include_coach_conversations:
                result["coach_conversations"] = _fetch_ai_coach_conversations_on_conn(
                    conn, target_user_id, limit=coach_conversations_limit
                )
            if include_coach_messages:
                if coach_conversation_id is not None:
                    eff_conv_id = str(coach_conversation_id)
                elif result["coach_conversations"]:
                    eff_conv_id = str(result["coach_conversations"][0]["conversation_id"])
                else:
                    eff_conv_id = "default"
                result["selected_coach_conversation_id"] = eff_conv_id
                result["coach_messages"] = _fetch_ai_coach_messages_on_conn(
                    conn,
                    target_user_id,
                    limit=coach_messages_limit,
                    conversation_id=eff_conv_id,
                )

    if denied_resume_owner_id is not None:
        require_owner_or_admin(
            actor,
            denied_resume_owner_id,
            db_path=db_path,
            resource=f"resume_bundle:{resume_id}",
        )
    if _perf_t0 is not None:
        record_perf_ms("bundle_ms", (time.perf_counter() - _perf_t0) * 1000.0)
    return result
