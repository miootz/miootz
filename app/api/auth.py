"""Native passkey enrollment, sign-in, and session management."""

from datetime import timedelta
import json
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.api.rate_limit import LIMIT_MUTATION, limiter
from app.core.config import settings
from app.core.database import get_db
from app.core.timeutil import utcnow
from app.models.auth import AuthChallenge, AuthLink, AuthPasskey, AuthSession
from app.models.user import User
from app.models.web_push_subscription import WebPushSubscription
from app.services.audit import log_action
from app.services.native_auth import (
    CHALLENGE_LIFETIME,
    clear_session_cookie,
    create_session,
    passkey_origins,
    relying_party,
    require_recent_auth,
    set_session_cookie,
    token_hash,
)


def native_available() -> None:
    if settings.AUTH_MODE == "demo":
        raise HTTPException(status_code=404, detail="Not available")


router = APIRouter(
    prefix="/auth", tags=["authentication"], dependencies=[Depends(native_available)]
)


class LinkInput(BaseModel):
    token: str = Field(min_length=16, max_length=200)


class RegistrationOptionsInput(BaseModel):
    token: str | None = Field(default=None, min_length=16, max_length=200)


class RegistrationVerifyInput(RegistrationOptionsInput):
    challenge_id: str = Field(min_length=16, max_length=200)
    credential: dict
    name: str | None = Field(default=None, max_length=100)
    display_name: str | None = Field(default=None, max_length=100)


class LoginVerifyInput(BaseModel):
    challenge_id: str = Field(min_length=16, max_length=200)
    credential: dict


class PasskeyNameInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)


async def active_link(db: AsyncSession, token: str) -> tuple[AuthLink, User]:
    now = utcnow()
    pair = (
        await db.execute(
            select(AuthLink, User)
            .join(User, User.id == AuthLink.user_id)
            .where(
                AuthLink.token_hash == token_hash(token),
                AuthLink.consumed_at.is_(None),
                AuthLink.expires_at > now,
                User.disabled_at.is_(None),
            )
        )
    ).one_or_none()
    if pair is None:
        raise HTTPException(status_code=400, detail="This link is invalid or expired.")
    link, user = pair
    if link.purpose not in ("invite", "recovery"):
        raise HTTPException(status_code=400, detail="This link is invalid or expired.")
    return link, user


def current_user(request: Request) -> User:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    return user


async def require_enrollment_identity(db: AsyncSession, request: Request) -> User:
    user = current_user(request)
    if getattr(request.state, "migration_verified", False):
        # The middleware accepts this state only after validating the legacy identity.
        return user
    await require_recent_auth(db, request)
    return user


async def create_challenge(
    db: AsyncSession,
    *,
    purpose: str,
    challenge: bytes,
    user_id: int | None = None,
    session_id: int | None = None,
    retry_passkey_id: int | None = None,
    link_hash: str | None = None,
    user_handle: bytes | None = None,
    legacy_verified: bool = False,
) -> str:
    raw = secrets.token_urlsafe(32)
    now = utcnow()
    await db.execute(delete(AuthChallenge).where(AuthChallenge.expires_at <= now))
    db.add(
        AuthChallenge(
            token_hash=token_hash(raw),
            purpose=purpose,
            challenge=challenge,
            user_id=user_id,
            session_id=session_id,
            retry_passkey_id=retry_passkey_id,
            link_hash=link_hash,
            user_handle=user_handle,
            legacy_verified=legacy_verified,
            created_at=now,
            expires_at=now + CHALLENGE_LIFETIME,
        )
    )
    await db.commit()
    return raw


async def take_challenge(db: AsyncSession, raw: str, purpose: str) -> dict:
    """Atomically consume the challenge before attempting signature verification."""
    now = utcnow()
    stmt = (
        update(AuthChallenge)
        .where(
            AuthChallenge.token_hash == token_hash(raw),
            AuthChallenge.purpose == purpose,
            AuthChallenge.consumed_at.is_(None),
            AuthChallenge.expires_at > now,
        )
        .values(consumed_at=now)
        .returning(
            AuthChallenge.challenge,
            AuthChallenge.user_id,
            AuthChallenge.session_id,
            AuthChallenge.retry_passkey_id,
            AuthChallenge.link_hash,
            AuthChallenge.user_handle,
            AuthChallenge.legacy_verified,
        )
    )
    row = (await db.execute(stmt)).mappings().one_or_none()
    await db.commit()
    if row is None:
        raise HTTPException(
            status_code=400, detail="This request expired. Please try again."
        )
    return dict(row)


def validate_challenge_identity(request: Request, challenge: dict) -> None:
    user = getattr(request.state, "user", None)
    if challenge["session_id"] is not None:
        if (
            user is None
            or user.id != challenge["user_id"]
            or getattr(request.state, "session_id", None) != challenge["session_id"]
        ):
            raise HTTPException(
                status_code=403, detail="Your session changed. Please try again."
            )
    elif challenge["legacy_verified"]:
        if (
            user is None
            or user.id != challenge["user_id"]
            or not getattr(request.state, "migration_verified", False)
        ):
            raise HTTPException(
                status_code=403, detail="Your session changed. Please try again."
            )


def b64value(raw: bytes) -> str:
    return bytes_to_base64url(raw)


def require_top_level_ceremony(credential: dict) -> None:
    raw = base64url_to_bytes(credential["response"]["clientDataJSON"])
    if json.loads(raw).get("crossOrigin", False) is not False:
        raise ValueError("Embedded passkey ceremonies are unsupported")


@router.post("/link/preview")
@limiter.limit(LIMIT_MUTATION)
async def link_preview(
    request: Request, body: LinkInput, db: AsyncSession = Depends(get_db)
):
    link, user = await active_link(db, body.token)
    return {
        "user_id": user.id,
        "display_name": user.display_name,
        "purpose": link.purpose,
    }


def check_link_account(request: Request, user_id: int) -> None:
    current = getattr(request.state, "user", None)
    if current and current.id != user_id:
        raise HTTPException(409, "Sign out before accepting a link for another player.")


@router.post("/register/options")
@limiter.limit(LIMIT_MUTATION)
async def registration_options(
    request: Request, body: RegistrationOptionsInput, db: AsyncSession = Depends(get_db)
):
    link = None
    if body.token:
        link, user = await active_link(db, body.token)
        check_link_account(request, user.id)
    else:
        user = await require_enrollment_identity(db, request)
    passkeys = list(
        await db.scalars(select(AuthPasskey).where(AuthPasskey.user_id == user.id))
    )
    if link and link.purpose == "invite" and passkeys:
        raise HTTPException(
            status_code=409, detail="This player already has a passkey."
        )
    handle = (
        base64url_to_bytes(user.webauthn_user_handle)
        if user.webauthn_user_handle
        else secrets.token_bytes(32)
    )
    rp_id, _ = relying_party()
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name="Miootz",
        user_id=handle,
        user_name=user.display_name,
        user_display_name=user.display_name,
        timeout=120000,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            require_resident_key=True,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[
            PublicKeyCredentialDescriptor(id=key.credential_id) for key in passkeys
        ],
    )
    challenge_id = await create_challenge(
        db,
        purpose="register",
        challenge=options.challenge,
        user_id=user.id,
        session_id=None if link else getattr(request.state, "session_id", None),
        link_hash=link.token_hash if link else None,
        user_handle=handle,
        legacy_verified=bool(
            not link and getattr(request.state, "migration_verified", False)
        ),
    )
    return {
        "auth_origin": settings.WEBAUTHN_AUTH_ORIGIN or None,
        "challenge_id": challenge_id,
        "publicKey": json.loads(options_to_json(options)),
    }


@router.post("/register/verify")
@limiter.limit(LIMIT_MUTATION)
async def registration_verify(
    request: Request,
    response: Response,
    body: RegistrationVerifyInput,
    db: AsyncSession = Depends(get_db),
):
    challenge = await take_challenge(db, body.challenge_id, "register")
    if challenge["link_hash"]:
        if not body.token or token_hash(body.token) != challenge["link_hash"]:
            raise HTTPException(
                status_code=403, detail="This registration link does not match."
            )
    else:
        validate_challenge_identity(request, challenge)
        await require_enrollment_identity(db, request)
    rp_id, _ = relying_party()
    try:
        require_top_level_ceremony(body.credential)
        verified = verify_registration_response(
            credential=body.credential,
            expected_challenge=challenge["challenge"],
            expected_rp_id=rp_id,
            expected_origin=passkey_origins(),
            require_user_presence=True,
            require_user_verification=True,
        )
    except Exception:
        raise HTTPException(
            status_code=400, detail="Passkey registration could not be verified."
        ) from None

    # Discard preliminary read state before taking the write lock and recheck
    # all authorization and link state inside the transaction.
    await db.rollback()
    await db.execute(text("BEGIN IMMEDIATE"))
    user = await db.get(User, challenge["user_id"])
    if user is None or user.disabled_at is not None:
        raise HTTPException(
            status_code=403, detail="This player account is unavailable."
        )
    current_handle = user.webauthn_user_handle
    if (
        current_handle
        and base64url_to_bytes(current_handle) != challenge["user_handle"]
    ):
        raise HTTPException(
            status_code=409, detail="Registration changed. Please try again."
        )
    first_enrollment = not await db.scalar(
        select(AuthPasskey.id).where(AuthPasskey.user_id == user.id).limit(1)
    )
    link = None
    if challenge["link_hash"]:
        link, _ = await active_link(db, body.token)
        check_link_account(request, user.id)
        if link.user_id != user.id:
            raise HTTPException(
                status_code=403, detail="This registration link does not match."
            )
        if link.purpose == "invite" and not first_enrollment:
            raise HTTPException(
                status_code=409, detail="This player already has a passkey."
            )
        if link.purpose == "recovery":
            await db.execute(delete(AuthPasskey).where(AuthPasskey.user_id == user.id))
            await db.execute(
                delete(WebPushSubscription).where(
                    WebPushSubscription.user_id == user.id
                )
            )
            await db.execute(
                update(AuthSession)
                .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=utcnow())
            )
        # Invalidate every outstanding capability to prevent competing enrollments.
        await db.execute(
            update(AuthLink)
            .where(AuthLink.user_id == user.id, AuthLink.consumed_at.is_(None))
            .values(consumed_at=utcnow())
        )
    else:
        validate_challenge_identity(request, challenge)
        if not challenge["legacy_verified"]:
            await require_recent_auth(db, request)
        if first_enrollment:
            await db.execute(
                update(AuthLink)
                .where(AuthLink.user_id == user.id, AuthLink.consumed_at.is_(None))
                .values(consumed_at=utcnow())
            )

    if challenge["legacy_verified"] and getattr(
        request.state, "migration_admin", False
    ):
        user.is_admin = True
    user.webauthn_user_handle = b64value(challenge["user_handle"])
    if body.display_name and link and link.purpose == "invite":
        user.sso_display_name = body.display_name.strip() or user.sso_display_name
    transports = body.credential.get("response", {}).get("transports")
    if not isinstance(transports, list):
        transports = []
    transports = [x for x in transports if isinstance(x, str) and len(x) <= 32][:10]
    passkey = AuthPasskey(
        user_id=user.id,
        credential_id=verified.credential_id,
        public_key=verified.credential_public_key,
        aaguid=verified.aaguid,
        sign_count=verified.sign_count,
        name=(body.name or "").strip() or "Passkey",
        device_type=verified.credential_device_type.value,
        backed_up=verified.credential_backed_up,
        transports=json.dumps(transports),
        created_at=utcnow(),
    )
    db.add(passkey)
    old_session_id = getattr(request.state, "session_id", None)
    if old_session_id is not None and not link:
        await db.execute(
            update(AuthSession)
            .where(AuthSession.id == old_session_id, AuthSession.user_id == user.id)
            .values(revoked_at=utcnow())
        )
    try:
        _, token = await create_session(db, user.id)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="This passkey is already registered."
        ) from None
    set_session_cookie(response, token)
    log_action(
        request,
        "user",
        "auth.passkey_registered",
        f"A passkey was registered for player {user.id}",
    )
    return {"ok": True}


@router.post("/login/options")
@limiter.limit(LIMIT_MUTATION)
async def login_options(request: Request, db: AsyncSession = Depends(get_db)):
    user = getattr(request.state, "user", None)
    session_id = getattr(request.state, "session_id", None)
    # Restrict a step-up ceremony to the account that started it.
    if user is not None and session_id is not None:
        passkeys = list(
            await db.scalars(select(AuthPasskey).where(AuthPasskey.user_id == user.id))
        )
        if not passkeys:
            raise HTTPException(status_code=400, detail="This player has no passkey.")
        allowed = [
            PublicKeyCredentialDescriptor(id=key.credential_id) for key in passkeys
        ]
    else:
        user = None
        session_id = None
        allowed = None
    return await issue_login_options(db, allowed, user.id if user else None, session_id)


async def issue_login_options(
    db: AsyncSession,
    allowed: list[PublicKeyCredentialDescriptor] | None,
    user_id: int | None,
    session_id: int | None,
    retry_passkey_id: int | None = None,
):
    rp_id, _ = relying_party()
    options = generate_authentication_options(
        rp_id=rp_id,
        timeout=120000,
        allow_credentials=allowed,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    challenge_id = await create_challenge(
        db,
        purpose="login",
        challenge=options.challenge,
        user_id=user_id,
        session_id=session_id,
        retry_passkey_id=retry_passkey_id,
    )
    return {
        "auth_origin": settings.WEBAUTHN_AUTH_ORIGIN or None,
        "challenge_id": challenge_id,
        "publicKey": json.loads(options_to_json(options)),
    }


@router.post("/login/verify")
@limiter.limit(LIMIT_MUTATION)
async def login_verify(
    request: Request,
    response: Response,
    body: LoginVerifyInput,
    db: AsyncSession = Depends(get_db),
):
    challenge = await take_challenge(db, body.challenge_id, "login")
    validate_challenge_identity(request, challenge)
    if (
        challenge["session_id"] is None
        and getattr(request.state, "session_id", None) is not None
    ):
        raise HTTPException(
            status_code=403, detail="Your session changed. Please try again."
        )
    raw_id = body.credential.get("rawId")
    if not isinstance(raw_id, str) or not 1 <= len(raw_id) <= 2048:
        raise HTTPException(400, "Passkey sign-in failed.")
    try:
        credential_id = base64url_to_bytes(raw_id)
    except ValueError, KeyError, TypeError:
        raise HTTPException(status_code=400, detail="Passkey sign-in failed.") from None
    pair = (
        await db.execute(
            select(AuthPasskey, User)
            .join(User, User.id == AuthPasskey.user_id)
            .where(
                AuthPasskey.credential_id == credential_id, User.disabled_at.is_(None)
            )
        )
    ).one_or_none()
    if pair is None:
        raise HTTPException(status_code=400, detail="Passkey sign-in failed.")
    passkey, user = pair
    if challenge["user_id"] is not None and user.id != challenge["user_id"]:
        raise HTTPException(
            status_code=403, detail="Use a passkey for the current player."
        )
    response_data = body.credential.get("response", {})
    user_handle = (
        response_data.get("userHandle") if isinstance(response_data, dict) else None
    )
    retry_id = challenge["retry_passkey_id"]
    if retry_id is not None and (retry_id != passkey.id or challenge["user_id"] != user.id):
        raise HTTPException(status_code=400, detail="Passkey sign-in failed.")
    if user_handle not in (None, "", user.webauthn_user_handle):
        raise HTTPException(status_code=400, detail="Passkey sign-in failed.")
    rp_id, _ = relying_party()
    old_count = passkey.sign_count
    passkey_id, user_id, key_created_at = passkey.id, user.id, passkey.created_at
    try:
        require_top_level_ceremony(body.credential)
        verified = verify_authentication_response(
            credential=body.credential,
            expected_challenge=challenge["challenge"],
            expected_rp_id=rp_id,
            expected_origin=passkey_origins(),
            credential_public_key=passkey.public_key,
            credential_current_sign_count=old_count,
            require_user_verification=True,
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Passkey sign-in failed.") from None

    # End the read transaction before acquiring SQLite's write reservation.
    await db.rollback()
    await db.execute(text("BEGIN IMMEDIATE"))
    active_user = await db.get(User, user_id)
    if active_user is None or active_user.disabled_at is not None:
        raise HTTPException(
            status_code=403, detail="This player account is unavailable."
        )
    if challenge["session_id"] is not None:
        validate_challenge_identity(request, challenge)
        session = await db.get(AuthSession, challenge["session_id"])
        if (
            session is None
            or session.revoked_at is not None
            or session.user_id != user_id
            or session.expires_at <= utcnow()
            or session.last_active_at <= utcnow() - timedelta(days=30)
        ):
            raise HTTPException(
                status_code=403, detail="Your session changed. Please try again."
            )
        session.revoked_at = utcnow()
    updated = await db.execute(
        update(AuthPasskey)
        .where(
            AuthPasskey.id == passkey_id,
            AuthPasskey.credential_id == credential_id,
            AuthPasskey.created_at == key_created_at,
            AuthPasskey.sign_count == old_count,
            AuthPasskey.user_id == user_id,
        )
        .values(
            sign_count=verified.new_sign_count,
            device_type=verified.credential_device_type.value,
            backed_up=verified.credential_backed_up,
            last_used_at=utcnow(),
        )
    )
    if updated.rowcount != 1:
        raise HTTPException(
            status_code=409, detail="Passkey changed. Please try again."
        )
    # A discoverable assertion without a handle cannot start a session. Only
    # after verifying its signature and advancing its counter can we identify
    # the account for a new, single-use request restricted to this exact key.
    if not user_handle and challenge["user_id"] is None:
        retry = await issue_login_options(
            db, [PublicKeyCredentialDescriptor(id=credential_id)], user_id, None, passkey_id
        )
        return {"ok": False, "retry": retry}
    _, token = await create_session(db, user_id)
    await db.commit()
    set_session_cookie(response, token)
    return {"ok": True}


class LogoutInput(BaseModel):
    push_endpoint: str | None = Field(None, max_length=4096)


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    body: LogoutInput | None = None,
    db: AsyncSession = Depends(get_db),
):
    user = current_user(request)
    session_id = getattr(request.state, "session_id", None)
    if session_id is not None:
        if body and body.push_endpoint:
            await db.execute(
                delete(WebPushSubscription).where(
                    WebPushSubscription.user_id == user.id,
                    WebPushSubscription.endpoint == body.push_endpoint,
                )
            )
        await db.execute(
            update(AuthSession)
            .where(AuthSession.id == session_id, AuthSession.user_id == user.id)
            .values(revoked_at=utcnow())
        )
        await db.commit()
    clear_session_cookie(response)
    return {"ok": True}


@router.get("/passkeys")
async def list_passkeys(request: Request, db: AsyncSession = Depends(get_db)):
    user = current_user(request)
    rp_id, _ = relying_party()
    keys = await db.scalars(
        select(AuthPasskey)
        .where(AuthPasskey.user_id == user.id)
        .order_by(AuthPasskey.created_at)
    )
    return [
        {
            "id": key.id,
            "name": key.name,
            "created_at": key.created_at.isoformat(),
            "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
            "backed_up": key.backed_up,
            "credential_id": b64value(key.credential_id),
            "user_handle": user.webauthn_user_handle,
            "rp_id": rp_id,
        }
        for key in keys
    ]


@router.patch("/passkeys/{passkey_id}")
async def rename_passkey(
    passkey_id: int,
    body: PasskeyNameInput,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    user = current_user(request)
    await require_recent_auth(db, request)
    key = await db.get(AuthPasskey, passkey_id)
    if key is None or key.user_id != user.id:
        raise HTTPException(status_code=404, detail="Passkey not found.")
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Enter a passkey name.")
    key.name = name
    await db.commit()
    return {"ok": True}


@router.delete("/passkeys/{passkey_id}")
async def delete_passkey(
    passkey_id: int, request: Request, db: AsyncSession = Depends(get_db)
):
    user = current_user(request)
    await db.execute(text("BEGIN IMMEDIATE"))
    await require_recent_auth(db, request)
    key = await db.get(AuthPasskey, passkey_id)
    if key is None or key.user_id != user.id:
        raise HTTPException(status_code=404, detail="Passkey not found.")
    count = await db.scalar(
        select(func.count(AuthPasskey.id)).where(AuthPasskey.user_id == user.id)
    )
    if count <= 1:
        raise HTTPException(
            status_code=409, detail="Add another passkey before removing this one."
        )
    await db.delete(key)
    await db.commit()
    log_action(
        request,
        "user",
        "auth.passkey_removed",
        f"Removed a passkey for player {user.id}",
    )
    return {"ok": True}


@router.get("/sessions")
async def list_sessions(request: Request, db: AsyncSession = Depends(get_db)):
    user = current_user(request)
    now = utcnow()
    sessions = await db.scalars(
        select(AuthSession)
        .where(
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
            AuthSession.last_active_at > now - timedelta(days=30),
        )
        .order_by(AuthSession.last_active_at.desc())
    )
    return [
        {
            "id": session.id,
            "created_at": session.created_at.isoformat(),
            "last_active_at": session.last_active_at.isoformat(),
            "current": session.id == getattr(request.state, "session_id", None),
        }
        for session in sessions
    ]


@router.delete("/sessions/{session_id}")
async def revoke_session(
    session_id: int,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    user = current_user(request)
    await require_recent_auth(db, request)
    session = await db.get(AuthSession, session_id)
    if session is None or session.user_id != user.id or session.revoked_at is not None:
        raise HTTPException(status_code=404, detail="Session not found.")
    session.revoked_at = utcnow()
    await db.commit()
    if session_id == getattr(request.state, "session_id", None):
        clear_session_cookie(response)
    log_action(
        request,
        "user",
        "auth.session_revoked",
        f"Revoked a session for player {user.id}",
    )
    return {"ok": True}
