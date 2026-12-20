import asyncio
import logging
import secrets
import time
from typing import Any

from fastapi import Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.core.config import settings
from app.services.native_auth import COOKIE_NAME, resolve_session
from app.core.database import async_session
from app.core.timeutil import utcnow
from app.models.invite import InviteToken
from app.models.user import User
from app.services.pocket_id_jwt import validate_pocket_id_token
from app.services.pocket_id_client import (
    SignupAuditUnavailable,
    _fetch_user_by_id,
    get_redeemed_signup_token,
    get_user_by_id,
)

logger = logging.getLogger(__name__)


async def _sync_sso_data(user: User, pocket_id_sub: str) -> None:
    """Sync SSO data from Pocket ID admin API into the local DB.

    Only refresh profiles still waiting for migration.
    """
    try:
        async with async_session() as db:
            sso_user = await get_user_by_id(pocket_id_sub)
            if sso_user is None:
                return
            user_groups = sso_user.get("userGroups", [])
            group_names = [
                g["name"]
                for g in user_groups
                if isinstance(g, dict) and isinstance(g.get("name"), str)
            ]
            display_name = sso_user.get("displayName")
            preferred_username = sso_user.get("preferredUsername") or sso_user.get(
                "username"
            )
            # Re-fetch the user row to avoid stale-state writes
            fresh = await db.get(User, user.id)
            if fresh is None or fresh.has_passkey:
                return
            changed = (
                fresh.sso_display_name != display_name
                or fresh.sso_preferred_username != preferred_username
                or fresh.sso_groups != group_names
            )
            if changed:
                fresh.sso_display_name = display_name
                fresh.sso_preferred_username = preferred_username
                fresh.sso_groups = group_names
            # Always stamp the sync time so the throttle clock advances even
            # when nothing changed (prevents retry storms on quiet accounts).
            fresh.sso_synced_at = utcnow()
            await db.commit()
    except Exception:
        logger.exception("SSO sync failed for sub=%s", pocket_id_sub)


#: Strong references to in-flight background SSO sync tasks so they are not
#: garbage-collected mid-flight (asyncio only keeps weak refs to tasks).
_pending_sso_syncs: set[asyncio.Task] = set()
_syncing_sso_subjects: set[str] = set()

#: Minimum interval between Pocket ID admin-API refreshes per active user.
_SSO_SYNC_INTERVAL_SECONDS = 5 * 60


def _background_sync_sso(user: User, pocket_id_sub: str) -> None:
    """Fire-and-forget throttled background SSO refresh (for existing users)."""
    if pocket_id_sub in _syncing_sso_subjects:
        return
    last = user.sso_synced_at
    if last is not None:
        try:
            if (utcnow() - last).total_seconds() < _SSO_SYNC_INTERVAL_SECONDS:
                return
        except TypeError:
            pass  # unexpected tz-aware legacy value — refresh instead of stalling
    task = asyncio.create_task(_sync_sso_data(user, pocket_id_sub))
    _pending_sso_syncs.add(task)
    _syncing_sso_subjects.add(pocket_id_sub)

    def finished(task: asyncio.Task) -> None:
        _pending_sso_syncs.discard(task)
        _syncing_sso_subjects.discard(pocket_id_sub)

    task.add_done_callback(finished)


async def _resolve_user_by_pocket_id_sub(
    db: AsyncSession, pocket_id_sub: str
) -> User | None:
    """Look up user by Pocket ID sub claim."""
    result = await db.execute(select(User).where(User.pocket_id_sub == pocket_id_sub))
    return result.scalar_one_or_none()


async def _link_existing_user_via_invite(
    db: AsyncSession, pocket_id_sub: str
) -> User | None:
    """Link the player recorded for a signup token Pocket ID issued to this subject."""
    pending = select(InviteToken.token).where(
        InviteToken.user_id.is_not(None), InviteToken.used.is_(False)
    )
    if await db.scalar(pending.limit(1)) is None:
        return None

    signup_token = await get_redeemed_signup_token(pocket_id_sub)
    if not signup_token:
        return None
    invite = await db.get(InviteToken, signup_token)
    if not invite or invite.user_id is None:
        return None

    sso_user = await get_user_by_id(pocket_id_sub)
    if sso_user is None:
        raise SignupAuditUnavailable
    if sso_user.get("disabled"):
        raise ValueError("This Pocket ID account is disabled.")

    # Competing sign-ins or outstanding invites must never replace an existing link.
    player = None
    if not invite.used:
        player = await db.scalar(
            update(User)
            .where(
                User.id == invite.user_id,
                User.pocket_id_sub.is_(None),
                User.webauthn_user_handle.is_(None),
                User.disabled_at.is_(None),
            )
            .values(
                pocket_id_sub=pocket_id_sub,
                sso_display_name=sso_user.get("displayName") or User.sso_display_name,
                sso_preferred_username=(
                    sso_user.get("preferredUsername")
                    or sso_user.get("username")
                    or User.sso_preferred_username
                ),
                sso_groups=[
                    group["name"]
                    for group in sso_user.get("userGroups", [])
                    if isinstance(group, dict) and isinstance(group.get("name"), str)
                ],
                sso_synced_at=utcnow(),
            )
            .returning(User)
        )
    if player is None:
        player = await _resolve_user_by_pocket_id_sub(db, pocket_id_sub)
        if player is None:
            raise ValueError(
                "This invite has already been claimed. Contact a Miootz admin."
            )
        return player

    invite.used = True
    invite.pocket_id_user_id = pocket_id_sub
    logger.info(
        "Linked existing player %d through a redeemed Pocket ID invite", player.id
    )
    return player


async def _resolve_legacy_user(db: AsyncSession, claims: dict) -> User:
    """Only existing players and verified outstanding v1 invites may migrate."""
    pocket_id_sub = claims.get("sub", "")

    # 1. Already linked
    user = await _resolve_user_by_pocket_id_sub(db, pocket_id_sub)
    if user:
        return user

    # 2. Link existing user via invite
    linked_user = await _link_existing_user_via_invite(db, pocket_id_sub)
    if linked_user:
        return linked_user

    raise ValueError("No matching player. Ask an admin for a Miootz invite.")


#: Routes reachable without any authentication. Everything else is denied by
#: default (401) unless a session resolves a user. Keep this
#: list minimal — guest claim and signup hold routes validate their own tokens.
_PUBLIC_EXACT_PATHS = frozenset(
    {
        "/health",
        "/docs",
        "/openapi.json",
        "/redoc",
        "/invites/status",
        "/auth/config",
        "/auth/migration/nonce",
        "/auth/register/options",
        "/auth/register/verify",
        "/auth/login/options",
        "/auth/login/verify",
        "/auth/link/preview",
    }
)
_PUBLIC_PATH_PREFIXES = (
    "/meetups/plus-one/",  # guest claim preview — claim_token is the capability
)

#: SSE endpoints: EventSource cannot send Authorization headers, so the access
#: token is accepted from the `access_token` query param *only* on these paths.
_SSE_TOKEN_QUERY_SUFFIXES = ("/data/events", "/chat/events")


def legacy_route_allowed(path: str) -> bool:
    # Pocket ID users must finish migration before accessing application data.
    return settings.AUTH_MODE == "demo" or path in {
        "/me",
        "/auth/register/options",
        "/auth/register/verify",
    }


async def _verify_migration(request: Request, claims: dict) -> bool:
    nonce = request.cookies.get("miootz_migration")
    signed = claims.get("nonce")
    issued = claims.get("iat")
    if not (
        nonce
        and isinstance(signed, str)
        and signed.isascii()
        and nonce.isascii()
        and secrets.compare_digest(nonce, signed)
        and isinstance(issued, (float, int))
        and -30 <= time.time() - issued <= 300
    ):
        return False
    account = await _fetch_user_by_id(claims["sub"])
    if not account or account.get("disabled") or account.get("id") != claims["sub"]:
        return False
    request.state.migration_admin = any(
        isinstance(group, dict) and group.get("name") == "admins"
        for group in account.get("userGroups") or []
    )
    return True


class AuthMiddleware(BaseHTTPMiddleware):
    """Default-deny. Only the demo and opt-in transition accept bearer tokens."""

    async def dispatch(self, request: Request, call_next) -> Any:
        request.state.user = None
        request.state.is_admin = False
        request.state.auth_groups = []
        request.state.session_id = None
        request.state.migration_verified = False
        request.state.migration_admin = False
        path = request.url.path
        if settings.WEBAUTHN_RP_ID and request.url.hostname == settings.WEBAUTHN_RP_ID:
            if request.method == "GET" and path in {"/.well-known/webauthn", "/passkey"}:
                return await call_next(request)
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if request.method == "OPTIONS":
            return await call_next(request)
        if settings.AUTH_MODE != "demo":
            if request.method not in {"GET", "HEAD"} and (
                COOKIE_NAME in request.cookies or path.startswith("/auth/")
            ):
                if (
                    request.headers.get("origin") != settings.PUBLIC_APP_URL.rstrip("/")
                    or request.headers.get("x-miootz") != "1"
                ):
                    return JSONResponse(
                        {"detail": "Invalid request origin or missing header"},
                        status_code=403,
                    )
            if COOKIE_NAME in request.cookies:
                async with async_session() as db:
                    user = await resolve_session(db, request)
                if user:
                    if request.headers.get("x-miootz-user", str(user.id)) != str(
                        user.id
                    ):
                        return JSONResponse(
                            {"detail": "Account changed. Reload to continue."},
                            status_code=409,
                        )
                    request.state.user = user
                    request.state.is_admin = user.is_admin
                    request.state.sso_display_name = user.display_name
                    request.state.auth_groups = (
                        ["members", "admins"] if user.is_admin else ["members"]
                    )
                    return await call_next(request)

        is_public = (
            path in _PUBLIC_EXACT_PATHS
            or path.startswith(_PUBLIC_PATH_PREFIXES)
            or (request.method == "POST" and path == "/meetups/signup-hold")
        )

        # Extract the token: Authorization header first; `access_token` query
        # param is honored only on SSE paths (never elsewhere, so
        # tokens don't leak into logs for regular API calls).
        token = ""
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[-1].strip()
        elif path.endswith(_SSE_TOKEN_QUERY_SUFFIXES):
            token = request.query_params.get("access_token", "").strip()

        claims = None
        if token and settings.AUTH_MODE != "native" and legacy_route_allowed(path):
            claims = await validate_pocket_id_token(token)
            if claims and not claims.get("sub"):
                claims = None
            if (
                claims
                and settings.AUTH_MODE == "transition"
                and path.startswith("/auth/register/")
            ):
                request.state.migration_verified = await _verify_migration(
                    request, claims
                )
                if not request.state.migration_verified:
                    return JSONResponse(
                        {"detail": "Sign in again with Pocket ID to migrate."},
                        status_code=403,
                    )

        if claims is None:
            if is_public:
                return await call_next(request)
            return JSONResponse(
                status_code=401, content={"detail": "Not authenticated"}
            )

        async with async_session() as db:
            try:
                user = await _resolve_legacy_user(db, claims)
                if user.disabled_at or user.has_passkey:
                    return JSONResponse(
                        {"detail": "Use your Miootz passkey or contact an admin."},
                        status_code=403,
                    )
                await db.commit()
                await db.refresh(user)
            except SignupAuditUnavailable:
                logger.warning("Pocket ID signup verification unavailable")
                return JSONResponse(
                    status_code=503,
                    content={
                        "detail": "Could not verify your Pocket ID signup. Try again shortly."
                    },
                )
            except ValueError as e:
                logger.info("Auth rejected: %s", e)
                return JSONResponse(
                    status_code=403,
                    content={"detail": str(e)},
                )

            if user is not None:
                if request.headers.get("x-miootz-user", str(user.id)) != str(user.id):
                    return JSONResponse(
                        {"detail": "Account changed. Reload to continue."},
                        status_code=409,
                    )
                request.state.user = user

                # Use cached SSO data from DB (always available, never blocks)
                request.state.auth_groups = user.sso_groups or []
                request.state.sso_display_name = user.sso_display_name
                request.state.is_admin = (
                    "admins" in request.state.auth_groups or user.is_admin
                )

                # Background sync: try to refresh SSO data from Pocket ID.
                # Fire-and-forget — never blocks the request.
                _background_sync_sso(user, claims.get("sub", ""))

        if request.state.user is None and not is_public:
            return JSONResponse(
                status_code=401, content={"detail": "Not authenticated"}
            )

        return await call_next(request)
