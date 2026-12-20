"""Offline bootstrap, migration status and emergency recovery for Miootz."""

import argparse
import asyncio


async def run(args: argparse.Namespace) -> None:
    if args.command == "import-passkeys":
        from app.services.passkey_import import ImportProblem, import_passkeys

        try:
            await import_passkeys(args.source, args.source_rp_id, args.dry_run)
        except ImportProblem as exc:
            raise SystemExit(f"Passkey import failed: {exc}") from exc
        return

    from sqlalchemy import select, text

    from app.api.main import app  # noqa: F401 — register all ORM models
    from app.core.config import settings
    from app.core.database import Base, async_session, engine
    from app.core.migrations import run_sqlite_migrations
    from app.models.user import User
    from app.services.native_auth import issue_link, relying_party

    if settings.AUTH_MODE == "demo":
        raise SystemExit("Account management is disabled in demo mode.")
    _, origin = relying_party()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await run_sqlite_migrations(conn)

    async with async_session() as db:
        await db.execute(text("BEGIN IMMEDIATE"))
        if args.command == "status":
            users = list(
                await db.scalars(select(User).where(User.disabled_at.is_(None)))
            )
            pending = [
                u
                for u in users
                if not u.has_passkey
                and (
                    u.is_admin
                    or (u.pocket_id_sub and not u.pocket_id_sub.startswith("guest."))
                )
            ]
            print(
                f"Enrolled: {sum(u.has_passkey for u in users)} "
                f"(admins: {sum(u.has_passkey and u.is_admin for u in users)})"
            )
            print(f"Pending migration: {len(pending)}")
            for user in pending:
                admin = user.is_admin or "admins" in (user.sso_groups or [])
                print(f"Player {user.id}" + (" (admin)" if admin else ""))
            return
        user = await db.get(User, args.user_id) if args.user_id is not None else None
        if args.user_id is not None and (
            not user
            or user.disabled_at
            or (user.pocket_id_sub or "").startswith("guest.")
        ):
            raise SystemExit("Choose an existing active player ID.")
        if args.command == "bootstrap":
            if (
                await db.scalar(select(User.id).where(User.is_admin).limit(1))
                is not None
            ):
                raise SystemExit(
                    "An administrator already exists. Use recover --user-id ID."
                )
            if user is None:
                name = (args.name or "").strip()
                if not name or len(name) > 160:
                    raise SystemExit(
                        "Supply --name (1–160 characters) or --user-id ID."
                    )
                user = User(sso_display_name=name)
                db.add(user)
            user.is_admin = True
            await db.flush()
        purpose = (
            "recovery" if args.command == "recover" or user.has_passkey else "invite"
        )
        token, expires = await issue_link(db, user.id, purpose, allow_admin=True)
        await db.commit()
        print(
            f"Private single-use {purpose} link for player {user.id}, expires {expires} UTC"
        )
        print(f"{origin}/welcome#t={token}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    identity = commands.add_parser("bootstrap").add_mutually_exclusive_group(
        required=True
    )
    identity.add_argument("--name")
    identity.add_argument("--user-id", type=int)
    commands.add_parser("recover").add_argument("--user-id", type=int, required=True)
    commands.add_parser("status")
    importer = commands.add_parser(
        "import-passkeys",
        help="Import passkeys from a stopped Pocket ID SQLite database",
    )
    importer.add_argument(
        "--source", required=True, help="Pocket ID SQLite database file"
    )
    importer.add_argument(
        "--source-rp-id", required=True, help="Pocket ID's WebAuthn RP ID"
    )
    mode = importer.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run", action="store_true", help="Check without changing either database"
    )
    mode.add_argument(
        "--apply", action="store_true", help="Apply the import atomically"
    )
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
