from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_admin
from app.core.database import get_db
from app.models.auth import AuthLink
from app.models.user import User

router = APIRouter(prefix="/invites", tags=["invites"])


@router.get("/admin/list")
async def list_invites_admin(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """Only share metadata. A link is visible once, when issued."""
    rows = await db.execute(
        select(AuthLink, User)
        .join(User, User.id == AuthLink.user_id)
        .order_by(desc(AuthLink.created_at))
        .offset(offset)
        .limit(limit)
    )
    return [
        {
            "display_name": user.display_name,
            "user_id": link.user_id,
            "purpose": link.purpose,
            "created_at": link.created_at.isoformat() + "Z",
            "expires_at": link.expires_at.isoformat() + "Z",
            "used": link.consumed_at is not None,
        }
        for link, user in rows
    ]
