"""Secure local provisioning & password management for CareerLens AI development accounts."""

from __future__ import annotations

import argparse
import getpass
import secrets
import sys
from pathlib import Path


def _generate_strong_temp_password() -> str:
    """Generate a high-entropy 18-char temporary password meeting complexity rules."""
    core = secrets.token_urlsafe(12)
    return f"Cl!{core}9aZ"


def _set_password_direct(
    db_path: object,
    *,
    username: str,
    new_password: str,
) -> None:
    from careerlens.db.connection import DbContext, transaction
    from careerlens.security.audit import record_audit_event, utc_now_iso
    from careerlens.security.auth import (
        AuthValidationError,
        hash_password,
        validate_password_strength,
    )

    errs = validate_password_strength(new_password)
    if errs:
        raise AuthValidationError(" ".join(errs))

    pw_hash = hash_password(new_password)
    now_iso = utc_now_iso()
    with transaction(db_path, context=DbContext(role="admin")) as conn:
        row = conn.execute(
            "SELECT id, username FROM users WHERE username = ?;", (username.strip().lower(),)
        ).fetchone()
        if row is None:
            raise KeyError(f"User '{username}' does not exist in {db_path}.")
        uid = int(row["id"])
        conn.execute(
            """
            UPDATE users
            SET password_hash = ?, failed_login_attempts = 0, locked_until = NULL, updated_at = ?
            WHERE id = ?;
            """,
            (pw_hash, now_iso, uid),
        )
        record_audit_event(
            conn,
            user_id=uid,
            actor_username="local_cli",
            action="local_password_reset",
            resource_type="user",
            resource_id=str(uid),
            status="success",
        )


def _prompt_password(label: str) -> str:
    pw1 = getpass.getpass(f"{label} password: ")
    pw2 = getpass.getpass(f"Confirm {label} password: ")
    if pw1 != pw2:
        raise ValueError("Passwords do not match.")
    return pw1


def main() -> int:
    """Provision missing local accounts or reset passwords safely without plaintexts in DB/logs."""
    app_root = Path(__file__).resolve().parents[1]
    src_dir = app_root / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    from careerlens.config import load_settings
    from careerlens.db.connection import get_connection
    from careerlens.db.schema import init_database
    from careerlens.security.auth import AuthError, register_user

    parser = argparse.ArgumentParser(
        description="Manage CareerLens AI local development accounts cleanly."
    )
    parser.add_argument(
        "--create-missing",
        action="store_true",
        help="Create careeradmin (ADMIN, approved) and careertest (USER, approved) if absent.",
    )
    parser.add_argument(
        "--reset-password",
        action="store_true",
        help="Reset password hash for --username without touching user data or role.",
    )
    parser.add_argument("--username", type=str, default=None, help="Target username for reset.")
    parser.add_argument(
        "--generate-temp",
        action="store_true",
        help="Generate unique temporary password(s) and print once to stdout.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress printing generated temporary password values (create-only check).",
    )
    args = parser.parse_args()

    if not args.create_missing and not args.reset_password:
        parser.print_help()
        return 1

    settings = load_settings()
    settings.ensure_runtime_directories()
    db_target = settings if settings.has_postgres_config else settings.db_path
    init_database(db_target)

    if args.create_missing:
        specs = (
            ("careeradmin", "careeradmin@careerlens.example.in", "CareerLens Admin", "admin"),
            ("careertest", "careertest@careerlens.example.in", "CareerLens Test User", "user"),
        )
        from careerlens.db.connection import DbContext

        conn = get_connection(db_target, read_only=True, context=DbContext(role="admin"))
        try:
            existing_names = {
                str(r["username"]).lower()
                for r in conn.execute("SELECT username FROM users;").fetchall()
            }
        finally:
            conn.close()

        for uname, email, full_name, role in specs:
            if uname in existing_names:
                print(f"[SKIP] Account '@{uname}' already exists (preserved without overwrite).")
                continue
            pw = (
                _generate_strong_temp_password()
                if args.generate_temp
                else _prompt_password(f"@{uname} ({role.upper()})")
            )
            try:
                user = register_user(
                    db_target,
                    username=uname,
                    email=email,
                    full_name=full_name,
                    password=pw,
                    role=role,  # type: ignore[arg-type]
                    allow_admin_creation=(role == "admin"),
                    require_manual_approval=False,
                )
            except AuthError as exc:
                print(f"[ERROR] Could not create @{uname}: {exc}", file=sys.stderr)
                return 1
            print(
                f"[CREATED] id={user.id} username=@{user.username} role={user.role.upper()} "
                f"status={user.approval_status.upper()}"
            )
            if args.generate_temp and not args.quiet:
                print(f"  Temporary password (shown once): {pw}")

    if args.reset_password:
        if not args.username:
            print("[ERROR] --username is required with --reset-password.", file=sys.stderr)
            return 1
        pw = (
            _generate_strong_temp_password()
            if args.generate_temp
            else _prompt_password(f"New password for @{args.username}")
        )
        try:
            _set_password_direct(db_target, username=args.username, new_password=pw)
        except (AuthError, KeyError, ValueError) as exc:
            print(f"[ERROR] Password reset failed: {exc}", file=sys.stderr)
            return 1
        print(f"[RESET] Password updated via Argon2id for @{args.username.strip().lower()}.")
        if args.generate_temp and not args.quiet:
            print(f"  Temporary password (shown once): {pw}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
