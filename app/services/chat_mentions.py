"""Resolve `@Name` chat mentions against a meetup's members.

Matching is case-insensitive, longest-name-first, and requires a word
boundary after the name so `@Al` does not match `@Alex`.
"""

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.meetup import Attendance
from app.models.user import User


async def meetup_members(db: AsyncSession, meetup_id: int) -> list[tuple[int, str]]:
    """(user_id, display_name) for current attendees, sender excluded later."""
    users = (await db.execute(
        select(User).join(Attendance, Attendance.user_id == User.id)
        .where(Attendance.meetup_id == meetup_id)
    )).scalars().unique().all()
    return [(u.id, u.display_name) for u in users if u.id]


def mentioned_user_ids(message: str, members: list[tuple[int, str]]) -> set[int]:
    ids: set[int] = set()
    for uid, name in sorted(members, key=lambda m: -len(m[1])):
        # `(?![\w.])` keeps emails like bob@example.com from mentioning bob.
        if re.search(rf"@{re.escape(name)}(?![\w.])", message, re.IGNORECASE):
            ids.add(uid)
    return ids
