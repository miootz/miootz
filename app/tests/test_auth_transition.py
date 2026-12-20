"""Use the real route gates and only replace the external identity provider."""

import io
import time

from httpx import ASGITransport, AsyncClient
from PIL import Image
import pytest
from sqlalchemy import select

from app.api import middleware
from app.api.main import app
from app.core.config import settings
from app.core.database import Base, async_session, engine
from app.core.migrations import run_sqlite_migrations
from app.models.user import User
from app.tests.test_native_auth import Authenticator, HEADERS, ORIGIN

REAL_AUTH_GATE = True


@pytest.fixture(autouse=True)
async def old_database(monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_APP_URL", ORIGIN)
    monkeypatch.setattr(settings, "AUTH_MODE", "transition")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
        await conn.exec_driver_sql("DROP INDEX ix_users_webauthn_user_handle")
        for field in ("disabled_at", "avatar_version", "webauthn_user_handle"):
            await conn.exec_driver_sql(f"ALTER TABLE users DROP COLUMN {field}")
        await conn.exec_driver_sql("""
            INSERT INTO users (id, pocket_id_sub, is_admin, sso_display_name, seed_skill)
            VALUES (17, 'admin-uuid', 0, 'Legacy', 4)
        """)
        await run_sqlite_migrations(conn)
        await run_sqlite_migrations(conn)


async def test_transition_requires_fresh_identity_and_preserves_existing_player(
    monkeypatch,
):
    claims = {"sub": "admin-uuid", "iat": time.time()}

    async def verify(token):
        return claims if token == "signed" else None

    monkeypatch.setattr(middleware, "validate_pocket_id_token", verify)
    monkeypatch.setattr(middleware, "_fetch_user_by_id", middleware.get_user_by_id)
    auth = {"Authorization": "Bearer signed"}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url=ORIGIN, headers=HEADERS
    ) as client:
        assert (await client.get("/users", headers=auth)).status_code == 401
        assert (await client.get("/me", headers=auth)).json()["user"]["id"] == 17
        options = "/auth/register/options"
        assert (await client.post(options, headers=auth, json={})).status_code == 403
        claims["nonce"] = (await client.post("/auth/migration/nonce")).json()["nonce"]
        claims["iat"] -= 360
        assert (await client.post(options, headers=auth, json={})).status_code == 403
        claims["iat"] = time.time()
        challenge = (await client.post(options, headers=auth, json={})).json()
        credential = Authenticator().registration(challenge["publicKey"])
        result = await client.post(
            "/auth/register/verify",
            headers=auth,
            json={
                "challenge_id": challenge["challenge_id"],
                "credential": credential,
            },
        )
        assert result.status_code == 200, result.text
        assert (await client.get("/users")).status_code == 200
        cookie = client.cookies["miootz_session"]
        client.cookies.clear()
        assert (await client.get("/me", headers=auth)).status_code == 403
        monkeypatch.setattr(settings, "AUTH_MODE", "native")
        assert (await client.get("/me", headers=auth)).status_code == 401
        client.cookies.set("miootz_session", cookie)
        assert (await client.get("/me")).json()["user"]["id"] == 17
        assert (
            await client.patch(
                "/users/me",
                headers={"X-Miootz-User": "42"},
                json={"display_name": "Wrong"},
            )
        ).status_code == 409
        assert (
            await client.patch("/users/me", json={"display_name": "New name"})
        ).status_code == 200
        photo = io.BytesIO()
        Image.new("RGB", (800, 600)).save(photo, "PNG")
        assert (await client.put("/users/me/avatar", content=b"bad")).status_code == 422
        assert (
            await client.put("/users/me/avatar", content=photo.getvalue())
        ).status_code == 200
        avatar = await client.get("/users/17/avatar")
        assert Image.open(io.BytesIO(avatar.content)).size == (512, 384)
        assert (await client.delete("/users/me/avatar")).status_code == 200
        assert (await client.get("/users/17/avatar")).status_code == 404
    async with async_session() as db:
        user = (await db.scalars(select(User))).one()
        assert (
            user.id == 17 and user.seed_skill == 4 and user.display_name == "New name"
        )
        assert user.is_admin and user.has_passkey
