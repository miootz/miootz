import asyncio
import io
import secrets
from datetime import datetime

from PIL import Image, ImageOps
from fastapi import Response
from typing import Any

from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import delete, update, text, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_admin
from app.api.rate_limit import limiter
from app.api.display_names import ensure_unique_display_name
from app.core.config import settings
from app.core.database import get_db
from app.models.game_template import GameTemplate
from app.models.game_template_subscription import GameTemplateSubscription
from app.models.user import User, UserAvatar
from app.models.user_notification_preference import (
    NOTIFICATION_CATEGORIES,
    UserNotificationPreference,
)
from app.models.web_push_subscription import WebPushSubscription
from app.schemas.user import SPECIALTY_OPTIONS, UserProfileUpdate
from app.models.auth import AuthLink, AuthSession, AuthChallenge
from app.services.native_auth import issue_link, require_recent_auth, relying_party
from app.models.match import MatchSubstitution, MeetupMatch
from app.models.match_goal import MatchGoal
from app.models.meetup import Attendance, MatchScore, Meetup
from app.models.award import WeatherHeroAward
from app.models.rating import Rating
from app.services import player_attributes as player_attributes_service
from app.services import rankings_service
from app.services.web_push import send_test_push
from app.services.stats_service import get_user_statistics
from app.services.skill_service import (
    blend_skill,
    get_rating_breakdown,
    refresh_player_skills,
    update_user_calculated_skill,
)
from app.services.rating_settings import get_rating_settings, selected_rating
from app.services.rating_windows import meetup_end_time, utc_now
from app.services.template_subscriptions import user_wants_template_notifications
from app.services.audit import log_action
from pydantic import BaseModel, ConfigDict, Field
from app.core.timeutil import utcnow

router = APIRouter(prefix="/users", tags=["users"])


class AdminUserCreate(BaseModel):
    first_name: str = Field(..., min_length=1, max_length=80)
    last_name: str = Field("", max_length=80)
    calculated_skill: float | None = Field(None, ge=0.5, le=5, multiple_of=0.5)


@router.post("")
async def admin_create_user(
    body: AdminUserCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Create a new user account (admin only). Enrollment is a separate step."""
    first_name = body.first_name.strip()
    last_name = body.last_name.strip()
    if not first_name:
        raise HTTPException(
            status_code=400, detail="A display name is required"
        )

    display_name = f"{first_name} {last_name}".strip()
    await ensure_unique_display_name(db, display_name)
    user = User(
        name=display_name,
        seed_skill=body.calculated_skill,
        calculated_skill=body.calculated_skill,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    log_action(
        request,
        "user",
        "user.created",
        f"Created user '{user.display_name}'",
    )

    return {
        "id": user.id,
        "is_guest": user.is_guest,
        "display_name": user.name,
        "username": None,
        "avatar_url": user.avatar_url,
        "calculated_skill": user.calculated_skill,
        "seed_skill": user.seed_skill,
        "pac": user.pac,
        "dri": user.dri,
        "primary_specialty": user.primary_specialty,
        "secondary_specialty": user.secondary_specialty,
        "is_admin": user.is_admin,
        "has_passkey": False,
        "disabled_at": None,
    }


async def _account_link(db: AsyncSession, request: Request, user_id: int, purpose: str):
    if settings.AUTH_MODE == "demo":
        raise HTTPException(403, "Real account links are unavailable in demo.")
    await db.execute(text("BEGIN IMMEDIATE"))
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(404, "User not found")
    if purpose == "invite" and user.has_passkey:
        raise HTTPException(409, "This player already has an account. Use recovery instead.")
    if user.is_admin or user.is_guest:
        raise HTTPException(403, "Use the server CLI for administrators. Guests cannot enroll.")
    await require_recent_auth(db, request)
    try:
        token, expires_at = await issue_link(db, user.id, purpose)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    log_action(request, "user", f"user.{purpose}_generated", f"Generated {purpose} link for player {user.id}")
    return {"token": token, "invite_link": f"{relying_party()[1]}/welcome#t={token}",
            "expires_at": expires_at.isoformat() + "Z"}


@router.post("/{user_id}/invite")
@limiter.limit("20 per minute")
async def admin_generate_invite(
    user_id: int, request: Request, db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
):
    return await _account_link(db, request, user_id, "invite")


@router.post("/{user_id}/recover")
@limiter.limit("5 per minute")
async def admin_recover_user(
    user_id: int, request: Request, db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
):
    return await _account_link(db, request, user_id, "recovery")


def get_current_user(request: Request) -> User:
    user = request.state.user
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated"
        )
    return user


@router.get("/me")
async def get_my_profile(
    request: Request, current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Same identity payload as `GET /me` minus admin flags (use `/me` for full auth context)."""
    return {
        "user": {
            "id": current_user.id,
            "is_guest": current_user.is_guest,
            "display_name": current_user.display_name,
            "avatar_url": current_user.avatar_url,
            "calculated_skill": selected_rating(
                current_user, (await get_rating_settings(db)).computed_scores
            ),
            "primary_specialty": current_user.primary_specialty,
            "secondary_specialty": current_user.secondary_specialty,
            "is_admin": getattr(request.state, "is_admin", False),
        },
    }


class GameTemplateSubscriptionPatch(BaseModel):
    notifications_enabled: bool


@router.get("/me/game-template-subscriptions")
async def list_my_game_template_subscriptions(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Active templates with effective notification preference (default on; explicit row can opt out)."""
    result = await db.execute(
        select(GameTemplate)
        .where(GameTemplate.is_active.is_(True))
        .order_by(GameTemplate.name.asc())
    )
    templates = result.scalars().all()
    items = []
    for t in templates:
        want = await user_wants_template_notifications(db, current_user.id, t.id)
        items.append(
            {
                "game_template_id": t.id,
                "name": t.name,
                "notifications_enabled": want,
            }
        )
    return {"items": items}


@router.patch("/me/game-template-subscriptions/{template_id}")
async def patch_my_game_template_subscription(
    template_id: int,
    body: GameTemplateSubscriptionPatch,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    tmpl = await db.get(GameTemplate, template_id)
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found")
    r = await db.execute(
        select(GameTemplateSubscription).where(
            GameTemplateSubscription.user_id == current_user.id,
            GameTemplateSubscription.game_template_id == template_id,
        )
    )
    row = r.scalar_one_or_none()
    if body.notifications_enabled:
        if row:
            await db.delete(row)
    else:
        if row:
            row.notifications_enabled = False
        else:
            db.add(
                GameTemplateSubscription(
                    user_id=current_user.id,
                    game_template_id=template_id,
                    notifications_enabled=False,
                )
            )
    await db.commit()
    return {
        "status": "ok",
        "game_template_id": template_id,
        "notifications_enabled": body.notifications_enabled,
    }


@router.patch("/me")
async def update_profile(
    request: Request,
    update_data: UserProfileUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    user = await db.get(User, current_user.id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    dumped = update_data.model_dump(exclude_unset=True)

    if "display_name" in dumped:
        name = (dumped.pop("display_name") or "").strip()
        if not name:
            raise HTTPException(422, "A display name is required.")
        await ensure_unique_display_name(db, name, exclude_id=user.id)
        user.name = name

    for key, value in dumped.items():
        if key in ("primary_specialty", "secondary_specialty") and value == "":
            value = None
        setattr(user, key, value)

    await db.commit()
    await db.refresh(user)

    return {"message": "Profile updated successfully"}


def _avatar_jpeg(raw: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > 20_000_000:
                raise HTTPException(413, "Image dimensions are too large.")
            image.thumbnail((512, 512))
            photo = ImageOps.exif_transpose(image).convert("RGB")
            output = io.BytesIO()
            photo.save(output, "JPEG", quality=86)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "Upload a valid JPEG, PNG or WebP image.") from exc


@router.put("/me/avatar")
@limiter.limit("5 per minute")
async def upload_avatar(request: Request, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(get_current_user)):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 5 * 1024 * 1024:
            raise HTTPException(413, "Choose an image up to 5 MB.")
        raw.extend(chunk)
    jpeg = await asyncio.to_thread(_avatar_jpeg, bytes(raw))
    user = await db.get(User, current_user.id)
    await db.merge(UserAvatar(user_id=user.id, jpeg=jpeg))
    user.avatar_version = secrets.token_hex(8)
    await db.commit()
    return {"avatar_url": user.avatar_url}


@router.delete("/me/avatar")
async def remove_avatar(db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(get_current_user)):
    await db.execute(delete(UserAvatar).where(UserAvatar.user_id == current_user.id))
    await db.execute(update(User).where(User.id == current_user.id).values(avatar_version=""))
    await db.commit()
    return {"avatar_url": None}


@router.get("/{user_id}/avatar")
async def avatar(user_id: int, db: AsyncSession = Depends(get_db)):
    photo = await db.get(UserAvatar, user_id)
    if not photo:
        raise HTTPException(404)
    return Response(photo.jpeg, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


class PushSubscriptionIn(BaseModel):
    endpoint: str
    keys: dict[str, str]


def _validate_push_endpoint(endpoint: str) -> None:
    """Reject push endpoints outside the configured host allowlist.

    The server POSTs a VAPID-signed request to this URL, so an arbitrary
    endpoint is a blind SSRF to the internal network.
    """
    from urllib.parse import urlparse

    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Invalid push endpoint")
    host = parsed.hostname.lower()
    allowed = [
        h.strip().lower()
        for h in settings.PUSH_ENDPOINT_HOSTS.split(",")
        if h.strip()
    ]
    if not any(
        host == h.lstrip(".") or host.endswith(h) for h in allowed
    ):
        raise HTTPException(
            status_code=400,
            detail="Push endpoint host not allowed",
        )


@router.get("/me/push/config")
async def push_config(_: User = Depends(get_current_user)):
    """VAPID public key for `PushManager.subscribe` (null if Web Push is disabled)."""
    return {
        "publicKey": settings.VAPID_PUBLIC_KEY or None,
    }


@router.post("/me/push/test")
@limiter.limit("3 per minute")
async def test_my_push(
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict[str, int]:
    if not settings.VAPID_PUBLIC_KEY or not settings.VAPID_PRIVATE_KEY:
        raise HTTPException(status_code=503, detail="Web Push is not configured on the server")
    return await send_test_push(db, admin.id)


@router.post("/me/push/subscription")
async def save_push_subscription(
    body: PushSubscriptionIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not settings.VAPID_PUBLIC_KEY or not settings.VAPID_PRIVATE_KEY:
        raise HTTPException(
            status_code=503, detail="Web Push is not configured on the server"
        )
    p256dh = body.keys.get("p256dh")
    auth = body.keys.get("auth")
    if not p256dh or not auth:
        raise HTTPException(status_code=400, detail="Missing p256dh or auth key")

    _validate_push_endpoint(body.endpoint)

    result = await db.execute(
        select(WebPushSubscription).where(WebPushSubscription.endpoint == body.endpoint)
    )
    row = result.scalar_one_or_none()
    if row:
        if row.user_id != current_user.id:
            raise HTTPException(
                status_code=409,
                detail="This push endpoint is already registered to another account",
            )
        row.p256dh = p256dh
        row.auth = auth
    else:
        db.add(
            WebPushSubscription(
                user_id=current_user.id,
                endpoint=body.endpoint,
                p256dh=p256dh,
                auth=auth,
            )
        )
    await db.commit()
    return {"status": "ok"}


@router.delete("/me/push/subscription")
async def delete_push_subscriptions(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Deprecated — use DELETE /me/push/subscriptions/{id} to remove individual devices."""
    await db.execute(
        delete(WebPushSubscription).where(
            WebPushSubscription.user_id == current_user.id
        )
    )
    await db.commit()
    return {"status": "ok"}


@router.get("/me/push/subscriptions")
async def list_push_subscriptions(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all registered push devices for the current user."""
    result = await db.execute(
        select(WebPushSubscription)
        .where(WebPushSubscription.user_id == current_user.id)
        .order_by(WebPushSubscription.created_at.desc())
    )
    subs = result.scalars().all()
    return {
        "items": [
            {
                "id": sub.id,
                "endpoint": sub.endpoint,
                "created_at": sub.created_at.isoformat(),
            }
            for sub in subs
        ]
    }


@router.delete("/me/push/subscriptions/{subscription_id}")
async def delete_push_subscription(
    subscription_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Remove a specific push device."""
    sub = await db.get(WebPushSubscription, subscription_id)
    if not sub or sub.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Subscription not found")
    await db.delete(sub)
    await db.commit()
    return {"status": "ok"}


class NotificationPreferencePatch(BaseModel):
    enabled: bool


@router.get("/me/notification-preferences")
async def list_notification_preferences(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all notification categories with current enabled state (missing row = enabled)."""
    result = await db.execute(
        select(UserNotificationPreference).where(
            UserNotificationPreference.user_id == current_user.id
        )
    )
    explicit = {row.category: row.enabled for row in result.scalars().all()}
    items = []
    for cat in NOTIFICATION_CATEGORIES:
        items.append(
            {
                "category": cat,
                "enabled": explicit.get(cat, True),
            }
        )
    return {"items": items}


@router.patch("/me/notification-preferences/{category}")
async def patch_notification_preference(
    category: str,
    body: NotificationPreferencePatch,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if category not in NOTIFICATION_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Unknown category: {category}")
    r = await db.execute(
        select(UserNotificationPreference).where(
            UserNotificationPreference.user_id == current_user.id,
            UserNotificationPreference.category == category,
        )
    )
    row = r.scalar_one_or_none()
    if body.enabled:
        # Opt back in: delete explicit row (default is enabled)
        if row:
            await db.delete(row)
    else:
        # Opt out: create or set to disabled
        if row:
            row.enabled = False
        else:
            db.add(
                UserNotificationPreference(
                    user_id=current_user.id,
                    category=category,
                    enabled=False,
                )
            )
    await db.commit()
    return {
        "status": "ok",
        "category": category,
        "enabled": body.enabled,
    }


class AdminUserListOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    is_guest: bool
    display_name: str | None = None
    username: str | None = None
    avatar_url: str | None = None
    calculated_skill: float | None = None
    seed_skill: float | None = None
    pac: float | None = None
    dri: float | None = None
    sho_override: float | None = None
    pas_override: float | None = None
    def_override: float | None = None
    primary_specialty: SPECIALTY_OPTIONS | None = None
    secondary_specialty: SPECIALTY_OPTIONS | None = None
    is_admin: bool = False
    has_passkey: bool = False
    disabled_at: datetime | None = None


class AdminUserUpdate(BaseModel):
    calculated_skill: float | None = Field(None, ge=0, le=5)
    seed_skill: float | None = Field(None, ge=0, le=5)
    pac: float | None = Field(None, ge=1, le=5)
    dri: float | None = Field(None, ge=1, le=5)
    sho_override: float | None = Field(None, ge=1, le=5)
    pas_override: float | None = Field(None, ge=1, le=5)
    def_override: float | None = Field(None, ge=1, le=5)
    primary_specialty: SPECIALTY_OPTIONS | None = None
    secondary_specialty: SPECIALTY_OPTIONS | None = None
    is_admin: bool | None = None
    disabled: bool | None = None
    display_name: str | None = None


def _user_out(user: User, computed_scores: bool) -> dict[str, Any]:
    return {
        **AdminUserListOut.model_validate(user).model_dump(),
        "calculated_skill": selected_rating(user, computed_scores),
        "username": user.username,
    }


@router.get("")
async def list_users_admin(
    q: str | None = None,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
):
    """List players for the admin UI (search + pagination)."""
    stmt = select(User)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                User.name.ilike(like),
                User.username.ilike(like),
            )
        )
    total = (
        await db.execute(
            select(func.count()).select_from(stmt.subquery())
        )
    ).scalar()
    total = total or 0
    rows = (
        (
            await db.execute(
                stmt.order_by(User.name.asc(), User.id.asc())
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    settings = await get_rating_settings(db)
    return {"items": [_user_out(u, settings.computed_scores) for u in rows], "total": total}


@router.get("/{user_id}/history")
async def admin_get_player_history(
    user_id: int,
    request: Request,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    history_only: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Player detail payload: profile + stats + paginated attendance history.

    Admins see anyone; a member may view their own history (self-profile)."""
    if not getattr(request.state, "is_admin", False) and current_user.id != user_id:
        raise HTTPException(status_code=403, detail="Admin only")
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    total = (
        await db.execute(
            select(func.count(Attendance.id)).where(Attendance.user_id == user_id)
        )
    ).scalar()
    total = total or 0

    res = (
        await db.execute(
            select(Attendance, Meetup)
            .join(Meetup, Meetup.id == Attendance.meetup_id)
            .where(Attendance.user_id == user_id)
            .order_by(Meetup.start_time.desc())
            .limit(limit)
            .offset(offset)
        )
    )
    att_rows = res.all()

    meetup_ids = [m.id for _, m in att_rows]
    score_map: dict[tuple[int, str], int] = {}
    rating_map: dict[int, float] = {}
    if meetup_ids and not history_only:
        scores = await db.execute(
            select(MatchScore).where(
                MatchScore.meetup_id.in_(meetup_ids),
                MatchScore.player_id == user_id,
            )
        )
        score_map = {
            (s.meetup_id, s.type): s.score for s in scores.scalars().all()
        }
    if meetup_ids:
        ratings = await db.execute(
            select(Rating.meetup_id, func.avg(Rating.score))
            .where(
                Rating.meetup_id.in_(meetup_ids),
                Rating.ratee_id == user_id,
                Rating.score.between(1, 5),
            )
            .group_by(Rating.meetup_id)
        )
        rating_map = {
            mid: round(float(avg), 2) for mid, avg in ratings.all() if avg is not None
        }

    # Weather Hero state per meetup on this page, so admins can grant or
    # remove the award without leaving the player detail view.
    award_map: dict[int, dict] = {}
    if meetup_ids:
        awards = await db.execute(
            select(WeatherHeroAward).where(
                WeatherHeroAward.user_id == user_id,
                WeatherHeroAward.granted_meetup_id.in_(meetup_ids),
            )
        )
        for award in awards.scalars().all():
            entry = award_map.setdefault(
                award.granted_meetup_id,
                {"granted": False, "used": False, "tombstoned": False},
            )
            entry["granted"] = True
            if award.used_at is not None:
                entry["used"] = True
            if award.admin_removed_at is not None:
                entry["tombstoned"] = True

    items = []
    metrics_map = await rankings_service.get_user_meetup_metrics(
        db, user_id, meetup_ids
    )
    for att, m in att_rows:
        pm = metrics_map.get(m.id, {k: 0 for k in rankings_service.METRIC_KEYS})
        items.append(
            {
                "meetup_id": m.id,
                "start_time": m.start_time.isoformat(),
                "location": m.location,
                "status": att.status,
                "previous_status": att.previous_status,
                "joined_at": att.joined_at.isoformat(),
                "score_team": score_map.get((m.id, "team")),
                "score_individual": score_map.get((m.id, "individual")),
                "rating_avg": rating_map.get(m.id),
                "weather_hero": award_map.get(m.id, {"granted": False, "used": False, "tombstoned": False}),
                "metrics": {
                    **pm,
                    "win_rate": round(pm["wins"] / pm["matches"], 3)
                    if pm["matches"]
                    else 0.0,
                },
            }
        )

    history = {"items": items, "total": total}
    if history_only:
        return {"history": history}

    breakdown = await get_rating_breakdown(db, user_id)
    peer_value = breakdown["baseline"]["peer"] if breakdown else None
    streak_value = breakdown["miss_streak"] if breakdown else 0
    matches = list(
        await db.scalars(select(MeetupMatch).where(MeetupMatch.status == "completed"))
    )
    perf: dict[int, dict] = {}
    if matches:
        match_ids = [m.id for m in matches]
        goals_by_match: dict[int, list] = defaultdict(list)
        for goal in await db.scalars(
            select(MatchGoal).where(
                MatchGoal.match_id.in_(match_ids), MatchGoal.deleted_at.is_(None)
            )
        ):
            goals_by_match[goal.match_id].append(goal)
        subbed = set(
            await db.scalars(
                select(MatchSubstitution.match_id).where(
                    MatchSubstitution.clock_secs.is_not(None)
                )
            )
        )
        raw = player_attributes_service.attribute_evidence_by_meetup(
            matches, goals_by_match, subbed
        )
        meetups_all = {
            m.id: m
            for m in await db.scalars(select(Meetup).where(Meetup.skipped.is_(False)))
            if meetup_end_time(m) <= utc_now()
        }
        full_combined = player_attributes_service.combine_attribute_evidence(
            meetups_all, raw
        )
        scores_full = {
            key: evidence["score"]
            for key, evidence in player_attributes_service.effective_player_attributes(
                user, full_combined.get(user_id, {})
            ).items()
            if evidence.get("score") is not None
        }
        scores_full.update(player_attributes_service.pace_and_dribbling(user))
        adj_value = (
            breakdown["peer_adjustment"]["value"]
            if breakdown and breakdown.get("peer_adjustment")
            else None
        )
        current_pre = blend_skill(
            user.seed_skill,
            peer_value,
            scores_full,
            streak_value,
            peer_adjustment=adj_value,
            round_result=False,
        )
        for mid in meetup_ids:
            row = raw.get(mid, {}).get(str(user_id), {})
            ex_combined = player_attributes_service.combine_attribute_evidence(
                {k: v for k, v in meetups_all.items() if k != mid},
                {k: v for k, v in raw.items() if k != mid},
            )
            scores_ex = {
                key: evidence["score"]
                for key, evidence in player_attributes_service.effective_player_attributes(
                    user, ex_combined.get(user_id, {})
                ).items()
                if evidence.get("score") is not None
            }
            scores_ex.update(player_attributes_service.pace_and_dribbling(user))
            skill_ex = blend_skill(
                user.seed_skill,
                peer_value,
                scores_ex,
                streak_value,
                peer_adjustment=adj_value,
                round_result=False,
            )
            perf[mid] = {
                "goals": row.get("sho", {}).get("count", 0),
                "assists": row.get("pas", {}).get("count", 0),
                "cleansheets": row.get("def", {}).get("count", 0),
                "perf_effect": (
                    round(current_pre - skill_ex, 2)
                    if current_pre is not None and skill_ex is not None
                    else None
                ),
            }
    for item in items:
        item.update(
            perf.get(
                item["meetup_id"],
                {"goals": 0, "assists": 0, "cleansheets": 0, "perf_effect": None},
            )
        )

    stats = await get_user_statistics(db, user_id)
    return {
        "user": _user_out(user, stats["computed_scores"]),
        "stats": stats,
        "history": history,
    }


@router.get("/{user_id}/rating-breakdown")
async def get_player_rating_breakdown(
    user_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """How the player's current computed rating is derived, plus each recent
    meetup's influence on it. Admins see anyone; a member may view their own."""
    if not getattr(request.state, "is_admin", False) and current_user.id != user_id:
        raise HTTPException(status_code=403, detail="Admin only")
    breakdown = await get_rating_breakdown(db, user_id)
    if breakdown is None:
        raise HTTPException(status_code=404, detail="User not found")
    return breakdown


@router.patch("/{user_id}")
async def admin_update_user(
    user_id: int,
    body: AdminUserUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Update a user's profile fields (admin only)."""
    if body.disabled is not None or body.is_admin is not None:
        await db.execute(text("BEGIN IMMEDIATE"))
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    dumped = body.model_dump(exclude_unset=True)
    disabled = dumped.pop("disabled", None)
    if body.is_admin is None:
        dumped.pop("is_admin", None)
    role_change = body.is_admin is not None and body.is_admin != user.is_admin
    if role_change or (disabled is not None and disabled != bool(user.disabled_at)):
        if request.state.user.id == user_id:
            raise HTTPException(409, "You cannot revoke your own access.")
        if settings.AUTH_MODE != "demo":
            await require_recent_auth(db, request)
        if disabled is not None:
            user.disabled_at = utcnow() if disabled else None
        await db.execute(delete(AuthLink).where(AuthLink.user_id == user_id))
        await db.execute(delete(AuthChallenge).where(AuthChallenge.user_id == user_id))
        await db.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
        if disabled:
            await db.execute(delete(WebPushSubscription).where(WebPushSubscription.user_id == user_id))

    for key in ("primary_specialty", "secondary_specialty"):
        if key in dumped and dumped[key] == "":
            dumped[key] = None

    if "display_name" in dumped:
        val = (dumped.pop("display_name") or "").strip()
        user.name = val or None
        await ensure_unique_display_name(db, user.display_name, exclude_id=user.id)

    if "calculated_skill" in dumped:
        dumped.setdefault("seed_skill", dumped.pop("calculated_skill"))

    for key, value in dumped.items():
        setattr(user, key, value)

    rating_fields = {"seed_skill", "pac", "dri", "sho_override", "pas_override", "def_override"}
    if rating_fields & dumped.keys():
        await update_user_calculated_skill(db, user.id, commit=False)
    await db.commit()
    await db.refresh(user)
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True)))
    log_action(
        request,
        "user",
        "user.updated",
        f"Updated user '{user.name or user.id}' — changed: {changed}",
    )
    return {"message": "User updated successfully"}


@router.delete("/{user_id}")
async def admin_delete_user(
    user_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Delete a local player and associated data."""
    if user_id == request.state.user.id:
        raise HTTPException(409, "You cannot delete your own account.")
    if settings.AUTH_MODE != "demo":
        await require_recent_auth(db, request)
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    del_name = user.name or str(user.id)
    from app.services.deletes import delete_user_children

    await delete_user_children(db, user.id)
    await db.delete(user)
    await db.flush()
    await refresh_player_skills(db)
    await db.commit()
    log_action(
        request,
        "user",
        "user.deleted",
        f"Deleted user '{del_name}' from the app",
    )
    return {"message": "User deleted successfully"}


@router.get("/{user_id}/weather-hero/available")
async def get_available_weather_hero_awards(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Get the count of available (unused, non-tombstoned) Weather Hero awards for a user."""
    result = await db.execute(
        select(func.count(WeatherHeroAward.id)).where(
            WeatherHeroAward.user_id == user_id,
            WeatherHeroAward.used_at.is_(None),
            WeatherHeroAward.admin_removed_at.is_(None),
        )
    )
    count = result.scalar() or 0
    return {"available": count}


@router.post("/{user_id}/weather-hero/global")
async def grant_global_weather_hero(
    user_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Grant a global Weather Hero award to a user (not tied to any meetup)."""
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    try:
        db.add(WeatherHeroAward(user_id=user_id, granted_meetup_id=None))
        await db.commit()
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to grant award: {str(e)}")
    
    log_action(
        request,
        "user",
        "award.weather_hero_granted_global",
        f"Granted global Weather Hero award to {user.display_name}",
    )
    return {"granted": True}


@router.delete("/{user_id}/weather-hero/global")
async def remove_global_weather_hero(
    user_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Remove a global Weather Hero award from a user (not tied to any meetup)."""
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    result = await db.execute(
        select(WeatherHeroAward).where(
            WeatherHeroAward.user_id == user_id,
            WeatherHeroAward.granted_meetup_id.is_(None),
            WeatherHeroAward.used_at.is_(None),
            WeatherHeroAward.admin_removed_at.is_(None),
        ).limit(1)
    )
    award = result.scalars().first()
    if not award:
        raise HTTPException(status_code=404, detail="No available global Weather Hero award found")
    
    from datetime import timezone
    award.admin_removed_at = datetime.now(timezone.utc)
    await db.commit()
    
    log_action(
        request,
        "user",
        "award.weather_hero_removed_global",
        f"Removed global Weather Hero award from {user.display_name}",
    )
    return {"removed": True}
