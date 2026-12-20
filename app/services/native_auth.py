"""Session and invitation helpers shared by the authentication routes."""

from datetime import datetime, timedelta
import hashlib
import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.timeutil import utcnow
from app.models.auth import AuthLink, AuthPasskey, AuthSession
from app.models.passkey_import import AuthPasskeyImport
from app.models.user import User

COOKIE_NAME = "miootz_session"
SESSION_LIFETIME = timedelta(days=90)
SESSION_IDLE_TIMEOUT = timedelta(days=30)
RECENT_AUTH_LIFETIME = timedelta(minutes=10)
CHALLENGE_LIFETIME = timedelta(minutes=5)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def relying_party() -> tuple[str, str]:
    """The browser origin and RP ID must come from the configured public URL."""
    url = urlsplit(settings.PUBLIC_APP_URL)
    host = url.hostname
    if (
        not host
        or url.username
        or url.password
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise RuntimeError("PUBLIC_APP_URL must be an origin without a path")
    if url.scheme != "https" and not (
        url.scheme == "http" and host in ("localhost", "127.0.0.1", "::1")
    ):
        raise RuntimeError("Passkeys require HTTPS except on localhost")
    origin = f"{url.scheme}://{url.netloc}"
    rp = settings.WEBAUTHN_RP_ID
    auth = settings.WEBAUTHN_AUTH_ORIGIN
    if not rp and not auth:
        return host, origin
    # A separate RP is deliberate and must own a dedicated HTTPS origin.
    # Never infer trust from incoming Host or forwarded headers.
    target = urlsplit(auth)
    if (
        settings.AUTH_MODE != "native"
        or not rp
        or rp == host
        or url.scheme != "https"
        or target.scheme != "https"
        or target.hostname != rp
        or not rp.isascii()
        or not all(part and part.replace("-", "").isalnum() for part in rp.split("."))
        or auth != f"https://{rp}" + (f":{target.port}" if target.port else "")
        or target.port == 443
        or origin != f"https://{host}" + (f":{url.port}" if url.port else "")
        or url.port == 443
    ):
        raise RuntimeError("Set a dedicated HTTPS WEBAUTHN_AUTH_ORIGIN matching WEBAUTHN_RP_ID in native mode")
    return rp, origin


def passkey_origins() -> list[str]:
    _, app_origin = relying_party()
    return [app_origin, settings.WEBAUTHN_AUTH_ORIGIN] if settings.WEBAUTHN_AUTH_ORIGIN else [app_origin]


async def check_imported_rp(db: AsyncSession) -> None:
    """Stop a misconfigured redeploy before users enroll on a different host."""
    imported = set(await db.scalars(select(AuthPasskeyImport.source_rp_id).distinct()))
    if imported and (settings.AUTH_MODE != "native" or imported != {relying_party()[0]}):
        raise RuntimeError(
            "Imported passkeys require native mode and the original WebAuthn RP ID. "
            "Restore the configuration used for import before starting Miootz."
        )


def _cookie_is_secure() -> bool:
    return relying_party()[1].startswith("https://")


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        httponly=True,
        secure=_cookie_is_secure(),
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        COOKIE_NAME, path="/", secure=_cookie_is_secure(), httponly=True, samesite="lax"
    )


async def create_session(db: AsyncSession, user_id: int) -> tuple[AuthSession, str]:
    now = utcnow()
    await db.execute(
        delete(AuthSession).where(
            or_(
                AuthSession.expires_at <= now,
                AuthSession.last_active_at <= now - SESSION_IDLE_TIMEOUT,
                AuthSession.revoked_at <= now - SESSION_IDLE_TIMEOUT,
            )
        )
    )
    token = secrets.token_urlsafe(32)
    session = AuthSession(
        token_hash=token_hash(token),
        user_id=user_id,
        created_at=now,
        authenticated_at=now,
        last_active_at=now,
        expires_at=now + SESSION_LIFETIME,
    )
    db.add(session)
    await db.flush()
    return session, token


async def resolve_session(
    db: AsyncSession, request: Request, *, touch: bool = True
) -> User | None:
    """Resolve and refresh an unexpired, unrevoked session from the browser cookie."""
    request.state.session_id = None
    raw_token = request.cookies.get(COOKIE_NAME)
    if not raw_token or len(raw_token) > 200:
        return None
    now = utcnow()
    result = await db.execute(
        select(AuthSession, User)
        .join(User, User.id == AuthSession.user_id)
        .where(
            AuthSession.token_hash == token_hash(raw_token),
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
            AuthSession.last_active_at > now - SESSION_IDLE_TIMEOUT,
            User.disabled_at.is_(None),
        )
    )
    pair = result.one_or_none()
    if pair is None:
        return None
    session, user = pair
    request.state.session_id = session.id
    if touch and session.last_active_at < now - timedelta(minutes=5):
        await db.execute(
            update(AuthSession)
            .where(AuthSession.id == session.id, AuthSession.revoked_at.is_(None))
            .values(last_active_at=now)
        )
        await db.commit()
    return user


async def require_recent_auth(db: AsyncSession, request: Request) -> AuthSession:
    """Require a recently verified native passkey for sensitive operations."""
    user = getattr(request.state, "user", None)
    session_id = getattr(request.state, "session_id", None)
    if user is None or session_id is None:
        raise HTTPException(
            status_code=401, detail="Sign in with a passkey to continue."
        )
    now = utcnow()
    session = await db.scalar(
        select(AuthSession).where(
            AuthSession.id == session_id,
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
            AuthSession.last_active_at > now - SESSION_IDLE_TIMEOUT,
            AuthSession.authenticated_at > now - RECENT_AUTH_LIFETIME,
        )
    )
    if session is None:
        raise HTTPException(
            status_code=403, detail="Confirm your passkey again to continue."
        )
    return session


async def issue_link(
    db: AsyncSession, user_id: int, purpose: str, *, allow_admin: bool = False
) -> tuple[str, datetime]:
    """Create a single-use native invitation or recovery capability."""
    if purpose not in ("invite", "recovery"):
        raise ValueError("Invalid link purpose")
    user = await db.get(User, user_id)
    if user is None or user.disabled_at is not None:
        raise ValueError("Player is unavailable")
    is_legacy_admin = not user.webauthn_user_handle and "admins" in (
        user.sso_groups or []
    )
    if (user.is_admin or is_legacy_admin) and not allow_admin:
        raise ValueError(
            "Administrator links can only be created through the server CLI"
        )
    if purpose == "invite" and await db.scalar(
        select(AuthPasskey.id).where(AuthPasskey.user_id == user_id).limit(1)
    ):
        raise ValueError("This player already has a passkey")
    now = utcnow()
    await db.execute(
        delete(AuthLink).where(
            or_(
                AuthLink.expires_at <= now,
                AuthLink.consumed_at <= now - timedelta(days=7),
            )
        )
    )
    await db.execute(
        update(AuthLink)
        .where(AuthLink.user_id == user_id, AuthLink.consumed_at.is_(None))
        .values(consumed_at=now)
    )
    raw_token = secrets.token_urlsafe(32)
    expires_at = now + (
        timedelta(days=7) if purpose == "invite" else timedelta(minutes=15)
    )
    db.add(
        AuthLink(
            token_hash=token_hash(raw_token),
            user_id=user_id,
            purpose=purpose,
            expires_at=expires_at,
        )
    )
    await db.flush()
    return raw_token, expires_at
