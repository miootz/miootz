"""Offline Pocket ID passkey migration and replay protection."""

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from webauthn.helpers import bytes_to_base64url

from app.api.main import app  # noqa: F401 — register model metadata
from app.core.database import Base, get_db


SOURCE_SCHEMA = """
CREATE TABLE users (id TEXT PRIMARY KEY, disabled BOOLEAN NOT NULL DEFAULT 0);
CREATE TABLE user_groups (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE user_groups_users (user_id TEXT NOT NULL, user_group_id TEXT NOT NULL);
CREATE TABLE webauthn_credentials (
    id TEXT PRIMARY KEY, created_at DATETIME NOT NULL, name TEXT NOT NULL,
    credential_id BLOB NOT NULL, public_key BLOB NOT NULL,
    attestation_type TEXT NOT NULL, transport BLOB NOT NULL,
    user_id TEXT NOT NULL, backup_eligible BOOLEAN NOT NULL, backup_state BOOLEAN NOT NULL,
    aaguid TEXT NOT NULL
);
"""


def cose_key(private_key=None):
    private_key = private_key or ec.generate_private_key(ec.SECP256R1())
    public = private_key.public_key().public_numbers()
    return cbor2.dumps(
        {
            1: 2,
            3: -7,
            -1: 1,
            -2: public.x.to_bytes(32, "big"),
            -3: public.y.to_bytes(32, "big"),
        }
    )


def add_source_user(db, subject, *, admin=False, disabled=False, credential_id=None):
    db.execute("INSERT INTO users VALUES (?, ?)", (subject, disabled))
    if admin:
        db.execute(
            "INSERT INTO user_groups_users VALUES (?, 'admin-group')", (subject,)
        )
    if credential_id is not None:
        public_key = cose_key()
        db.execute(
            "INSERT INTO webauthn_credentials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"key-{subject}",
                1741083072,
                "Phone",
                credential_id,
                public_key,
                "none",
                b'["internal","hybrid"]',
                subject,
                1,
                1,
                "01234567-89ab-cdef-0123-456789abcdef",
            ),
        )
        return public_key
    return None


def make_source(path):
    with sqlite3.connect(path) as db:
        db.executescript(SOURCE_SCHEMA)
        db.execute("INSERT INTO user_groups VALUES ('admin-group', 'admins')")
        alice_key = add_source_user(
            db, "alice-id", admin=True, credential_id=b"alice-credential"
        )
        add_source_user(db, "bob-id", credential_id=b"bob-credential")
    return alice_key


def make_target(path, *, v1=False):
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO users (id, pocket_id_sub, is_admin) VALUES (1, 'alice-id', 0)"
        )
        db.execute(
            "INSERT INTO users (id, pocket_id_sub, is_admin) VALUES (2, 'bob-id', 1)"
        )
        if v1:
            for table in (
                "auth_challenges",
                "auth_links",
                "auth_sessions",
                "auth_passkeys",
                "auth_passkey_imports",
            ):
                db.execute(f'DROP TABLE "{table}"')
            db.execute("DROP INDEX ix_users_webauthn_user_handle")
            for column in ("webauthn_user_handle", "disabled_at", "avatar_version"):
                db.execute(f"ALTER TABLE users DROP COLUMN {column}")


@pytest.fixture
def databases(tmp_path):
    source, target = tmp_path / "pocket-id.db", tmp_path / "miootz.db"
    public_key = make_source(source)
    make_target(target)
    return source, target, public_key


def invoke(
    source,
    target,
    mode="--dry-run",
    rp="auth.example.test",
    *,
    configured_rp="auth.example.test",
    auth_mode="native",
):
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{target}",
            "AUDIT_DATABASE_URL": f"sqlite+aiosqlite:///{target.parent / 'unused-audit.db'}",
            "PUBLIC_APP_URL": "https://app.example.test",
            "WEBAUTHN_RP_ID": configured_rp,
            "WEBAUTHN_AUTH_ORIGIN": f"https://{configured_rp}",
            "AUTH_MODE": auth_mode,
            "SCHEDULER_ENABLED": "false",
        }
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "app.cli_auth",
            "import-passkeys",
            "--source",
            str(source),
            "--source-rp-id",
            rp,
            mode,
        ],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def read(db_path, sql, params=()):
    with sqlite3.connect(db_path) as db:
        return db.execute(sql, params).fetchall()


def test_v1_dry_run_changes_no_database_or_sidecar_and_apply_migrates(tmp_path):
    source, target = tmp_path / "pocket-id.db", tmp_path / "miootz.db"
    public_key = make_source(source)
    make_target(target, v1=True)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    result = invoke(source, target)
    assert result.returncode == 0, result.stderr
    assert "Would import 2 passkeys" in result.stdout
    assert "Administrator promotions: 1" in result.stdout
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert "webauthn_user_handle" not in [
        r[1] for r in read(target, "PRAGMA table_info(users)")
    ]

    result = invoke(source, target, "--apply")
    assert result.returncode == 0, result.stderr
    assert "Imported 2 passkeys" in result.stdout
    users = read(
        target, "SELECT id, webauthn_user_handle, is_admin FROM users ORDER BY id"
    )
    assert users == [
        (1, bytes_to_base64url(b"alice-id"), 1),
        (2, bytes_to_base64url(b"bob-id"), 1),
    ]
    key = read(
        target,
        """
        SELECT credential_id, public_key, sign_count, name, device_type, backed_up,
               transports, created_at, aaguid
        FROM auth_passkeys WHERE user_id = 1
    """,
    )[0]
    assert key[:6] == (b"alice-credential", public_key, 0, "Phone", "multi_device", 1)
    assert json.loads(key[6]) == ["internal", "hybrid"]
    assert key[7] == "2025-03-04 10:11:12.000000"
    assert key[8] == "01234567-89ab-cdef-0123-456789abcdef"
    assert len(read(target, "SELECT * FROM auth_passkey_imports")) == 2
    assert read(target, "SELECT DISTINCT source_rp_id FROM auth_passkey_imports") == [
        ("auth.example.test",)
    ]


async def test_imported_whole_second_timestamp_can_sign_in(databases, monkeypatch):
    from app.api import middleware
    from app.core.config import settings

    source, target, _ = databases
    private_key = ec.generate_private_key(ec.SECP256R1())
    with sqlite3.connect(source) as db:
        db.execute(
            "UPDATE webauthn_credentials SET public_key = ? WHERE user_id = 'alice-id'",
            (cose_key(private_key),),
        )
    result = invoke(source, target, "--apply")
    assert result.returncode == 0, result.stderr

    monkeypatch.setattr(settings, "AUTH_MODE", "native")
    monkeypatch.setattr(settings, "PUBLIC_APP_URL", "https://app.example.test")
    monkeypatch.setattr(settings, "WEBAUTHN_RP_ID", "auth.example.test")
    monkeypatch.setattr(settings, "WEBAUTHN_AUTH_ORIGIN", "https://auth.example.test")
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{target}")
    sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(middleware, "async_session", sessions)

    async def test_database():
        async with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, test_database)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://app.example.test",
            headers={"Origin": "https://app.example.test", "X-Miootz": "1"},
        ) as client:
            response = await client.post("/auth/login/options", json={})
            assert response.status_code == 200, response.text
            data = response.json()
            client_data = json.dumps(
                {
                    "type": "webauthn.get",
                    "challenge": data["publicKey"]["challenge"],
                    "origin": "https://app.example.test",
                }
            ).encode()
            auth_data = (
                hashlib.sha256(b"auth.example.test").digest()
                + b"\x05"
                + struct.pack(">I", 1)
            )
            signature = private_key.sign(
                auth_data + hashlib.sha256(client_data).digest(),
                ec.ECDSA(hashes.SHA256()),
            )
            credential_id = bytes_to_base64url(b"alice-credential")
            verified = await client.post(
                "/auth/login/verify",
                json={
                    "challenge_id": data["challenge_id"],
                    "credential": {
                        "id": credential_id,
                        "rawId": credential_id,
                        "type": "public-key",
                        "response": {
                            "clientDataJSON": bytes_to_base64url(client_data),
                            "authenticatorData": bytes_to_base64url(auth_data),
                            "signature": bytes_to_base64url(signature),
                            "userHandle": bytes_to_base64url(b"alice-id"),
                        },
                    },
                },
            )
            assert verified.status_code == 200, verified.text
            assert (await client.get("/me")).json()["user"]["id"] == 1
    finally:
        await test_engine.dispose()


def test_repeated_apply_preserves_existing_changes_and_deleted_keys(databases):
    source, target, _ = databases
    assert invoke(source, target, "--apply").returncode == 0
    with sqlite3.connect(target) as db:
        db.execute(
            "UPDATE auth_passkeys SET sign_count = 8, name = 'Renamed' WHERE user_id = 2"
        )
        db.execute("DELETE FROM auth_passkeys WHERE user_id = 1")
        db.execute("UPDATE users SET is_admin = 0 WHERE id = 1")
    result = invoke(source, target, "--apply")
    assert result.returncode == 0, result.stderr
    assert "Previously removed and not restored: 1" in result.stdout
    assert read(target, "SELECT user_id, sign_count, name FROM auth_passkeys") == [
        (2, 8, "Renamed")
    ]
    assert read(target, "SELECT is_admin FROM users WHERE id = 1") == [(0,)]

    # A user deletion must not cascade into the import markers, even when the
    # player number is later reused for the same Pocket ID subject.
    with sqlite3.connect(target) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("DELETE FROM users WHERE id = 1")
        db.execute(
            "INSERT INTO users (id, pocket_id_sub, is_admin) VALUES (1, 'alice-id', 0)"
        )
    assert invoke(source, target, "--apply").returncode == 0
    assert read(target, "SELECT user_id FROM auth_passkeys WHERE user_id = 1") == []
    assert read(
        target, "SELECT user_id FROM auth_passkey_imports WHERE user_id = 1"
    ) == [(1,)]


def test_disabled_and_unmatched_accounts_are_not_imported(databases):
    source, target, _ = databases
    with sqlite3.connect(source) as db:
        db.execute("UPDATE users SET disabled = 1 WHERE id = 'alice-id'")
        add_source_user(db, "no-local-player", admin=True, credential_id=b"unmatched")
        add_source_user(
            db, "disabled-local", admin=True, credential_id=b"disabled-local-key"
        )
    with sqlite3.connect(target) as db:
        db.execute(
            "INSERT INTO users (id, pocket_id_sub, is_admin, disabled_at) VALUES "
            "(3, 'disabled-local', 0, '2025-01-01 00:00:00')"
        )
    result = invoke(source, target, "--apply")
    assert result.returncode == 0, result.stderr
    assert "Disabled accounts with passkeys skipped: 2" in result.stdout
    assert "Unmatched Pocket ID accounts with passkeys: 1" in result.stdout
    assert read(target, "SELECT user_id FROM auth_passkeys") == [(2,)]
    assert read(target, "SELECT id, is_admin FROM users ORDER BY id") == [
        (1, 0),
        (2, 1),
        (3, 0),
    ]


@pytest.mark.parametrize(
    "conflict", ["rp", "handle", "key", "public_key", "duplicate", "link", "wal"]
)
def test_conflicts_abort_without_any_target_change(databases, conflict):
    source, target, _ = databases
    if conflict == "handle":
        with sqlite3.connect(target) as db:
            db.execute(
                "UPDATE users SET webauthn_user_handle = 'unrelated-handle' WHERE id = 1"
            )
    elif conflict == "key":
        with sqlite3.connect(target) as db:
            db.execute(
                """
                INSERT INTO auth_passkeys (user_id, credential_id, public_key, sign_count, name,
                    device_type, backed_up, created_at)
                VALUES (2, ?, ?, 0, 'Existing', 'single_device', 0, '2025-01-01')
            """,
                (b"alice-credential", cose_key()),
            )
    elif conflict == "public_key":
        with sqlite3.connect(source) as db:
            db.execute(
                "UPDATE webauthn_credentials SET public_key = ? WHERE user_id = 'alice-id'",
                (b"invalid",),
            )
    elif conflict == "duplicate":
        with sqlite3.connect(source) as db:
            db.execute(
                "UPDATE webauthn_credentials SET credential_id = ? WHERE user_id = 'bob-id'",
                (b"alice-credential",),
            )
    elif conflict == "link":
        with sqlite3.connect(target) as db:
            db.execute("""
                INSERT INTO auth_links (token_hash, user_id, purpose, created_at, expires_at)
                VALUES ('private-link-hash', 2, 'recovery', '2025-01-01', '2099-01-01')
            """)
    elif conflict == "wal":
        Path(f"{target}-wal").write_bytes(b"not a checkpoint")
    before = target.read_bytes()
    result = invoke(
        source,
        target,
        "--apply",
        rp="wrong.example.test" if conflict == "rp" else "auth.example.test",
    )
    assert result.returncode != 0
    assert "Passkey import failed" in result.stderr
    assert "alice-credential" not in result.stderr
    assert "private-link-hash" not in result.stderr
    assert target.read_bytes() == before


def test_write_failure_rolls_back_all_changes_without_printing_credentials(databases):
    source, target, _ = databases
    with sqlite3.connect(target) as db:
        db.execute("""
            CREATE TRIGGER fail_import BEFORE INSERT ON auth_passkeys
            BEGIN SELECT RAISE(ABORT, 'test rejection'); END
        """)
    before = target.read_bytes()
    result = invoke(source, target, "--apply")
    assert result.returncode != 0
    assert "no changes were committed" in result.stderr
    assert "alice-credential" not in result.stderr
    assert target.read_bytes() == before
    assert read(
        target, "SELECT webauthn_user_handle, is_admin FROM users WHERE id = 1"
    ) == [(None, 0)]


def test_v1_migrations_roll_back_when_import_fails(tmp_path):
    source, target = tmp_path / "pocket-id.db", tmp_path / "miootz.db"
    make_source(source)
    make_target(target, v1=True)
    with sqlite3.connect(target) as db:
        db.execute("""
            CREATE TRIGGER fail_user_update BEFORE UPDATE ON users
            BEGIN SELECT RAISE(ABORT, 'test rejection'); END
        """)
    before = target.read_bytes()
    result = invoke(source, target, "--apply")
    assert result.returncode != 0
    assert "no changes were committed" in result.stderr
    assert target.read_bytes() == before
    assert "webauthn_user_handle" not in [
        r[1] for r in read(target, "PRAGMA table_info(users)")
    ]
    assert (
        read(
            target,
            "SELECT name FROM sqlite_master WHERE type='table' AND name='auth_passkey_imports'",
        )
        == []
    )


def test_changed_public_key_for_retired_credential_is_rejected(databases):
    source, target, _ = databases
    assert invoke(source, target, "--apply").returncode == 0
    with sqlite3.connect(target) as db:
        db.execute("DELETE FROM auth_passkeys WHERE user_id = 1")
    with sqlite3.connect(source) as db:
        db.execute(
            "UPDATE webauthn_credentials SET public_key = ? WHERE user_id = 'alice-id'",
            (cose_key(),),
        )
    before = target.read_bytes()
    result = invoke(source, target, "--apply")
    assert result.returncode != 0
    assert "conflicting import record" in result.stderr
    assert target.read_bytes() == before


def test_ledger_rejects_reconfigured_rp_and_import_requires_native_mode(databases):
    source, target, _ = databases
    assert invoke(source, target, "--apply").returncode == 0
    before = target.read_bytes()
    result = invoke(
        source,
        target,
        "--apply",
        rp="new.example.test",
        configured_rp="new.example.test",
    )
    assert result.returncode != 0
    assert "ledger was created for a different RP ID" in result.stderr
    assert target.read_bytes() == before
    result = invoke(source, target, "--apply", auth_mode="transition")
    assert result.returncode != 0
    assert "requires AUTH_MODE=native" in result.stderr
    assert target.read_bytes() == before
