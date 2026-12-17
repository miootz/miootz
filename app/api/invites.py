import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_admin
from app.api.rate_limit import LIMIT_PUBLIC, limiter
from app.core.config import settings
from app.core.database import get_db
from app.models.invite import InviteToken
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
    """List invite tokens for the admin UI (newest first)."""
    result = await db.execute(
        select(InviteToken)
        .order_by(desc(InviteToken.created_at))
        .offset(offset)
        .limit(limit)
    )
    rows = result.scalars().all()
    base = settings.POCKET_ID_APP_URL.rstrip("/")
    return [
        {
            "token": r.token,
            "first_name": r.first_name,
            "last_name": r.last_name,
            "user_id": r.user_id,
            "created_at": r.created_at.isoformat(),
            "expires_at": r.expires_at.isoformat(),
            "used": r.used,
            "invite_link": f"{base}/st/{r.token}",
        }
        for r in rows
    ]
