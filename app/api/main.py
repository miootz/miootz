import secrets
from contextlib import asynccontextmanager

from fastapi import Response, Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import (
    audit,
    auth,
    data_export,
    game_templates,
    invites,
    matches,
    meetups,
    rating_settings,
    rankings,
    ratings,
    users_stats,
    users,
)
from app.api.middleware import AuthMiddleware
from app.api.passkey_host import router as passkey_host_router
from app.api.rate_limit import limiter
from app.core.config import settings
from app.core.database import Base, engine, get_db, init_db
from app.models import game_template  # noqa: F401 — GameTemplate + Meetup FK
from app.models import game_template_subscription  # noqa: F401
from app.models import match  # noqa: F401 — MeetupMatch
from app.models import match_editor_lease  # noqa: F401 — MatchEditorLease
from app.models import match_goal  # noqa: F401 — MatchGoal
from app.models import web_push_subscription  # noqa: F401
from app.models import user_notification_preference  # noqa: F401
from app.core.migrations import run_sqlite_migrations
from app.services.native_auth import check_imported_rp, relying_party
from app.services.recurrence_scheduler import sync_game_template_jobs_from_db
from app.services.scheduler_setup import shutdown_scheduler, start_scheduler
from app.services.rating_settings import (
    RatingSettings,
    get_rating_settings,
    selected_rating,
)
from app.services.skill_service import refresh_player_skills


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.AUTH_MODE != "demo":
        relying_party()
    await init_db()
    from app.core.audit_db import init_audit_db

    await init_audit_db()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await run_sqlite_migrations(conn)
        async with AsyncSession(bind=conn) as db:
            await check_imported_rp(db)
            if await db.get(RatingSettings, 1) is None:
                db.add(RatingSettings(id=1))
                await db.flush()
            await refresh_player_skills(db)
            await db.flush()

    if settings.AUTH_MODE == "transition":
        from app.services.pocket_id_jwt import assert_oidc_config

        assert_oidc_config()
        if not (
            settings.POCKET_ID_INTERNAL_URL
            and (settings.POCKET_ID_STATIC_API_KEY or settings.POCKET_ID_API_KEY)
        ):
            raise RuntimeError("Transition requires the Pocket ID directory API")

    start_scheduler()
    await sync_game_template_jobs_from_db()
    yield
    shutdown_scheduler()


app = FastAPI(title=settings.PROJECT_NAME, version="2.0.3", lifespan=lifespan)

# Rate limiting (slowapi, in-memory per-process store; single uvicorn worker).
app.state.limiter = limiter


async def _handle_rate_limit(request: Request, exc: Exception) -> JSONResponse:
    """429 with the same JSON shape as FastAPI HTTPException details.

    Typed as (Request, Exception) to satisfy Starlette's ExceptionHandler
    union (slowapi's own handler is typed too narrowly for it).
    """
    detail = getattr(exc, "detail", None) or "Rate limit exceeded"
    return JSONResponse(status_code=429, content={"detail": detail})


app.add_exception_handler(RateLimitExceeded, _handle_rate_limit)

_cors = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
if _cors:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

_hosts = [h.strip() for h in settings.TRUSTED_HOSTS.split(",") if h.strip()]
if _hosts:
    if settings.WEBAUTHN_RP_ID:
        _hosts.append(settings.WEBAUTHN_RP_ID)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=_hosts)

app.add_middleware(AuthMiddleware)


@app.middleware("http")
async def private_identity_responses(request: Request, call_next):
    response = await call_next(request)
    if (
        request.url.path.startswith(("/auth/", "/invites/", "/users/"))
        or request.url.path == "/me"
    ):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


app.include_router(passkey_host_router)
app.include_router(auth.router)
app.include_router(invites.router)
app.include_router(audit.router)
app.include_router(data_export.router)
app.include_router(game_templates.router)
app.include_router(meetups.router)
app.include_router(matches.router)
app.include_router(users.router)
app.include_router(ratings.router)
app.include_router(rating_settings.router)
app.include_router(users_stats.router)
app.include_router(rankings.router)


@app.get("/auth/config")
async def auth_config():
    return JSONResponse(
        {"auth_mode": settings.AUTH_MODE}, headers={"Cache-Control": "no-store"}
    )


@app.post("/auth/migration/nonce")
@limiter.limit("10 per minute")
async def migration_nonce(request: Request, response: Response):
    if settings.AUTH_MODE != "transition":
        raise HTTPException(404)
    nonce = secrets.token_urlsafe(32)
    response.set_cookie(
        "miootz_migration",
        nonce,
        max_age=300,
        httponly=True,
        secure=relying_party()[1].startswith("https://"),
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"nonce": nonce}


@app.get("/health")
async def health_check():
    return {"status": "ok"}


@app.get("/me")
async def get_me(request: Request, db: AsyncSession = Depends(get_db)):
    if not request.state.user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = request.state.user
    rating_settings = await get_rating_settings(db)
    return {
        "auth_mode": settings.AUTH_MODE,
        "user": {
            "has_passkey": user.has_passkey,
            "id": user.id,
            "pocket_id_sub": user.pocket_id_sub,
            "display_name": getattr(request.state, "sso_display_name", None),
            "avatar_url": user.avatar_url,
            "calculated_skill": selected_rating(user, rating_settings.computed_scores),
            "primary_specialty": user.primary_specialty,
            "secondary_specialty": user.secondary_specialty,
            "is_admin": getattr(request.state, "is_admin", False),
        },
        "is_admin": getattr(request.state, "is_admin", False),
        "auth_groups": getattr(request.state, "auth_groups", []),
    }
