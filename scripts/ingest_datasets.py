"""CLI pipeline to fetch (if requested), validate, stage, and activate India IT taxonomy."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    """Execute ESCO ICT dataset fetch, validation, staging, and optional activation."""
    src_dir = Path(__file__).resolve().parents[1] / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    from careerlens.config import load_settings
    from careerlens.data_pipeline.esco_loader import (
        fetch_esco_ict_snapshot,
        load_and_validate_esco_snapshot,
    )
    from careerlens.data_pipeline.ingestor import (
        activate_dataset_version,
        stage_dataset_bundle,
    )
    from careerlens.data_pipeline.it_expansion import build_expanded_it_bundle
    from careerlens.db.schema import init_database

    parser = argparse.ArgumentParser(description="CareerLens AI Dataset Ingestion CLI")
    parser.add_argument(
        "--fetch-esco",
        action="store_true",
        help="Fetch ESCO v1.2.1 ICT raw snapshot if not present locally.",
    )
    parser.add_argument(
        "--refresh-raw",
        action="store_true",
        help="Force overwrite of raw snapshot when combined with --fetch-esco.",
    )
    parser.add_argument(
        "--raw-file",
        type=Path,
        default=None,
        help="Path to raw ESCO ICT JSON snapshot.",
    )
    parser.add_argument(
        "--onet-file",
        type=Path,
        default=None,
        help="Path to validated O*NET 31.0 IT snapshot JSON.",
    )
    parser.add_argument(
        "--legacy-v1",
        action="store_true",
        help="Build legacy v1 ESCO-only bundle instead of expanded v2 IT bundle.",
    )
    parser.add_argument(
        "--stage-only",
        action="store_true",
        help="Stage validated dataset without activating it.",
    )
    args = parser.parse_args()

    settings = load_settings()
    settings.ensure_runtime_directories()
    db_target = settings if settings.has_postgres_config else settings.db_path
    init_database(db_target)

    raw_path = args.raw_file or (settings.raw_data_dir / "esco_v1_2_1_ict_raw.json")
    if args.fetch_esco or not raw_path.exists():
        fetch_esco_ict_snapshot(raw_path, overwrite=args.refresh_raw)
        print(f"Raw ESCO ICT snapshot ready: {raw_path}")

    onet_path = args.onet_file or (settings.raw_data_dir / "onet_31_0_it_snapshot.json")
    if not args.legacy_v1 and onet_path.exists():
        processed_path = settings.processed_data_dir / "india_it_taxonomy_v2.json"
        bundle = build_expanded_it_bundle(
            esco_raw_path=raw_path,
            onet_snapshot_path=onet_path,
            processed_out_path=processed_path,
            strict_mode=False,
        )
    else:
        processed_path = settings.processed_data_dir / "india_it_taxonomy_v1.json"
        bundle = load_and_validate_esco_snapshot(
            raw_path,
            processed_out_path=processed_path,
            strict_mode=False,
        )
    print(
        f"Validated bundle: occupations={bundle.summary.accepted_occupations}, "
        f"skills={bundle.summary.accepted_skills}, "
        f"relations={bundle.summary.accepted_relations}, "
        f"missing_categories={bundle.summary.missing_categories}"
    )

    result = stage_dataset_bundle(db_target, bundle, actor_username="cli_ingestor")
    print(
        f"Staged dataset_version_id={result.dataset_version_id} "
        f"(status={result.validation_status}, already_existed={result.already_existed})"
    )

    if not args.stage_only:
        activate_dataset_version(
            db_target,
            result.dataset_version_id,
            actor_username="cli_ingestor",
        )
        print(f"Activated dataset_version_id={result.dataset_version_id}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
