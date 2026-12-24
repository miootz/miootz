from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.core.config import settings
from app.core.database import async_session
from app.models.user import User
from app.services.native_auth import COOKIE_NAME, resolve_session


#: Routes reachable without any authentication. Everything else is denied by
#: default unless a session resolves a user. Guest claim and signup hold
#: routes validate their own capabilities.
_PUBLIC_EXACT_PATHS = frozenset(
    {
        "/health",
        "/docs",
        "/openapi.json",
        "/redoc",
        "/auth/config",
        "/auth/register/options",
        "/auth/register/verify",
        "/auth/login/options",
        "/auth/login/verify",
        "/auth/link/preview",
    }
)
_PUBLIC_PATH_PREFIXES = (
    "/meetups/plus-one/",  # guest claim preview uses its claim token
)

# EventSource cannot send an Authorization header. Only the isolated demo
# accepts a query token, and only for its event streams.
_SSE_TOKEN_QUERY_SUFFIXES = ("/data/events", "/chat/events")


async def resolve_demo_user(db: AsyncSession, token: str) -> User | None:
    """Deny demo tokens unless the isolated demo runner installs a resolver."""
    return None


class AuthMiddleware(BaseHTTPMiddleware):
    """Default-deny authentication using native sessions or demo identities."""

    async def dispatch(self, request: Request, call_next) -> Any:
        request.state.user = None
        request.state.is_admin = False
        request.state.auth_groups = []
        request.state.session_id = None
        path = request.url.path
        if settings.WEBAUTHN_RP_ID and request.url.hostname == settings.WEBAUTHN_RP_ID:
            if request.method == "GET" and path in {"/.well-known/webauthn", "/passkey"}:
                return await call_next(request)
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if request.method == "OPTIONS":
            return await call_next(request)

        user = None
        if settings.AUTH_MODE == "native":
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
        elif settings.AUTH_MODE == "demo":
            token = ""
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                token = auth_header.split(" ", 1)[-1].strip()
            elif path.endswith(_SSE_TOKEN_QUERY_SUFFIXES):
                token = request.query_params.get("access_token", "").strip()
            if token:
                async with async_session() as db:
                    user = await resolve_demo_user(db, token)
                    if user and user.disabled_at is not None:
                        user = None

        if user is not None:
            if request.headers.get("x-miootz-user", str(user.id)) != str(user.id):
                return JSONResponse(
                    {"detail": "Account changed. Reload to continue."},
                    status_code=409,
                )
            request.state.user = user
            request.state.is_admin = user.is_admin
            request.state.auth_groups = (
                ["members", "admins"] if user.is_admin else ["members"]
            )
            return await call_next(request)

        is_public = (
            path in _PUBLIC_EXACT_PATHS
            or path.startswith(_PUBLIC_PATH_PREFIXES)
            or (request.method == "POST" and path == "/meetups/signup-hold")
        )
        if not is_public:
            return JSONResponse(status_code=401, content={"detail": "Not authenticated"})
        return await call_next(request)
