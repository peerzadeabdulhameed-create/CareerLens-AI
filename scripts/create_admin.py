"""CLI bootstrap utility to create an administrator account securely."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path


def main() -> int:
    """Create an admin account via flags/env vars and secure password prompt."""
    src_dir = Path(__file__).resolve().parents[1] / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    from careerlens.config import load_settings
    from careerlens.db.schema import init_database
    from careerlens.security.auth import AuthError, register_user

    parser = argparse.ArgumentParser(description="Create a CareerLens AI administrator account")
    parser.add_argument("--username", type=str, default=None, help="Admin username.")
    parser.add_argument("--email", type=str, default=None, help="Admin email address.")
    parser.add_argument("--full-name", type=str, default="System Administrator", help="Full name.")
    parser.add_argument(
        "--password-env",
        type=str,
        default=None,
        help="Name of environment variable holding the admin password.",
    )
    args = parser.parse_args()

    settings = load_settings()
    settings.ensure_runtime_directories()
    db_target = settings if settings.has_postgres_config else settings.db_path
    init_database(db_target)

    username = (args.username or settings.admin_bootstrap_username or "").strip()
    email = (args.email or settings.admin_bootstrap_email or "").strip()
    if not username:
        username = input("Admin username: ").strip()
    if not email:
        email = input("Admin email: ").strip()

    password = ""
    if args.password_env:
        password = os.environ.get(args.password_env, "")
    if not password:
        password = getpass.getpass("Admin password: ")
        confirm = getpass.getpass("Confirm admin password: ")
        if password != confirm:
            print("Error: passwords do not match.", file=sys.stderr)
            return 1

    try:
        admin = register_user(
            db_target,
            username=username,
            email=email,
            full_name=args.full_name,
            password=password,
            role="admin",
            allow_admin_creation=True,
        )
    except AuthError as exc:
        print(f"Admin creation failed: {exc}", file=sys.stderr)
        return 1

    print(f"Admin account created: id={admin.id}, username={admin.username}, role={admin.role}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
