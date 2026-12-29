"""Controlled local administrative CLI for PAIOS first-run account bootstrap."""

import argparse
import getpass
import json
import sys
from pathlib import Path

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.models import User
from app.db.session import create_db_engine, create_session_factory
from app.services.audit import record_audit_event
from app.services.data_export import build_owner_data_export


def run_bootstrap(email: str, display_name: str) -> int:
    """Create the single owner account interactively without logging secrets."""
    settings = get_settings()
    if settings.database_url is None:
        print("Error: DATABASE_URL is not configured.", file=sys.stderr)
        return 1

    engine = create_db_engine(settings.database_url.get_secret_value())
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as db:
            existing_count = db.scalar(select(func.count(User.id))) or 0
            if existing_count > 0:
                print("Error: An owner account already exists.", file=sys.stderr)
                return 1

            password = getpass.getpass("Enter owner password (min 12 chars): ")
            confirm = getpass.getpass("Confirm owner password: ")
            if password != confirm:
                print("Error: Passwords do not match.", file=sys.stderr)
                return 1
            if len(password) < 12:
                print("Error: Password must be at least 12 characters.", file=sys.stderr)
                return 1

            user = User(
                email=email.strip().lower(),
                display_name=display_name.strip(),
                password_hash=hash_password(password),
                role="owner",
                status="active",
                identity_principles_json=[
                    "Prefer meaningful completion over activity volume.",
                    "Verify outcomes before reporting completion.",
                    "Protect privacy and preserve human authority.",
                ],
                preferences_json={"theme": "dark"},
            )
            db.add(user)
            db.flush()
            record_audit_event(
                db,
                actor_id=user.id,
                event_type="auth.bootstrap",
                entity_type="user",
                entity_id=user.id,
                metadata={"method": "cli"},
            )
            db.commit()
            print(f"Owner account created for {user.email} (id={user.id}).")
            return 0
    finally:
        engine.dispose()


def run_export(email: str, output_path: str) -> int:
    """Export owner-scoped data to a local JSON file without secrets."""
    settings = get_settings()
    if settings.database_url is None:
        print("Error: DATABASE_URL is not configured.", file=sys.stderr)
        return 1

    engine = create_db_engine(settings.database_url.get_secret_value())
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as db:
            user = db.scalar(select(User).where(User.email == email.strip().lower()))
            if user is None:
                print("Error: Owner account not found.", file=sys.stderr)
                return 1
            payload = build_owner_data_export(db, user=user, method="cli")
            db.commit()
            target = Path(output_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
            print(f"Exported owner data to {target}")
            return 0
    finally:
        engine.dispose()


def main() -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="PAIOS administrative CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    bootstrap_cmd = subparsers.add_parser("bootstrap", help="Create initial owner account")
    bootstrap_cmd.add_argument("--email", required=True, help="Owner email address")
    bootstrap_cmd.add_argument("--display-name", required=True, help="Owner display name")

    export_cmd = subparsers.add_parser("export", help="Export owner data to JSON")
    export_cmd.add_argument("--email", required=True, help="Owner email address")
    export_cmd.add_argument("--output", required=True, help="Destination JSON file path")

    args = parser.parse_args()
    if args.command == "bootstrap":
        return run_bootstrap(args.email, args.display_name)
    if args.command == "export":
        return run_export(args.email, args.output)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
