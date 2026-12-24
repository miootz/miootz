"""Upgrade a v2.0.3 identity schema without replacing the users table."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.database import Base
from app.core.migrations import run_sqlite_migrations
from app.models.auth import AuthPasskey
from app.models.passkey_import import AuthPasskeyImport
from app.models.user import User


async def test_native_upgrade_preserves_accounts_and_rejects_missing_passkeys(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'upgrade.db'}")
    async with engine.begin() as conn:
        sql = conn.exec_driver_sql
        await sql("PRAGMA foreign_keys=ON")
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            User.__table__.insert(),
            [
                dict(
                    id=1,
                    name="Player",
                    username="local",
                    is_admin=True,
                    webauthn_user_handle="original",
                ),
                dict(
                    id=2,
                    name="Guest",
                    username=None,
                    is_admin=False,
                    webauthn_user_handle=None,
                ),
            ],
        )
        await conn.execute(
            AuthPasskeyImport.__table__.insert(),
            dict(
                credential_id=b"key",
                source_user_id="old",
                user_id=1,
                public_key_sha256="hash",
                source_rp_id="auth.example.org",
            ),
        )
        for statement in (
            "ALTER TABLE users RENAME COLUMN name TO sso_display_name",
            "ALTER TABLE users RENAME COLUMN username TO sso_preferred_username",
            "ALTER TABLE users DROP COLUMN is_guest",
            "ALTER TABLE users ADD COLUMN pocket_id_sub VARCHAR",
            "CREATE UNIQUE INDEX ix_users_pocket_id_sub ON users(pocket_id_sub)",
            "ALTER TABLE users ADD COLUMN sso_groups JSON",
            "ALTER TABLE users ADD COLUMN sso_synced_at DATETIME",
            "UPDATE users SET pocket_id_sub=CASE id WHEN 1 THEN 'old' ELSE 'guest.123' END",
            "CREATE TABLE invite_tokens (token TEXT PRIMARY KEY)",
            "ALTER TABLE auth_challenges ADD COLUMN legacy_verified BOOLEAN NOT NULL DEFAULT 0",
            "DROP INDEX ix_auth_passkey_imports_source_user_id",
            "ALTER TABLE auth_passkey_imports RENAME COLUMN source_user_id TO pocket_id_sub",
            "CREATE INDEX ix_auth_passkey_imports_pocket_id_sub ON auth_passkey_imports(pocket_id_sub)",
        ):
            await sql(statement)
        with pytest.raises(RuntimeError, match="Enroll all linked"):
            await run_sqlite_migrations(conn)
        await conn.execute(
            AuthPasskey.__table__.insert(),
            dict(
                user_id=1,
                credential_id=b"key",
                public_key=b"original",
                sign_count=18,
            ),
        )
        for _ in range(2):
            await run_sqlite_migrations(conn)
        assert (
            await sql(
                "SELECT name, username, is_guest, is_admin, webauthn_user_handle FROM users ORDER BY id"
            )
        ).all() == [("Player", "local", 0, 1, "original"), ("Guest", None, 1, 0, None)]
        assert (
            await sql("SELECT public_key, sign_count FROM auth_passkeys")
        ).one() == (b"original", 18)
        assert not (await sql("PRAGMA table_info(invite_tokens)")).all()
        assert not (await sql("PRAGMA foreign_key_check")).all()
        await sql("DELETE FROM users WHERE id=1")
        assert (
            await sql("SELECT source_user_id, credential_id FROM auth_passkey_imports")
        ).one() == ("old", b"key")
    await engine.dispose()
