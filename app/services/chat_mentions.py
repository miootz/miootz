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
    """Longest-name-first, non-overlapping matches.

    Boundaries: a name must not be followed by a word character (so `@Al`
    does not match `@Alex`), and a following period is allowed only when it
    is not an email domain separator (`@bob@example.com` must not mention bob,
    while `Thanks @Alex.` must mention Alex).
    """
    ids: set[int] = set()
    consumed: list[tuple[int, int]] = []
    for uid, name in sorted(members, key=lambda m: -len(m[1])):
        pattern = rf"@{re.escape(name)}(?![\w])(?!\.(?=\w))"
        for match in re.finditer(pattern, message, re.IGNORECASE):
            span = match.span()
            if any(start < span[1] and span[0] < end for start, end in consumed):
                continue  # already claimed by a longer name
            consumed.append(span)
            ids.add(uid)
    return ids
