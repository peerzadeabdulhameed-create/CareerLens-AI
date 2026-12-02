"""CLI helper for creating, verifying, and restoring CareerLens AI SQLite backups."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    """Execute backup, verify, or restore action from command-line flags."""
    src_dir = Path(__file__).resolve().parents[1] / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    from careerlens.config import load_settings
    from careerlens.security.backup import (
        create_verified_backup,
        restore_database_from_backup,
        verify_backup_file,
    )

    parser = argparse.ArgumentParser(description="CareerLens AI SQLite Backup & Restore CLI")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--create", action="store_true", help="Create and verify a new backup.")
    group.add_argument("--verify", type=Path, help="Verify integrity of a backup file.")
    group.add_argument("--restore", type=Path, help="Restore database from a verified backup.")
    parser.add_argument("--sha256", type=str, default=None, help="Optional expected SHA-256 hash.")
    args = parser.parse_args()

    settings = load_settings()
    if args.create:
        res = create_verified_backup(settings.db_path, settings.backups_dir)
        print(
            f"Backup created & verified: {res.backup_path} "
            f"(sha256={res.sha256_hash}, bytes={res.size_bytes})"
        )
        return 0

    if args.verify:
        rep = verify_backup_file(args.verify, expected_sha256=args.sha256)
        print(
            f"Backup verified OK: {rep.backup_path} "
            f"(sha256={rep.sha256_hash}, bytes={rep.size_bytes})"
        )
        return 0

    if args.restore:
        rep = restore_database_from_backup(
            args.restore, settings.db_path, expected_sha256=args.sha256
        )
        print(f"Database restored from verified backup: {rep.backup_path}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
