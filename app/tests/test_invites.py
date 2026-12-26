"""Tests for creating players and native enrollment links."""

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.main import app
from app.core.config import settings
from app.core.database import Base, engine, async_session
from app.models.auth import AuthLink
from app.models.user import User
from app.services.native_auth import create_session, token_hash


@pytest.fixture
async def accounts(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MODE", "native")
    monkeypatch.setattr(settings, "PUBLIC_APP_URL", "https://app.test")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    async with async_session() as db:
        admin = User(name="Admin", is_admin=True)
        player = User(name="Player")
        enrolled = User(name="Enrolled", webauthn_user_handle="known-handle")
        guest = User(name="Guest", is_guest=True)
        db.add_all([admin, player, enrolled, guest])
        await db.flush()
        _, admin_token = await create_session(db, admin.id)
        _, player_token = await create_session(db, player.id)
        ids = {"admin": admin.id, "player": player.id, "enrolled": enrolled.id, "guest": guest.id}
        await db.commit()
        return ids, admin_token, player_token


def client(token):
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="https://app.test",
        cookies={"miootz_session": token},
        headers={"Origin": "https://app.test", "X-Miootz": "1"},
    )


async def test_admin_creates_player_and_validates_rating(accounts):
    _, admin_token, _ = accounts
    async with client(admin_token) as ac:
        for index, skill in enumerate((None, 0.5, 3.5)):
            result = await ac.post(
                "/users", json={"first_name": "New", "last_name": f"Player {index}", "calculated_skill": skill}
            )
            assert result.status_code == 200, result.text
            assert result.json()["display_name"] == f"New Player {index}"
            assert result.json()["is_guest"] is False
            assert result.json()["has_passkey"] is False
            assert result.json()["seed_skill"] == skill
        assert (await ac.post("/users", json={"first_name": "", "last_name": "Player"})).status_code == 422
        assert (await ac.post("/users", json={"first_name": "New", "calculated_skill": 2.25})).status_code == 422


async def test_non_admin_cannot_create_players_or_view_links(accounts):
    _, _, player_token = accounts
    async with client(player_token) as ac:
        assert (await ac.post("/users", json={"first_name": "New"})).status_code == 403
        assert (await ac.get("/invites/admin/list")).status_code == 403


async def test_native_account_links_are_single_use_capabilities(accounts):
    ids, admin_token, _ = accounts
    async with client(admin_token) as ac:
        invite = await ac.post(f"/users/{ids['player']}/invite")
        assert invite.status_code == 200, invite.text
        raw = invite.json()["token"]
        assert invite.json()["invite_link"].endswith("/welcome#t=" + raw)
        history = await ac.get("/invites/admin/list")
        assert history.json()[0]["user_id"] == ids["player"]
        assert history.json()[0]["purpose"] == "invite"
        assert raw not in history.text and token_hash(raw) not in history.text

        recovery = await ac.post(f"/users/{ids['player']}/recover")
        assert recovery.status_code == 200, recovery.text
        async with async_session() as db:
            assert await db.get(AuthLink, raw) is None
            assert (await db.get(AuthLink, token_hash(raw))).consumed_at
        assert (await ac.post("/auth/link/preview", json={"token": raw})).status_code == 400
        assert (await ac.patch(f"/users/{ids['player']}", json={"disabled": True})).status_code == 200
        preview = await ac.post("/auth/link/preview", json={"token": recovery.json()["token"]})
        assert preview.status_code == 400


async def test_link_issuance_excludes_enrolled_admin_guest_and_missing_player(accounts):
    ids, admin_token, _ = accounts
    async with client(admin_token) as ac:
        assert (await ac.post(f"/users/{ids['enrolled']}/invite")).status_code == 409
        assert (await ac.post(f"/users/{ids['admin']}/recover")).status_code == 403
        assert (await ac.post(f"/users/{ids['guest']}/invite")).status_code == 403
        assert (await ac.post("/users/9999/invite")).status_code == 404
