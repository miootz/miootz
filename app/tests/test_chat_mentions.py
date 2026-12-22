import json
from datetime import datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import Base, engine
from app.core.timeutil import utcnow
from app.models.chat import ChatMessage
from app.models.meetup import Attendance, Meetup
from app.models.user import User
from app.models.user_notification_preference import UserNotificationPreference
from app.models.web_push_subscription import WebPushSubscription
from app.services import web_push
from app.services.chat_mentions import mentioned_user_ids


@pytest.fixture(autouse=True)
async def setup_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSession(engine) as db:
        db.add_all([
            User(id=1, pocket_id_sub="a", sso_display_name="Admin"),
            User(id=2, pocket_id_sub="p1", sso_display_name="Alex"),
            User(id=3, pocket_id_sub="p2", sso_display_name="Al"),
            User(id=4, pocket_id_sub="p3", sso_display_name="Sam"),
            Meetup(id=1, start_time=datetime(2026, 1, 1), location="Pitch"),
        ])
        await db.flush()
        db.add_all(Attendance(meetup_id=1, user_id=uid, status="confirmed", joined_at=utcnow()) for uid in range(1, 5))
        await db.commit()
    yield


def test_mention_matching_is_case_insensitive_and_boundary_aware():
    members = [(2, "Alex"), (3, "Al"), (4, "Sam")]
    assert mentioned_user_ids("@alex hi", members) == {2}
    assert mentioned_user_ids("@AL!", members) == {3}
    assert mentioned_user_ids("@Sam and @alex", members) == {2, 4}
    assert mentioned_user_ids("email@alex.com", members) == {2}  # boundary is after name only
    assert mentioned_user_ids("no mention", members) == set()


async def test_mention_bypasses_chat_preference(monkeypatch):
    monkeypatch.setattr(web_push.settings, "VAPID_PRIVATE_KEY", "private")
    monkeypatch.setattr(web_push.settings, "VAPID_PUBLIC_KEY", "public")
    sent = []
    monkeypatch.setattr(web_push, "_send_one", lambda sub, data: sent.append((sub.user_id, json.loads(data))))
    async with AsyncSession(engine) as db:
        db.add_all(WebPushSubscription(user_id=uid, endpoint=f"https://e/{uid}", p256dh="k", auth="a") for uid in (2, 3, 4))
        db.add_all([
            UserNotificationPreference(user_id=2, category="chat", enabled=False),
            UserNotificationPreference(user_id=3, category="chat", enabled=False),
            UserNotificationPreference(user_id=4, category="mentions", enabled=False),
        ])
        db.add(ChatMessage(meetup_id=1, user_id=1, message="@Alex @Sam ping"))
        await db.commit()
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload
        message = await db.scalar(select(ChatMessage).options(selectinload(ChatMessage.user)))
        await web_push.notify_meetup_chat_recipients(db, message)
    by_uid = {uid: p for uid, p in sent}
    assert by_uid[2]["title"] == "Admin"
    assert by_uid[2]["body"] == "@Alex @Sam ping"
    assert by_uid[2]["tag"] == "meetup-chat-mention-1"
    assert 4 not in by_uid  # mentions opted out
    assert 3 not in by_uid  # chat opted out, not mentioned
