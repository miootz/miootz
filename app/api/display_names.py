"""Shared display-name checks for chat mentions."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.models.user import User


async def ensure_unique_display_name(
    db: AsyncSession, name: str, exclude_id: int | None = None
) -> None:
    stmt = select(User).options(load_only(User.id, User.name, User.username))
    if exclude_id is not None:
        stmt = stmt.where(User.id != exclude_id)
    # SQLite lower() only handles ASCII. Include the same fallbacks as chat.
    key = name.casefold()
    if any(player.display_name.casefold() == key for player in await db.scalars(stmt)):
        raise HTTPException(
            409,
            f"The display name '{name}' is already taken. Please choose a unique name.",
        )
