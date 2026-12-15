"""Template meetups only accept player signups from the announce time onward."""

from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.main import app
from app.core.database import Base, async_session, engine
from app.models.game_template import GameTemplate
from app.models.meetup import Attendance, Meetup
from app.models.user import User

# Kickoff Wed 2026-12-16 18:00 UTC; template announces Tue 12:00 UTC, so
# signups for this meetup open Tue 2026-12-15 12:00.
MEETUP_START = datetime(2026, 12, 16, 18, 0)


@pytest.fixture
async def scheduled(monkeypatch):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    async with async_session() as db:
        template = GameTemplate(
            name="Weekly", timezone="UTC", weekday=2, hour=18, minute=0,
            announce_timezone="UTC", announce_weekday=1,
            announce_hour=12, announce_minute=0, location="Pitch",
        )
        meetup = Meetup(
            start_time=MEETUP_START, location="Pitch",
            min_players=1, max_players=5, game_template=template,
        )
        db.add_all([template, meetup, User(pocket_id_sub="p1-uuid")])
        await db.commit()
        meetup_id = meetup.id
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, meetup_id


def freeze(monkeypatch, when: datetime) -> None:
    naive = when.replace(tzinfo=None)
    monkeypatch.setattr("app.api.meetups.utcnow", lambda: naive)


async def test_member_cannot_join_before_signup_opens(scheduled, monkeypatch):
    client, meetup_id = scheduled
    freeze(monkeypatch, datetime(2026, 12, 15, 11, 0))
    response = await client.post(
        f"/meetups/{meetup_id}/join", headers={"Authorization": "Bearer p1"},
    )
    assert response.status_code == 403
    # The detail exposes the open instant so the UI can countdown to it.
    detail = await client.get(f"/meetups/{meetup_id}", headers={"Authorization": "Bearer p1"})
    assert detail.json()["signup_opens_at"] == "2026-12-15T12:00:00+00:00"
    async with async_session() as db:
        assert not (await db.scalars(select(Attendance))).all()


async def test_member_can_join_once_signup_opens(scheduled, monkeypatch):
    client, meetup_id = scheduled
    freeze(monkeypatch, datetime(2026, 12, 15, 12, 0))
    response = await client.post(
        f"/meetups/{meetup_id}/join", headers={"Authorization": "Bearer p1"},
    )
    assert response.json()["status"] == "confirmed"


async def test_admin_can_join_before_signup_opens(scheduled, monkeypatch):
    client, meetup_id = scheduled
    freeze(monkeypatch, datetime(2026, 12, 15, 11, 0))
    response = await client.post(
        f"/meetups/{meetup_id}/join", headers={"Authorization": "Bearer admin"},
    )
    assert response.json()["status"] == "confirmed"
