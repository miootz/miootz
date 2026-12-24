"""Authentication boundaries for native sessions and the isolated demo."""

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.api import middleware
from app.api.main import app
from app.core.config import Settings, settings
from app.core.database import Base, async_session, engine
from app.models.user import User
from app.services.native_auth import create_session

DEFAULT_DEMO_RESOLVER = middleware.resolve_demo_user
ORIGIN = "https://app.test"


@pytest.fixture
async def accounts(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MODE", "native")
    monkeypatch.setattr(settings, "PUBLIC_APP_URL", ORIGIN)
    monkeypatch.setattr(settings, "WEBAUTHN_RP_ID", "")
    monkeypatch.setattr(settings, "WEBAUTHN_AUTH_ORIGIN", "")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    async with async_session() as db:
        player = User(name="Player")
        admin = User(name="Admin", is_admin=True)
        db.add_all([player, admin])
        await db.flush()
        _, player_token = await create_session(db, player.id)
        _, admin_token = await create_session(db, admin.id)
        await db.commit()
        return {"player": (player.id, player_token), "admin": (admin.id, admin_token)}


async def test_native_sessions_resolve_local_roles_and_reject_account_switch(accounts):
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client:
        assert (await client.get("/me")).status_code == 401
        for role, expected_admin in (("player", False), ("admin", True)):
            user_id, token = accounts[role]
            client.cookies.set("miootz_session", token)
            result = await client.get("/me")
            assert result.status_code == 200
            assert result.json()["user"]["id"] == user_id
            assert result.json()["is_admin"] is expected_admin
            assert (await client.get("/me", headers={"X-Miootz-User": "999"})).status_code == 409


async def test_native_rejects_bearer_and_query_tokens_even_with_demo_resolver(accounts, monkeypatch):
    async def forbidden_resolver(db, token):
        raise AssertionError("Native mode must not consult the demo resolver")

    monkeypatch.setattr(middleware, "resolve_demo_user", forbidden_resolver)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client:
        assert (await client.get("/me", headers={"Authorization": "Bearer admin"})).status_code == 401
        assert (await client.get("/me?access_token=admin")).status_code == 401
        assert (await client.get("/meetups/1/chat/events?access_token=admin")).status_code == 401


async def test_native_requires_origin_and_header_for_mutations(accounts):
    _, token = accounts["player"]
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url=ORIGIN, cookies={"miootz_session": token}
    ) as client:
        body = {"primary_specialty": "ATT"}
        assert (await client.patch("/users/me", json=body)).status_code == 403
        assert (await client.patch("/users/me", json=body, headers={"Origin": ORIGIN})).status_code == 403
        assert (await client.patch("/users/me", json=body, headers={"Origin": "https://elsewhere.test", "X-Miootz": "1"})).status_code == 403
        assert (await client.patch("/users/me", json=body, headers={"Origin": ORIGIN, "X-Miootz": "1"})).status_code == 200


async def test_public_capabilities_and_retired_routes(accounts):
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client:
        assert (await client.get("/health")).json() == {"status": "ok"}
        assert (await client.get("/meetups/plus-one/nonexistent-token")).status_code == 404
        assert (await client.get("/meetups")).status_code == 401
        client.cookies.set("miootz_session", accounts["admin"][1])
        assert (await client.get("/invites/status")).status_code == 404
        result = await client.post("/auth/migration/nonce", headers={"Origin": ORIGIN, "X-Miootz": "1"})
        assert result.status_code == 404


async def test_demo_resolver_is_required_and_only_demo_streams_accept_query_tokens(accounts, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MODE", "demo")
    probe = FastAPI()
    probe.add_middleware(middleware.AuthMiddleware)

    @probe.get("/me")
    @probe.get("/data/events")
    async def identity(request: Request):
        return {"id": request.state.user.id, "is_admin": request.state.is_admin}

    async with AsyncClient(transport=ASGITransport(app=probe), base_url=ORIGIN) as client:
        monkeypatch.setattr(middleware, "resolve_demo_user", DEFAULT_DEMO_RESOLVER)
        assert (await client.get("/me", headers={"Authorization": "Bearer admin"})).status_code == 401

        async def resolve(db, token):
            return await db.get(User, accounts["admin"][0]) if token == "admin" else None

        monkeypatch.setattr(middleware, "resolve_demo_user", resolve)
        assert (await client.get("/me?access_token=admin")).status_code == 401
        result = await client.get("/me", headers={"Authorization": "Bearer admin"})
        assert result.json() == {"id": accounts["admin"][0], "is_admin": True}
        result = await client.get("/data/events?access_token=admin")
        assert result.json() == {"id": accounts["admin"][0], "is_admin": True}


def test_transition_mode_is_rejected():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, AUTH_MODE="transition")
