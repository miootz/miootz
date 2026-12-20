"""Import passkeys from an offline Pocket ID 2.19.3 SQLite database.

Both files must be stopped and checkpointed.  In particular, immutable SQLite
reads ignore a WAL, so refuse files with pending sidecars instead of importing a
possibly stale snapshot.  Never copy or print credential material.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.engine.url import make_url
from webauthn.helpers import (
    bytes_to_base64url,
    decode_credential_public_key,
    decoded_public_key_to_cryptography,
)
from webauthn.helpers.algorithms import get_ec2_sig_alg, is_rsa_pkcs, is_rsa_pss


class ImportProblem(Exception):
    """The operator must resolve a preflight conflict before importing."""


@dataclass(frozen=True)
class SourceKey:
    subject: str
    credential_id: bytes
    public_key: bytes
    name: str
    created_at: datetime
    device_type: str
    backed_up: bool
    transports: str
    aaguid: str | None


@dataclass
class Source:
    users: dict[str, bool]  # subject -> disabled
    admins: set[str]
    keys: list[dict]


@dataclass
class Target:
    users: list[dict]
    keys: list[dict]
    markers: list[dict]
    links: list[dict]


@dataclass
class PlannedKey:
    source: SourceKey
    user_id: int
    insert_key: bool
    insert_marker: bool


@dataclass
class Plan:
    keys: list[PlannedKey]
    handles: dict[int, str]
    promotions: set[int]
    unmatched: int
    disabled: int
    retired: int

    @property
    def changes(self) -> bool:
        return bool(
            self.handles
            or self.promotions
            or any(key.insert_key or key.insert_marker for key in self.keys)
        )

    def describe(self, dry_run: bool) -> None:
        verb = "Would import" if dry_run else "Imported"
        print(f"{verb} {sum(k.insert_key for k in self.keys)} passkeys.")
        print(f"Already present: {sum(not k.insert_key for k in self.keys)}")
        print(f"Previously removed and not restored: {self.retired}")
        print(f"Unmatched Pocket ID accounts with passkeys: {self.unmatched}")
        print(f"Disabled accounts with passkeys skipped: {self.disabled}")
        print(f"Administrator promotions: {len(self.promotions)}")
        if dry_run:
            print("Dry run only: neither database was changed.")


def _database_path(url: str) -> Path:
    try:
        parsed = make_url(url)
    except Exception as exc:
        raise ImportProblem("DATABASE_URL is invalid.") from exc
    if not parsed.drivername.startswith("sqlite") or not parsed.database:
        raise ImportProblem("The target must be an existing SQLite database file.")
    if parsed.database == ":memory:" or parsed.query:
        raise ImportProblem("The target must be an existing SQLite database file.")
    return Path(parsed.database).expanduser().resolve()


def _check_quiescent(path: Path) -> None:
    if not path.is_file():
        raise ImportProblem(f"Database file does not exist: {path}")
    for suffix in ("-wal", "-journal"):
        sidecar = Path(f"{path}{suffix}")
        if sidecar.exists() and sidecar.stat().st_size:
            raise ImportProblem(
                f"Database has a non-empty {suffix} file: {path}. "
                "Stop its service and checkpoint the database before importing."
            )


def _read_snapshot(path: Path, loader):
    _check_quiescent(path)
    before = path.stat()
    try:
        # immutable=1 prevents SQLite from creating or changing any sidecar.
        with sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True) as db:
            db.row_factory = sqlite3.Row
            result = loader(lambda sql: [dict(row) for row in db.execute(sql)])
    except sqlite3.Error as exc:
        raise ImportProblem(
            f"Could not read the SQLite database: {path} ({exc})"
        ) from exc
    _check_quiescent(path)
    after = path.stat()
    if (before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise ImportProblem(f"Database changed while it was being read: {path}")
    return result


def _read_source(query) -> Source:
    rows = query("SELECT id, disabled FROM users")
    users = {}
    for row in rows:
        subject, disabled = row["id"], row["disabled"]
        if not isinstance(subject, str) or not subject or disabled not in (0, 1):
            raise ImportProblem(
                "Pocket ID contains an invalid user ID or disabled flag."
            )
        if subject in users:
            raise ImportProblem("Pocket ID contains duplicate user IDs.")
        users[subject] = bool(disabled)
    admins = {
        row["user_id"]
        for row in query(
            "SELECT m.user_id FROM user_groups_users AS m "
            "JOIN user_groups AS g ON g.id = m.user_group_id WHERE g.name = 'admins'"
        )
    }
    keys = query(
        "SELECT user_id, id, created_at, name, credential_id, public_key, "
        "attestation_type, transport, backup_eligible, backup_state, aaguid "
        "FROM webauthn_credentials"
    )
    return Source(users, admins, keys)


def _read_target(query) -> Target:
    names = {
        r["name"] for r in query("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "users" not in names:
        raise ImportProblem("The target database has no users table.")
    columns = {r["name"] for r in query('PRAGMA table_info("users")')}
    if not {"id", "pocket_id_sub"}.issubset(columns):
        raise ImportProblem("The target users table has no Pocket ID subject column.")
    optional = [
        f'"{col}"' if col in columns else f"NULL AS {col}"
        for col in ("webauthn_user_handle", "disabled_at", "is_admin")
    ]
    users = query(f"SELECT id, pocket_id_sub, {', '.join(optional)} FROM users")
    keys = (
        query("SELECT user_id, credential_id, public_key FROM auth_passkeys")
        if "auth_passkeys" in names
        else []
    )
    markers = (
        query(
            "SELECT credential_id, pocket_id_sub, user_id, public_key_sha256, source_rp_id "
            "FROM auth_passkey_imports"
        )
        if "auth_passkey_imports" in names
        else []
    )
    links = (
        query("SELECT user_id, expires_at, consumed_at FROM auth_links")
        if "auth_links" in names
        else []
    )
    return Target(users, keys, markers, links)


def _datetime(value, label: str) -> datetime:
    try:
        if isinstance(value, int) and not isinstance(value, bool):
            parsed = datetime.fromtimestamp(value, UTC)
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            raise ValueError
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(UTC).replace(tzinfo=None)
        return parsed
    except (ValueError, OverflowError, OSError) as exc:
        raise ImportProblem(f"Invalid {label} timestamp in the database.") from exc


def _source_key(row: dict) -> SourceKey:
    subject = row["user_id"]
    raw_handle = subject.encode("utf-8")
    if not 1 <= len(raw_handle) <= 64:
        raise ImportProblem("A Pocket ID user ID exceeds the WebAuthn handle limit.")
    credential_id, public_key = row["credential_id"], row["public_key"]
    if not isinstance(credential_id, bytes) or not 1 <= len(credential_id) <= 1023:
        raise ImportProblem("Pocket ID contains an invalid credential ID.")
    if not isinstance(public_key, bytes) or not public_key:
        raise ImportProblem("Pocket ID contains an invalid passkey public key.")
    try:
        decoded = decode_credential_public_key(public_key)
        key = decoded_public_key_to_cryptography(decoded)
        if isinstance(key, EllipticCurvePublicKey):
            get_ec2_sig_alg(decoded.alg)
        elif isinstance(key, RSAPublicKey) and not (
            is_rsa_pkcs(decoded.alg) or is_rsa_pss(decoded.alg)
        ):
            raise ValueError("unsupported RSA algorithm")
    except Exception as exc:
        raise ImportProblem(
            "Pocket ID contains an invalid or unsupported passkey public key."
        ) from exc
    try:
        transports = json.loads(row["transport"])
        if transports is None:
            transports = []
        if (
            not isinstance(transports, list)
            or not all(
                isinstance(item, str) and 1 <= len(item) <= 32 for item in transports
            )
            or len(transports) > 10
        ):
            raise ValueError
        if row["backup_eligible"] not in (0, 1) or row["backup_state"] not in (0, 1):
            raise ValueError
        if row["backup_state"] and not row["backup_eligible"]:
            raise ValueError
        aaguid = str(UUID(row["aaguid"])) if row["aaguid"] else None
        name = row["name"]
        if not isinstance(name, str):
            raise ValueError
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ImportProblem("Pocket ID contains invalid passkey metadata.") from exc
    return SourceKey(
        subject=subject,
        credential_id=credential_id,
        public_key=public_key,
        name=name.strip()[:100] or "Passkey",
        created_at=_datetime(row["created_at"], "passkey creation"),
        device_type="multi_device" if row["backup_eligible"] else "single_device",
        backed_up=bool(row["backup_state"]),
        transports=json.dumps(transports),
        aaguid=aaguid,
    )


def _plan(source: Source, target: Target, source_rp_id: str) -> Plan:
    if any(marker["source_rp_id"] != source_rp_id for marker in target.markers):
        raise ImportProblem("The import ledger was created for a different RP ID.")
    by_subject = {}
    handles = {}
    for user in target.users:
        subject = user["pocket_id_sub"]
        handle = user["webauthn_user_handle"]
        if subject is not None:
            if subject in by_subject:
                raise ImportProblem("The target has duplicate Pocket ID subjects.")
            by_subject[subject] = user
        if handle:
            if handle in handles:
                raise ImportProblem("The target has duplicate WebAuthn user handles.")
            handles[handle] = user["id"]
    existing = {key["credential_id"]: key for key in target.keys}
    markers = {marker["credential_id"]: marker for marker in target.markers}
    if len(existing) != len(target.keys) or len(markers) != len(target.markers):
        raise ImportProblem("The target has duplicate credential IDs.")
    previously_imported = {(m["pocket_id_sub"], m["user_id"]) for m in target.markers}
    live_links = {
        link["user_id"]
        for link in target.links
        if link["consumed_at"] is None
        and _datetime(link["expires_at"], "link expiry")
        > datetime.now(UTC).replace(tzinfo=None)
    }
    grouped = defaultdict(list)
    seen = set()
    for row in source.keys:
        subject = row["user_id"]
        if subject not in source.users:
            raise ImportProblem("Pocket ID contains a passkey for a missing user.")
        ident = row["credential_id"]
        if not isinstance(ident, bytes) or ident in seen:
            raise ImportProblem(
                "Pocket ID contains an invalid or duplicate credential ID."
            )
        seen.add(ident)
        grouped[subject].append(row)

    plan = Plan([], {}, set(), 0, 0, 0)
    for subject, rows in grouped.items():
        user = by_subject.get(subject)
        if source.users[subject] or (user and user["disabled_at"] is not None):
            plan.disabled += 1
            continue
        if user is None:
            plan.unmatched += 1
            continue
        uid = user["id"]
        expected_handle = bytes_to_base64url(subject.encode("utf-8"))
        if user["webauthn_user_handle"] not in (None, "", expected_handle):
            raise ImportProblem(f"Player {uid} has a different WebAuthn user handle.")
        if expected_handle in handles and handles[expected_handle] != uid:
            raise ImportProblem(
                f"Player {uid}'s WebAuthn user handle is already in use."
            )
        candidates = []
        for row in rows:
            key = _source_key(row)
            digest = hashlib.sha256(key.public_key).hexdigest()
            marker = markers.get(key.credential_id)
            old = existing.get(key.credential_id)
            if marker and (
                marker["pocket_id_sub"] != subject
                or marker["user_id"] != uid
                or marker["public_key_sha256"] != digest
            ):
                raise ImportProblem(f"Player {uid} has a conflicting import record.")
            if old and (old["user_id"] != uid or old["public_key"] != key.public_key):
                raise ImportProblem(f"Player {uid} has a conflicting credential ID.")
            if marker and not old:
                plan.retired += 1
                continue
            candidates.append(PlannedKey(key, uid, old is None, marker is None))
        if not candidates:
            continue
        if uid in live_links:
            raise ImportProblem(
                f"Player {uid} has an active enrollment or recovery link. "
                "Resolve it before importing."
            )
        if not user["webauthn_user_handle"]:
            plan.handles[uid] = expected_handle
        if (
            subject in source.admins
            and not user["is_admin"]
            and (subject, uid) not in previously_imported
        ):
            plan.promotions.add(uid)
        plan.keys.extend(candidates)
    return plan


async def import_passkeys(source_path: str, source_rp_id: str, dry_run: bool) -> None:
    """Preflight without writes; apply migrations and import in one transaction."""
    from app.core.config import settings

    if settings.AUTH_MODE != "native":
        raise ImportProblem("Passkey import requires AUTH_MODE=native.")
    source_file = Path(source_path).expanduser().resolve()
    target_file = _database_path(settings.DATABASE_URL)
    if source_file == target_file or (
        source_file.exists()
        and target_file.exists()
        and source_file.samefile(target_file)
    ):
        raise ImportProblem("The source and target must be different database files.")
    _check_quiescent(source_file)
    _check_quiescent(target_file)

    # Importing native_auth registers the configured DB engine. Validate that
    # the target exists first, so even the dry-run path cannot create a parent.
    from app.services.native_auth import relying_party

    if source_rp_id != relying_party()[0]:
        raise ImportProblem("The source RP ID must exactly match the Miootz RP ID.")
    source = _read_snapshot(source_file, _read_source)
    target = _read_snapshot(target_file, _read_target)
    plan = _plan(source, target, source_rp_id)
    if dry_run:
        plan.describe(dry_run=True)
        return

    # These imports register all models before create_all, exactly as startup
    # does. BEGIN IMMEDIATE protects both the recheck and all subsequent DDL
    # and writes, including the normal migrations, until one final commit.
    from app.api.main import app  # noqa: F401
    from app.core.database import Base, engine
    from app.core.migrations import run_sqlite_migrations
    from app.models.passkey_import import AuthPasskeyImport  # noqa: F401

    async with engine.connect() as conn:
        try:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            await conn.run_sync(Base.metadata.create_all)
            await run_sqlite_migrations(conn)

            def recheck(sync_conn):
                return _read_target(
                    lambda sql: [
                        dict(row) for row in sync_conn.exec_driver_sql(sql).mappings()
                    ]
                )

            plan = _plan(source, await conn.run_sync(recheck), source_rp_id)
            for uid, handle in plan.handles.items():
                await conn.execute(
                    text(
                        "UPDATE users SET webauthn_user_handle = :handle WHERE id = :id"
                    ),
                    {"handle": handle, "id": uid},
                )
            for uid in plan.promotions:
                await conn.execute(
                    text("UPDATE users SET is_admin = 1 WHERE id = :id"), {"id": uid}
                )
            for item in plan.keys:
                key = item.source
                if item.insert_key:
                    await conn.execute(
                        text("""
                        INSERT INTO auth_passkeys
                          (user_id, credential_id, public_key, sign_count, name,
                           device_type, backed_up, transports, created_at, aaguid)
                        VALUES
                          (:user_id, :credential_id, :public_key, 0, :name,
                           :device_type, :backed_up, :transports, :created_at, :aaguid)
                        """).bindparams(bindparam("created_at", type_=DateTime())),
                        {
                            "user_id": item.user_id,
                            "credential_id": key.credential_id,
                            "public_key": key.public_key,
                            "name": key.name,
                            "device_type": key.device_type,
                            "backed_up": key.backed_up,
                            "transports": key.transports,
                            "created_at": key.created_at,
                            "aaguid": key.aaguid,
                        },
                    )
                if item.insert_marker:
                    await conn.execute(
                        text("""
                        INSERT INTO auth_passkey_imports
                          (credential_id, pocket_id_sub, user_id, public_key_sha256, source_rp_id)
                        VALUES (:credential_id, :subject, :user_id, :digest, :source_rp_id)
                    """),
                        {
                            "credential_id": key.credential_id,
                            "subject": key.subject,
                            "user_id": item.user_id,
                            "digest": hashlib.sha256(key.public_key).hexdigest(),
                            "source_rp_id": source_rp_id,
                        },
                    )
            await conn.commit()
        except ImportProblem:
            await conn.rollback()
            raise
        except Exception as exc:
            await conn.rollback()
            # SQLAlchemy errors can include SQL parameters containing public
            # keys and credential IDs. Do not copy those into console logs.
            raise ImportProblem(
                f"The import transaction failed ({type(exc).__name__}); no changes were committed."
            ) from None
    plan.describe(dry_run=False)
