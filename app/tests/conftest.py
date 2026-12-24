import os
from pathlib import Path

import pytest


# ── Test environment setup ─────────────────────────────────────────────────
_root = Path(__file__).resolve().parents[2]

# Writable SQLite path (must exist before the engine is created on first import).
os.environ["AUTH_MODE"] = "demo"  # Business tests inject isolated demo identities.
_suffix = os.environ.get("MIOOTZ_TEST_DB_SUFFIX", "")
_db_path = _root / "data" / f"pytest_miootz{_suffix}.db"
_db_path.parent.mkdir(parents=True, exist_ok=True)
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_db_path}"

# Separate audit database for tests (same pattern as the main DB above).
os.environ["AUDIT_DATABASE_URL"] = (
    f"sqlite+aiosqlite:///{_root / 'data' / f'pytest_audit{_suffix}.db'}"
)

# Avoid background scheduler threads during pytest unless explicitly enabled.
os.environ.setdefault("SCHEDULER_ENABLED", "false")


# ── Test accounts ─────────────────────────────────────────────────────
# Demo token -> local username, display name and administrator flag.
_TOKEN_MAP = {
    "admin": ("admin-uuid", "Admin", True),
    "admintoken": ("admin-uuid", "Admin", True),
    "user": ("user-uuid", "User", False),
    "usertoken": ("user-uuid", "User", False),
    "adm": ("adm-uuid", "Adm", True),
    "admin2": ("admin2-uuid", "Admin2", True),
    "admint": ("admint-uuid", "Admint", True),
    "adminadm": ("adminadm-uuid", "AdminAdm", True),
    "p1": ("p1-uuid", "P1", False),
    "p2": ("p2-uuid", "P2", False),
    "p3": ("p3-uuid", "P3", False),
    "p4": ("p4-uuid", "P4", False),
    "p5": ("p5-uuid", "P5", False),
    "p6": ("p6-uuid", "P6", False),
    "p7": ("p7-uuid", "P7", False),
    "p8": ("p8-uuid", "P8", False),
    "p9": ("p9-uuid", "P9", False),
    "p10": ("p10-uuid", "P10", False),
    "p11": ("p11-uuid", "P11", False),
    "p12": ("p12-uuid", "P12", False),
    "p1_2": ("p1_2-uuid", "P1 2", False),
    "tp1": ("tp1-uuid", "TP1", False),
    "tp2": ("tp2-uuid", "TP2", False),
    "tp3": ("tp3-uuid", "TP3", False),
    "tp4": ("tp4-uuid", "TP4", False),
    "typer": ("typer-uuid", "Typer", False),
    "tester": ("tester-uuid", "Tester", False),
    "testuser": ("testuser-uuid", "Test User", False),
    "viewer": ("viewer-uuid", "Viewer", False),
}


@pytest.fixture(autouse=True)
def fixture_accounts(monkeypatch):
    from sqlalchemy import select
    from app.api import middleware
    from app.models.user import User

    async def fixture_user(db, token):
        profile = _TOKEN_MAP.get(token)
        if not profile:
            return None
        username, name, admin = profile
        user = await db.scalar(select(User).where(User.username == username))
        if not user:
            user = User(username=username, name=name, is_admin=admin)
            db.add(user)
            await db.commit()
        return user

    monkeypatch.setattr(middleware, "resolve_demo_user", fixture_user)


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    """Tests share one process and one in-memory limiter — clear counters.

    Without this, earlier tests hammering rate-limited endpoints would make
    later unrelated tests fail with 429.
    """
    from app.api.rate_limit import limiter

    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def admin_session(monkeypatch):
    """Switch an API test client from the admin fixture to a verified session."""

    async def activate(client):
        from sqlalchemy import select
        from app.core.config import settings
        from app.core.database import async_session
        from app.models.user import User
        from app.services.native_auth import create_session

        async with async_session() as db:
            admin = await db.scalar(select(User).where(User.username == "admin-uuid"))
            admin.is_admin = True
            _, token = await create_session(db, admin.id)
            await db.commit()
        monkeypatch.setattr(settings, "AUTH_MODE", "native")
        client.cookies.set("miootz_session", token)
        client.headers.update(
            {"Origin": settings.PUBLIC_APP_URL.rstrip("/"), "X-Miootz": "1"}
        )

    return activate
