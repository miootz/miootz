import pytest
from httpx import ASGITransport, AsyncClient

from app.api.main import app
from app.core.config import settings
from app.core.database import Base, engine, async_session
from app.models.user import User
from app.services.native_auth import create_session


@pytest.fixture
async def player_session(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MODE", "native")
    monkeypatch.setattr(settings, "PUBLIC_APP_URL", "https://app.test")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    async with async_session() as db:
        user = User(name="Test Player")
        db.add(user)
        await db.flush()
        _, token = await create_session(db, user.id)
        await db.commit()
        return user.id, token


async def test_profile_update_and_me_include_local_identity(player_session):
    user_id, token = player_session
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="https://app.test",
        cookies={"miootz_session": token},
        headers={"Origin": "https://app.test", "X-Miootz": "1"},
    ) as client:
        response = await client.patch(
            "/users/me", json={"primary_specialty": "ATT", "secondary_specialty": "MID"}
        )
        assert response.status_code == 200
        assert response.json()["message"] == "Profile updated successfully"
        me = (await client.get("/me")).json()["user"]
        assert me["id"] == user_id
        assert me["display_name"] == "Test Player"
        assert me["is_guest"] is False
        assert me["primary_specialty"] == "ATT"
        assert me["secondary_specialty"] == "MID"
        assert "pocket_id_sub" not in me
