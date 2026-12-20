import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_admin
from app.api.rate_limit import LIMIT_PUBLIC, limiter
from app.core.config import settings
from app.core.database import get_db
from app.models.invite import InviteToken
from app.models.auth import AuthLink
from app.models.user import User
from app.services.pocket_id_client import list_signup_tokens

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/invites", tags=["invites"])


@router.get("/status")
@limiter.limit(LIMIT_PUBLIC)
async def invite_status(
    request: Request,
    token: str = Query(min_length=1, max_length=150),
    db: AsyncSession = Depends(get_db),
):
    """Public redemption check for the welcome page — the token is the capability.

    Pocket ID has no post-signup redirect, so the welcome page polls this to
    learn when the invite was redeemed and can start the OIDC sign-in. The
    local `used` flag only flips on the user's first app login, so the
    redemption signal comes from Pocket ID's signup-token usage count.
    """
    if settings.AUTH_MODE != "transition":
        raise HTTPException(410, "Use a new Miootz invite.")
    invite = await db.get(InviteToken, token)
    if invite is None:
        raise HTTPException(status_code=404, detail="This invite link is not valid.")
    base = settings.POCKET_ID_APP_URL.rstrip("/")
    invite_link = f"{base}/st/{token}"
    if invite.used:
        return {"status": "redeemed", "invite_link": invite_link}
    # Newest-first + large limit: Pocket ID pages 20 oldest-first by default,
    # which would miss recent invites once more than 20 tokens exist.
    remote = await list_signup_tokens(newest_first=True, limit=100)
    match = next((t for t in remote if t.get("token") == token), None)
    if match is None:
        return {"status": "unknown", "invite_link": invite_link}
    if (match.get("usageCount") or 0) >= 1:
        return {"status": "redeemed", "invite_link": invite_link}
    return {"status": "pending", "invite_link": invite_link}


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
