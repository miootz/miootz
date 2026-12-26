import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.main import app
from app.core.database import Base, engine
from app.models.user import User


@pytest.fixture(autouse=True)
async def setup_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSession(engine) as db:
        db.add_all(
            [
                User(id=1, username="user-uuid", name="Alex"),
                User(id=2, username="other-uuid", name="Bob"),
            ]
        )
        await db.commit()
    yield


async def test_duplicate_display_name_is_rejected_case_insensitively():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.patch(
            "/users/me",
            headers={"Authorization": "Bearer user"},
            json={"display_name": "bob"},
        )
        assert r.status_code == 409
        assert "already taken" in r.json()["detail"]
        ok = await client.patch(
            "/users/me",
            headers={"Authorization": "Bearer user"},
            json={"display_name": "Alexander"},
        )
        assert ok.status_code == 200


async def test_username_fallback_cannot_be_duplicated_by_admin_or_member():
    async with AsyncSession(engine) as db:
        db.add(User(id=3, username="Émile"))
        await db.commit()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.patch(
            "/users/me",
            headers={"Authorization": "Bearer user"},
            json={"display_name": "émile"},
        )
        assert response.status_code == 409
        response = await client.post(
            "/users",
            headers={"Authorization": "Bearer admin"},
            json={"first_name": "ÉMILE", "last_name": "", "calculated_skill": 3},
        )
        assert response.status_code == 409, response.text
