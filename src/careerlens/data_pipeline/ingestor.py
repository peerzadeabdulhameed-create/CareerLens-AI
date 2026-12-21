"""Staged SQLite dataset ingestion, activation, rollback, and provenance queries."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from careerlens.data_pipeline.validators import ValidatedDatasetBundle, ValidationSummary
from careerlens.db.connection import DbContext, DbTarget, is_postgres_target, transaction
from careerlens.db.schema import seed_it_categories
from careerlens.security.audit import record_audit_event, utc_now_iso


class DatasetIngestionError(Exception):
    """Raised when dataset staging or activation fails integrity preconditions."""


class DatasetIngestResult(BaseModel):
    """Summary returned after staging or activating a validated dataset bundle."""

    model_config = ConfigDict(frozen=True)

    dataset_version_id: int
    validation_status: str
    already_existed: bool
    summary: ValidationSummary


def stage_dataset_bundle(
    db_path: DbTarget,
    bundle: ValidatedDatasetBundle,
    *,
    ingested_by_user_id: int | None = None,
    actor_username: str = "system",
) -> DatasetIngestResult:
    """Validate and stage a dataset bundle without overwriting prior versions."""
    now_iso = utc_now_iso()
    record_count = len(bundle.occupations) + len(bundle.skills) + len(bundle.relations)

    with transaction(db_path, context=DbContext(system_scope=True)) as conn:
        seed_it_categories(conn)

        existing = conn.execute(
            """
            SELECT id, validation_status
            FROM dataset_versions
            WHERE dataset_name = ? AND version_tag = ? AND checksum_sha256 = ?;
            """,
            (bundle.dataset_name, bundle.version_tag, bundle.checksum_sha256),
        ).fetchone()

        if existing is not None:
            return DatasetIngestResult(
                dataset_version_id=int(existing["id"]),
                validation_status=str(existing["validation_status"]),
                already_existed=True,
                summary=bundle.summary,
            )

        ver_row = conn.execute(
            """
            INSERT INTO dataset_versions (
                dataset_name, source_name, source_url, license_name, version_tag,
                record_count, checksum_sha256, validation_status, validation_summary_json,
                published_at, ingested_at, ingested_by_user_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'staged', ?, ?, ?, ?)
            RETURNING id;
            """,
            (
                bundle.dataset_name,
                bundle.source_name,
                bundle.source_url,
                bundle.license_name,
                bundle.version_tag,
                record_count,
                bundle.checksum_sha256,
                json.dumps(bundle.summary.model_dump(), ensure_ascii=False),
                bundle.published_at,
                now_iso,
                ingested_by_user_id,
            ),
        ).fetchone()
        assert ver_row is not None
        dataset_version_id = int(ver_row["id"])

        cat_rows = conn.execute("SELECT id, name FROM it_categories;").fetchall()
        cat_id_by_name = {str(r["name"]): int(r["id"]) for r in cat_rows}

        conn.executemany(
            """
            INSERT INTO skills (
                dataset_version_id, skill_code, preferred_label, alt_labels_json,
                skill_type, reuse_level, description, source_attribution
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            [
                (
                    dataset_version_id,
                    sk.skill_code,
                    sk.preferred_label,
                    json.dumps(sk.alt_labels, ensure_ascii=False),
                    sk.skill_type,
                    sk.reuse_level,
                    sk.description,
                    sk.source_attribution,
                )
                for sk in bundle.skills
            ],
        )

        occ_rows_to_insert = []
        for occ in bundle.occupations:
            cat_id = cat_id_by_name.get(occ.category_name)
            if cat_id is None:
                raise DatasetIngestionError(f"Missing it_categories row for {occ.category_name}")
            occ_rows_to_insert.append(
                (
                    dataset_version_id,
                    occ.occupation_code,
                    occ.isco_group,
                    occ.nco_2015_code,
                    occ.title,
                    json.dumps(occ.alt_labels, ensure_ascii=False),
                    occ.description,
                    cat_id,
                    occ.source_attribution,
                    occ.career_domain or occ.category_name,
                    occ.role_origin,
                    json.dumps(occ.profile_metadata, ensure_ascii=False),
                )
            )

        conn.executemany(
            """
            INSERT INTO occupations (
                dataset_version_id, occupation_code, isco_group, nco_2015_code,
                title, alt_labels_json, description, category_id, source_attribution,
                career_domain, role_origin, profile_metadata_json, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, FALSE);
            """,
            occ_rows_to_insert,
        )

        occ_id_map = {
            str(r["occupation_code"]): int(r["id"])
            for r in conn.execute(
                "SELECT id, occupation_code FROM occupations WHERE dataset_version_id = ?;",
                (dataset_version_id,),
            ).fetchall()
        }
        skill_id_map = {
            str(r["skill_code"]): int(r["id"])
            for r in conn.execute(
                "SELECT id, skill_code FROM skills WHERE dataset_version_id = ?;",
                (dataset_version_id,),
            ).fetchall()
        }

        conn.executemany(
            """
            INSERT INTO occupation_skill_map (
                dataset_version_id, occupation_id, skill_id, relation_type, weight
            ) VALUES (?, ?, ?, ?, ?);
            """,
            [
                (
                    dataset_version_id,
                    occ_id_map[rel.occupation_code],
                    skill_id_map[rel.skill_code],
                    rel.relation_type,
                    rel.weight,
                )
                for rel in bundle.relations
            ],
        )

        record_audit_event(
            conn,
            user_id=ingested_by_user_id,
            actor_username=actor_username,
            action="dataset_stage",
            resource_type="dataset_version",
            resource_id=str(dataset_version_id),
            status="success",
            details={
                "dataset_name": bundle.dataset_name,
                "version_tag": bundle.version_tag,
                "occupations": len(bundle.occupations),
                "skills": len(bundle.skills),
                "relations": len(bundle.relations),
            },
        )

    return DatasetIngestResult(
        dataset_version_id=dataset_version_id,
        validation_status="staged",
        already_existed=False,
        summary=bundle.summary,
    )


def activate_dataset_version(
    db_path: DbTarget,
    dataset_version_id: int,
    *,
    actor_user_id: int | None = None,
    actor_username: str = "system",
) -> None:
    """Promote a validated staged/archived dataset version to active atomically."""
    now_iso = utc_now_iso()
    with transaction(db_path, context=DbContext(system_scope=True)) as conn:
        row = conn.execute(
            """
            SELECT id, dataset_name, version_tag, record_count, validation_status
            FROM dataset_versions
            WHERE id = ?;
            """,
            (dataset_version_id,),
        ).fetchone()
        if row is None:
            raise DatasetIngestionError(f"Dataset version {dataset_version_id} not found.")
        if row["validation_status"] == "rejected":
            raise DatasetIngestionError("Rejected dataset versions cannot be activated.")
        if int(row["record_count"]) <= 0:
            raise DatasetIngestionError("Empty dataset version cannot be activated.")

        dataset_name = str(row["dataset_name"])
        prior_active = conn.execute(
            """
            SELECT id FROM dataset_versions
            WHERE validation_status = 'active' AND id != ?;
            """,
            (dataset_version_id,),
        ).fetchall()
        prior_ids = [int(r["id"]) for r in prior_active]

        if prior_ids:
            conn.executemany(
                "UPDATE dataset_versions SET validation_status = 'archived' WHERE id = ?;",
                [(pid,) for pid in prior_ids],
            )
            conn.executemany(
                "UPDATE occupations SET is_active = FALSE WHERE dataset_version_id = ?;",
                [(pid,) for pid in prior_ids],
            )

        conn.execute(
            """
            UPDATE dataset_versions
            SET validation_status = 'active', activated_at = ?
            WHERE id = ?;
            """,
            (now_iso, dataset_version_id),
        )
        conn.execute(
            "UPDATE occupations SET is_active = TRUE WHERE dataset_version_id = ?;",
            (dataset_version_id,),
        )

        record_audit_event(
            conn,
            user_id=actor_user_id,
            actor_username=actor_username,
            action="dataset_activate",
            resource_type="dataset_version",
            resource_id=str(dataset_version_id),
            status="success",
            details={"dataset_name": dataset_name, "version_tag": row["version_tag"]},
        )


def list_dataset_versions(db_path: DbTarget) -> list[dict[str, Any]]:
    """Return all recorded dataset versions newest-first."""
    with transaction(db_path, read_only=True, context=DbContext(system_scope=True)) as conn:
        rows = conn.execute(
            """
            SELECT id, dataset_name, source_name, source_url, license_name, version_tag,
                   record_count, checksum_sha256, validation_status,
                   validation_summary_json, published_at, ingested_at, activated_at
            FROM dataset_versions
            ORDER BY id DESC;
            """
        ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["validation_summary"] = json.loads(item.pop("validation_summary_json") or "{}")
            result.append(item)
        return result


def get_active_dataset_summary(db_path: DbTarget) -> dict[str, Any] | None:
    """Return metadata and category counts for the currently active IT taxonomy."""
    with transaction(db_path, read_only=True, context=DbContext(system_scope=True)) as conn:
        active = conn.execute(
            """
            SELECT id, dataset_name, source_name, source_url, license_name,
                   version_tag, record_count, checksum_sha256, published_at, activated_at
            FROM dataset_versions
            WHERE validation_status = 'active'
            ORDER BY id DESC
            LIMIT 1;
            """
        ).fetchone()
        if active is None:
            return None

        vid = int(active["id"])
        occ_count = conn.execute(
            "SELECT COUNT(*) FROM occupations WHERE dataset_version_id = ? AND is_active = TRUE;",
            (vid,),
        ).fetchone()[0]
        skill_count = conn.execute(
            "SELECT COUNT(*) FROM skills WHERE dataset_version_id = ?;", (vid,)
        ).fetchone()[0]
        rel_count = conn.execute(
            "SELECT COUNT(*) FROM occupation_skill_map WHERE dataset_version_id = ?;", (vid,)
        ).fetchone()[0]
        cat_rows = conn.execute(
            """
            SELECT c.name AS category_name, COUNT(o.id) AS occupation_count
            FROM it_categories c
            LEFT JOIN occupations o
                ON o.category_id = c.id AND o.dataset_version_id = ? AND o.is_active = TRUE
            GROUP BY c.id
            ORDER BY c.display_order;
            """,
            (vid,),
        ).fetchall()

        return {
            **dict(active),
            "occupation_count": int(occ_count),
            "skill_count": int(skill_count),
            "relation_count": int(rel_count),
            "category_breakdown": [dict(r) for r in cat_rows],
        }


def load_processed_dataset_bundle(bundle_json_path: Path) -> ValidatedDatasetBundle:
    """Load and validate a pre-built processed taxonomy JSON file without network calls."""
    payload = json.loads(bundle_json_path.read_text(encoding="utf-8"))
    bundle_dict = payload.get("bundle") if isinstance(payload, dict) and "bundle" in payload else payload
    return ValidatedDatasetBundle.model_validate(bundle_dict)


def ensure_active_dataset_loaded(
    db_path: DbTarget,
    *,
    processed_dir: Path,
    backups_dir: Path | None = None,
    preferred_filenames: tuple[str, ...] = (
        "india_it_taxonomy_v2.json",
        "india_it_taxonomy_v1.json",
    ),
    actor_username: str = "system_bootstrap",
) -> DatasetIngestResult | None:
    """Idempotently load and activate the newest bundled IT taxonomy on clean or older DBs."""
    bundle_path: Path | None = None
    for name in preferred_filenames:
        candidate = processed_dir / name
        if candidate.is_file():
            bundle_path = candidate
            break
    if bundle_path is None:
        return None

    bundle = load_processed_dataset_bundle(bundle_path)
    has_user_data = False
    active_row: Any = None
    with transaction(db_path, read_only=True, context=DbContext(system_scope=True)) as conn:
        active_row = conn.execute(
            """
            SELECT id, dataset_name, version_tag, checksum_sha256
            FROM dataset_versions
            WHERE validation_status = 'active'
            ORDER BY id DESC
            LIMIT 1;
            """
        ).fetchone()
        if active_row is not None and str(active_row["checksum_sha256"]) == bundle.checksum_sha256:
            return DatasetIngestResult(
                dataset_version_id=int(active_row["id"]),
                validation_status="active",
                already_existed=True,
                summary=bundle.summary,
            )
        # Skip automatic replacement if admin manually activated a newer custom version
        if (
            active_row is not None
            and str(active_row["version_tag"]).startswith("v")
            and str(active_row["version_tag"]) > bundle.version_tag
        ):
            return None
        user_cnt = conn.execute("SELECT COUNT(*) FROM users;").fetchone()[0]
        res_cnt = conn.execute("SELECT COUNT(*) FROM resumes;").fetchone()[0]
        has_user_data = (int(user_cnt) + int(res_cnt)) > 0

    if has_user_data and backups_dir is not None and not is_postgres_target(db_path):
        from careerlens.security.backup import create_verified_backup

        backups_dir.mkdir(parents=True, exist_ok=True)
        create_verified_backup(
            db_path,
            backups_dir,
            actor_username=actor_username,
        )

    res = stage_dataset_bundle(db_path, bundle, actor_username=actor_username)
    if res.validation_status != "active":
        activate_dataset_version(
            db_path,
            res.dataset_version_id,
            actor_username=actor_username,
        )
        return res.model_copy(update={"validation_status": "active"})
    return res
