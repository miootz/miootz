"""Integration checks with a software WebAuthn authenticator."""

import argparse
import hashlib
import json
import struct
from datetime import timedelta
from urllib.parse import urlparse

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from webauthn.helpers import bytes_to_base64url

from app.api.main import app
from app.core.config import settings
from app.core.database import Base, async_session, engine
from app.core.timeutil import utcnow
from app.models.auth import AuthLink, AuthPasskey, AuthSession
from app.models.passkey_import import AuthPasskeyImport
from app.models.user import User
from app.models.web_push_subscription import WebPushSubscription
from app.services.native_auth import issue_link, token_hash


ORIGIN = "https://app.test"
HEADERS = {"Origin": ORIGIN, "X-Miootz": "1"}


@pytest.fixture(autouse=True)
async def native_database(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MODE", "native")
    monkeypatch.setattr(settings, "WEBAUTHN_AUTH_ORIGIN", "")
    monkeypatch.setattr(settings, "WEBAUTHN_RP_ID", "")
    monkeypatch.setattr(settings, "PUBLIC_APP_URL", ORIGIN)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield


class Authenticator:
    origin = ORIGIN
    embedded = False

    def __init__(self):
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = (
            b"example-credential-"
            + self.private_key.public_key().public_numbers().x.to_bytes(32, "big")[:8]
        )
        self.handle = None
        self.counter = 0

    def registration(self, options):
        self.handle = options["user"]["id"]
        public = self.private_key.public_key().public_numbers()
        cose = {
            1: 2,
            3: -7,
            -1: 1,
            -2: public.x.to_bytes(32, "big"),
            -3: public.y.to_bytes(32, "big"),
        }
        auth_data = (
            hashlib.sha256(options["rp"]["id"].encode()).digest()
            + b"\x45"
            + struct.pack(">I", 0)
            + bytes(16)
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + cbor2.dumps(cose)
        )
        client_data = json.dumps(
            {
                "type": "webauthn.create",
                "challenge": options["challenge"],
                "origin": self.origin,
                "crossOrigin": self.embedded,
            }
        ).encode()
        ident = bytes_to_base64url(self.credential_id)
        return {
            "id": ident,
            "rawId": ident,
            "type": "public-key",
            "response": {
                "clientDataJSON": bytes_to_base64url(client_data),
                "attestationObject": bytes_to_base64url(
                    cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
                ),
                "transports": ["internal"],
            },
        }

    def assertion(self, options):
        self.counter += 1
        rp = options["rpId"]
        auth_data = (
            hashlib.sha256(rp.encode()).digest()
            + b"\x05"
            + struct.pack(">I", self.counter)
        )
        client_data = json.dumps(
            {
                "type": "webauthn.get",
                "challenge": options["challenge"],
                "origin": self.origin,
                "crossOrigin": self.embedded,
            }
        ).encode()
        signature = self.private_key.sign(
            auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256())
        )
        ident = bytes_to_base64url(self.credential_id)
        return {
            "id": ident,
            "rawId": ident,
            "type": "public-key",
            "response": {
                "clientDataJSON": bytes_to_base64url(client_data),
                "authenticatorData": bytes_to_base64url(auth_data),
                "signature": bytes_to_base64url(signature),
                "userHandle": self.handle,
            },
        }


async def player_and_link(name="Player", purpose="invite"):
    async with async_session() as db:
        user = User(name=name)
        db.add(user)
        await db.flush()
        user_id = user.id
        token, _ = await issue_link(db, user_id, purpose)
        await db.commit()
        return user_id, token


async def enroll(client, token, authenticator):
    options = await client.post(
        "/auth/register/options", json={"token": token}, headers=HEADERS
    )
    assert options.status_code == 200, options.text
    data = options.json()
    credential = authenticator.registration(data["publicKey"])
    response = await client.post(
        "/auth/register/verify",
        json={
            "token": token,
            "challenge_id": data["challenge_id"],
            "credential": credential,
        },
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie
    return data, credential


@pytest.mark.asyncio
async def test_invite_enrollment_real_passkey_login_and_replay():
    user_id, token = await player_and_link()
    authenticator = Authenticator()
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client:
        challenge, credential = await enroll(client, token, authenticator)
        assert (await client.get("/me")).json()["user"]["id"] == user_id
        replay = await client.post(
            "/auth/register/verify",
            json={
                "token": token,
                "challenge_id": challenge["challenge_id"],
                "credential": credential,
            },
            headers=HEADERS,
        )
        assert replay.status_code == 400
        assert (
            await client.post(
                "/auth/link/preview", json={"token": token}, headers=HEADERS
            )
        ).status_code == 400
        assert (await client.post("/auth/logout", headers=HEADERS)).status_code == 200
        options = await client.post("/auth/login/options", json={}, headers=HEADERS)
        data = options.json()
        signed_in = await client.post(
            "/auth/login/verify",
            json={
                "challenge_id": data["challenge_id"],
                "credential": authenticator.assertion(data["publicKey"]),
            },
            headers=HEADERS,
        )
        assert signed_in.status_code == 200, signed_in.text
        assert (await client.get("/me")).json()["user"]["id"] == user_id


@pytest.mark.asyncio
async def test_step_up_cannot_switch_accounts_and_revoked_challenge_cannot_add_key():
    _, alice_link = await player_and_link("Alice")
    _, bob_link = await player_and_link("Bob")
    alice, bob = Authenticator(), Authenticator()
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as other:
        await enroll(other, bob_link, bob)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client:
        await enroll(client, alice_link, alice)
        add_key = await client.post("/auth/register/options", json={}, headers=HEADERS)
        step_up = await client.post("/auth/login/options", json={}, headers=HEADERS)
        assert step_up.status_code == 200
        assert [x["id"] for x in step_up.json()["publicKey"]["allowCredentials"]] == [
            bytes_to_base64url(alice.credential_id)
        ]
        wrong_key = await client.post(
            "/auth/login/verify",
            json={
                "challenge_id": step_up.json()["challenge_id"],
                "credential": bob.assertion(step_up.json()["publicKey"]),
            },
            headers=HEADERS,
        )
        assert wrong_key.status_code in (400, 403)
        assert (await client.post("/auth/logout", headers=HEADERS)).status_code == 200
        new_key = Authenticator()
        denied = await client.post(
            "/auth/register/verify",
            json={
                "challenge_id": add_key.json()["challenge_id"],
                "credential": new_key.registration(add_key.json()["publicKey"]),
            },
            headers=HEADERS,
        )
        assert denied.status_code in (401, 403)
    async with async_session() as db:
        assert len(list(await db.scalars(select(AuthPasskey)))) == 2
        assert (await db.get(AuthLink, token_hash(bob_link))).consumed_at is not None


@pytest.mark.asyncio
async def test_recovery_revokes_other_credentials_sessions_and_links():
    user_id, invite = await player_and_link()
    old = Authenticator()
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client:
        await enroll(client, invite, old)
        old_cookie = client.cookies["miootz_session"]
        async with async_session() as db:
            db.add(
                AuthPasskeyImport(
                    credential_id=old.credential_id,
                    source_user_id="prior-account",
                    user_id=user_id,
                    public_key_sha256="0" * 64,
                    source_rp_id="app.test",
                )
            )
            db.add(
                WebPushSubscription(
                    user_id=user_id,
                    endpoint="https://push.example/device",
                    p256dh="key",
                    auth="secret",
                )
            )
            recovery, _ = await issue_link(db, user_id, "recovery")
            await db.commit()
        replacement = Authenticator()
        await enroll(client, recovery, replacement)
        async with async_session() as db:
            credentials = list(
                await db.scalars(
                    select(AuthPasskey).where(AuthPasskey.user_id == user_id)
                )
            )
            assert len(credentials) == 1
            assert credentials[0].credential_id == replacement.credential_id
            assert await db.get(AuthPasskeyImport, old.credential_id) is not None
            sessions = list(
                await db.scalars(
                    select(AuthSession).where(AuthSession.user_id == user_id)
                )
            )
            assert sum(s.revoked_at is None for s in sessions) == 1
            assert (
                list(
                    await db.scalars(
                        select(WebPushSubscription).where(
                            WebPushSubscription.user_id == user_id
                        )
                    )
                )
                == []
            )
        client.cookies.set(
            "miootz_session", old_cookie, domain=urlparse(ORIGIN).hostname, path="/"
        )
        assert (await client.get("/me")).status_code == 401


@pytest.mark.asyncio
async def test_bad_origin_and_failed_ceremony_cannot_replay():
    user_id, token = await player_and_link()
    authenticator = Authenticator()
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client:
        invalid_origin = await client.post(
            "/auth/register/options",
            json={"token": token},
            headers={"Origin": "https://evil.test", "X-Miootz": "1"},
        )
        assert invalid_origin.status_code == 403
        data = (
            await client.post(
                "/auth/register/options", json={"token": token}, headers=HEADERS
            )
        ).json()
        credential = authenticator.registration(data["publicKey"])
        valid = credential["response"]["clientDataJSON"]
        bad_data = json.dumps(
            {
                "type": "webauthn.create",
                "challenge": data["publicKey"]["challenge"],
                "origin": "https://evil.test",
            }
        ).encode()
        credential["response"]["clientDataJSON"] = bytes_to_base64url(bad_data)
        body = {
            "token": token,
            "challenge_id": data["challenge_id"],
            "credential": credential,
        }
        assert (
            await client.post("/auth/register/verify", json=body, headers=HEADERS)
        ).status_code == 400
        credential["response"]["clientDataJSON"] = valid
        assert (
            await client.post("/auth/register/verify", json=body, headers=HEADERS)
        ).status_code == 400
    async with async_session() as db:
        assert (await db.get(User, user_id)).webauthn_user_handle is None
        assert (await db.get(AuthLink, token_hash(token))).consumed_at is None


@pytest.mark.asyncio
async def test_sensitive_actions_require_recent_passkey_and_admin_recovery_requires_cli():
    user_id, token = await player_and_link()
    authenticator = Authenticator()
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client:
        await enroll(client, token, authenticator)
        async with async_session() as db:
            session = await db.scalar(
                select(AuthSession).where(AuthSession.user_id == user_id)
            )
            session.authenticated_at = utcnow() - timedelta(minutes=11)
            admin = User(name="Admin", is_admin=True)
            db.add(admin)
            await db.flush()
            with pytest.raises(ValueError):
                await issue_link(db, admin.id, "recovery")
            await db.commit()
        assert (
            await client.post("/auth/register/options", json={}, headers=HEADERS)
        ).status_code == 403
        options = (
            await client.post("/auth/login/options", json={}, headers=HEADERS)
        ).json()
        result = await client.post(
            "/auth/login/verify",
            json={
                "challenge_id": options["challenge_id"],
                "credential": authenticator.assertion(options["publicKey"]),
            },
            headers=HEADERS,
        )
        assert result.status_code == 200, result.text
        assert (
            await client.post("/auth/register/options", json={}, headers=HEADERS)
        ).status_code == 200


async def test_logout_only_detaches_this_browser_and_blocks_switching_players():
    uid, invite = await player_and_link()
    _, other_link = await player_and_link("Another player")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url=ORIGIN, headers=HEADERS
    ) as client:
        await enroll(client, invite, Authenticator())
        result = await client.post("/auth/register/options", json={"token": other_link})
        assert result.status_code == 409
        async with async_session() as db:
            for device in ("phone", "laptop"):
                db.add(
                    WebPushSubscription(
                        user_id=uid,
                        endpoint=f"https://push.example/{device}",
                        auth="test",
                        p256dh="test",
                    )
                )
            await db.commit()
        result = await client.post(
            "/auth/logout", json={"push_endpoint": "https://push.example/phone"}
        )
        assert result.status_code == 200
        assert (await client.get("/me")).status_code == 401
    async with async_session() as db:
        assert list(await db.scalars(select(WebPushSubscription.endpoint))) == [
            "https://push.example/laptop"
        ]


@pytest.mark.asyncio
async def test_retained_host_serves_only_discovery_and_isolated_window(monkeypatch):
    monkeypatch.setattr(settings, "WEBAUTHN_RP_ID", "auth.test")
    monkeypatch.setattr(settings, "WEBAUTHN_AUTH_ORIGIN", "https://auth.test")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://auth.test") as client:
        assert (await client.get("/.well-known/webauthn")).json() == {"origins": [ORIGIN]}
        popup = await client.get("/passkey")
        assert popup.status_code == 200 and ORIGIN in popup.text
        assert "frame-ancestors 'none'" in popup.headers["content-security-policy"]
        assert "set-cookie" not in popup.headers
        assert (await client.get("/auth/config")).status_code == 404
        assert (await client.post("/auth/login/options", headers=HEADERS)).status_code == 404
        assert (await client.get("https://auth.test:444/passkey")).status_code == 404
        assert (await client.get(ORIGIN + "/passkey")).status_code in (401, 404)


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [ORIGIN, "https://auth.test"])
async def test_retained_rp_signin(monkeypatch, origin):
    monkeypatch.setattr(settings, "WEBAUTHN_RP_ID", "auth.test")
    monkeypatch.setattr(settings, "WEBAUTHN_AUTH_ORIGIN", "https://auth.test")
    _, token = await player_and_link()
    key = Authenticator()
    key.origin = origin
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client:
        data, _ = await enroll(client, token, key)
        assert data["publicKey"]["rp"]["id"] == "auth.test"
        assert data["auth_origin"] == "https://auth.test"
        await client.post("/auth/logout", headers=HEADERS)
        for key.origin, key.embedded, expected in [
            ("https://other.test", False, 400), (origin, True, 400), (origin, False, 200)
        ]:
            options = (await client.post("/auth/login/options", json={}, headers=HEADERS)).json()
            assert options["publicKey"]["rpId"] == "auth.test"
            result = await client.post("/auth/login/verify", headers=HEADERS, json={
                "challenge_id": options["challenge_id"], "credential": key.assertion(options["publicKey"]),
            })
            assert result.status_code == expected, result.text


@pytest.mark.parametrize("target", ["", "http://auth.test", "https://other.test", "https://auth.test/path"])
def test_mismatched_retained_origin_fails_closed(monkeypatch, target):
    from app.services.native_auth import relying_party

    monkeypatch.setattr(settings, "WEBAUTHN_RP_ID", "auth.test")
    monkeypatch.setattr(settings, "WEBAUTHN_AUTH_ORIGIN", target)
    with pytest.raises(RuntimeError):
        relying_party()


@pytest.mark.asyncio
async def test_imported_rp_cannot_silently_change_on_restart(monkeypatch):
    from app.services.native_auth import check_imported_rp

    async with async_session() as db:
        db.add(AuthPasskeyImport(
            credential_id=b"credential", source_user_id="subject", user_id=1,
            public_key_sha256="0" * 64, source_rp_id="auth.test",
        ))
        await db.flush()
        with pytest.raises(RuntimeError, match="original WebAuthn RP ID"):
            await check_imported_rp(db)
        monkeypatch.setattr(settings, "WEBAUTHN_RP_ID", "auth.test")
        monkeypatch.setattr(settings, "WEBAUTHN_AUTH_ORIGIN", "https://auth.test")
        await check_imported_rp(db)


async def test_cli_bootstrap_status_and_admin_recovery_exclude_guests(capsys):
    from app.cli_auth import run

    await run(argparse.Namespace(command="bootstrap", name="Admin", user_id=None))
    bootstrap_output = capsys.readouterr().out
    assert "/welcome#t=" in bootstrap_output
    async with async_session() as db:
        admin = await db.scalar(select(User).where(User.is_admin.is_(True)))
        admin_id = admin.id
        db.add_all([User(name="Pending"), User(name="Guest", is_guest=True)])
        await db.flush()
        guest_id = await db.scalar(select(User.id).where(User.is_guest.is_(True)))
        await db.commit()

    await run(argparse.Namespace(command="status"))
    status_output = capsys.readouterr().out
    assert "Pending enrollment: 2" in status_output
    assert f"Player {admin_id} (admin)" in status_output
    assert f"Player {guest_id}" not in status_output

    with pytest.raises(SystemExit, match="existing active player"):
        await run(argparse.Namespace(command="recover", user_id=guest_id))
    await run(argparse.Namespace(command="recover", user_id=admin_id))
    assert "single-use recovery link" in capsys.readouterr().out
    async with async_session() as db:
        links = list(await db.scalars(select(AuthLink).where(AuthLink.user_id == admin_id)))
        assert len(links) == 2
        assert sum(link.consumed_at is None for link in links) == 1
        assert next(link for link in links if link.consumed_at is None).purpose == "recovery"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["success", "wrong_key", "wrong_handle", "invalid_signature"])
async def test_missing_handle_requires_fresh_credential_bound_assertion(case):
    user_id, token = await player_and_link()
    key, second = Authenticator(), Authenticator()
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN, headers=HEADERS) as client:
        await enroll(client, token, key)
        if case == "wrong_key":
            options = (await client.post("/auth/register/options", json={})).json()
            added = await client.post("/auth/register/verify", json={
                "challenge_id": options["challenge_id"],
                "credential": second.registration(options["publicKey"]),
            })
            assert added.status_code == 200
        await client.post("/auth/logout")
        options = (await client.post("/auth/login/options", json={})).json()
        credential = key.assertion(options["publicKey"])
        credential["response"].pop("userHandle")
        if case == "invalid_signature":
            credential["response"]["signature"] = "AAAA"
        first = {"challenge_id": options["challenge_id"], "credential": credential}
        result = await client.post("/auth/login/verify", json=first)
        assert "set-cookie" not in result.headers
        assert (await client.get("/me")).status_code == 401
        if case == "invalid_signature":
            assert result.status_code == 400 and "retry" not in result.json()
            return
        assert result.json()["ok"] is False
        retry = result.json()["retry"]
        assert retry["publicKey"]["challenge"] != options["publicKey"]["challenge"]
        assert [x["id"] for x in retry["publicKey"]["allowCredentials"]] == [credential["id"]]
        assert (await client.post("/auth/login/verify", json=first)).status_code == 400
        signed = (second if case == "wrong_key" else key).assertion(retry["publicKey"])
        signed["response"]["userHandle"] = "wrong" if case == "wrong_handle" else None
        payload = {"challenge_id": retry["challenge_id"], "credential": signed}
        result = await client.post("/auth/login/verify", json=payload)
        if case == "success":
            assert result.json() == {"ok": True}
            assert (await client.get("/me")).json()["user"]["id"] == user_id
        else:
            assert result.status_code == 400
            assert (await client.get("/me")).status_code == 401
        assert (await client.post("/auth/login/verify", json=payload)).status_code == 400
