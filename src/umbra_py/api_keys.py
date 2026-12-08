"""Optional API keys for the hosted ``umbra serve --public`` process.

Anonymous callers keep the per-IP token bucket. A key whose token starts
with ``umbra_`` is a second bucket: 600 requests per minute, burst 64.
Any other ``Authorization`` value stays on the anonymous bucket.

Keys live in ``api-keys.db`` beside ``usage-stats.json`` (itself beside
``catalog.db`` on the hosted ``/data`` volume). Each authenticate and
revoke reads that database. The server never rewrites a row from memory,
so ``umbra keys revoke`` in another process takes effect on the next
request and a later sign-up cannot clear it. The database stores a
SHA-256 of the secret, the contact email, the optional signup fields,
``created_at``, whether the key is revoked, and the sign-up network (an
IPv4 address or an IPv6 ``/64``). It does not store the secret. Email
verification is intentionally absent: there is no mail-provider secret
to send one with.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .exceptions import UmbraError

logger = logging.getLogger(__name__)

#: Sustained requests per minute for one valid key. Anonymous traffic stays
#: on :data:`umbra_py.serve.PUBLIC_RATE_LIMIT`.
API_KEY_RATE_LIMIT = 600
#: Tokens the keyed bucket holds. A script that fires a couple of dozen
#: ``/search`` calls back to back spends these, then continues at the
#: sustained rate. Anonymous burst stays :data:`umbra_py.serve.PUBLIC_RATE_BURST`.
API_KEY_BURST = 64
API_KEY_WINDOW_S = 60.0

#: Accepted sign-up attempts per network. The window is one hour. Attempts
#: that fail validation do not spend a token; accepted sign-up attempts do.
SIGNUP_RATE_LIMIT = 5
SIGNUP_BURST = 3
SIGNUP_WINDOW_S = 3600.0

#: Active (non-revoked) keys. Revoked rows do not count, and there is no
#: file-size cap: the counts are what stop one network from filling the store.
ACTIVE_KEYS_PER_EMAIL = 3
ACTIVE_KEYS_PER_NET = 25

#: A sign-up body larger than this is refused before it is parsed.
SIGNUP_MAX_BODY_BYTES = 8192

#: Env var a hosted client may set. Not required, and not a pepper.
API_KEY_CLIENT_ENV = "UMBRA_API_KEY"

#: Shown once, in the create response. Not recoverable later.
ISSUED_MESSAGE = "Copy this key now. It is shown only once and cannot be recovered."

_KEY_PREFIX = "umbra_"
_OPTIONAL_MAX = 200
_EMAIL_MAX = 254
_TOKEN_MAX = 200
_KEY_ID_HEX = 12
_KEYS_NAME = "api-keys.db"
_DB_TIMEOUT_S = 5.0

_EMAIL = re.compile(
    r"[a-z0-9][a-z0-9.!#$%&'*+/=?^_`{|}~-]{0,63}"
    r"@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS keys (
    digest TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    name TEXT,
    organization TEXT,
    intended_use TEXT,
    created_at TEXT NOT NULL,
    revoked INTEGER NOT NULL,
    signup_net TEXT NOT NULL
)
"""


class SignupError(ValueError):
    """The sign-up body is missing a field or a field is not acceptable."""


class KeyCapError(Exception):
    """The email or the network is already at its active-key cap."""


def keys_path_for(index_path: str | os.PathLike[str] | None) -> Path:
    """``api-keys.db`` beside the catalog index, next to ``usage-stats.json``.

    The hosted process keeps the index on the ``/data`` volume. A redeploy
    that keeps that volume keeps the keys. This is the directory
    :func:`umbra_py.usage_stats.stats_path_for` already chose.
    """
    from .usage_stats import stats_path_for  # noqa: PLC0415

    return stats_path_for(index_path).with_name(_KEYS_NAME)


def digest_key(secret: str) -> str:
    """SHA-256 of the secret, prefixed so the column names the algorithm."""
    digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def key_id_for(digest: str) -> str:
    """Short id logged instead of the secret: the first 12 hex digits of the hash."""
    hexpart = digest.split(":", 1)[1]
    return hexpart[:_KEY_ID_HEX]


def _normalize_key_id(value: str) -> str:
    """The 12 hex digits ``umbra keys export`` prints. Raises when it is not that."""
    text = value.strip().lower()
    if len(text) != _KEY_ID_HEX or any(ch not in "0123456789abcdef" for ch in text):
        raise UmbraError("key_id must be 12 hex digits.")
    return text


def mint_secret() -> str:
    """A new key. The ``umbra_`` prefix marks it as one of ours; it is not a password."""
    return _KEY_PREFIX + secrets.token_urlsafe(32)


def hosted_auth_headers() -> dict[str, str]:
    """``Authorization`` for a hosted client when ``UMBRA_API_KEY`` is a key.

    Empty when the variable is unset or is not an ``umbra_`` token. Callers
    that talk to the hosted API merge this in. It is not added to the shared
    session, which also fetches the public S3 archive.
    """
    raw = os.environ.get(API_KEY_CLIENT_ENV, "").strip()
    if not raw.startswith(_KEY_PREFIX) or len(raw) > _TOKEN_MAX or any(ch.isspace() for ch in raw):
        return {}
    return {"Authorization": f"Bearer {raw}"}


def network_key(value: str | None) -> str:
    """The sign-up bucket: a full IPv4 address, or an IPv6 ``/64``.

    An address that is already a ``/64`` stays that network. An
    IPv4-mapped IPv6 address uses the IPv4 form. Anything that is not an
    address (the TestClient ``"testclient"`` peer) is kept as given.
    """
    if not value:
        return "unknown"
    text = value.split("%", 1)[0].strip()
    if not text:
        return "unknown"
    if "/" in text:
        try:
            parsed = ipaddress.ip_network(text, strict=False)
        except ValueError:
            return text
        if parsed.version == 6:
            collapsed = ipaddress.IPv6Network((parsed.network_address, 64), strict=False)
            return f"{collapsed.network_address}/64"
        return str(parsed.network_address)
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return text
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return str(mapped)
        collapsed = ipaddress.IPv6Network((ip, 64), strict=False)
        return f"{collapsed.network_address}/64"
    return str(ip)


def _stamp(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _optional_text(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SignupError(f"{field} must be a string.")
    text = value.strip()
    if not text:
        return None
    if len(text) > _OPTIONAL_MAX or not text.isprintable():
        raise SignupError(
            f"{field} must be a single printable line of at most {_OPTIONAL_MAX} characters."
        )
    return text


def normalize_email(value: str) -> str:
    """Strip and lowercase. Raises :class:`SignupError` when it is not an address."""
    if not isinstance(value, str):
        raise SignupError("email is not a valid address.")
    text = value.strip().lower()
    if not text or len(text) > _EMAIL_MAX or not text.isprintable() or not _EMAIL.fullmatch(text):
        raise SignupError("email is not a valid address.")
    return text


def signup_from_mapping(data: Mapping[str, Any]) -> Signup:
    """The four sign-up fields. Anything else in ``data`` is ignored, not stored."""
    if not isinstance(data, Mapping):
        raise SignupError("Sign-up body must be an object.")
    email = data.get("email")
    if email is None or email == "":
        raise SignupError("email is required.")
    return Signup(
        email=normalize_email(email),
        name=_optional_text(data.get("name"), "name"),
        organization=_optional_text(data.get("organization"), "organization"),
        intended_use=_optional_text(data.get("intended_use"), "intended_use"),
    )


@dataclass(frozen=True)
class Signup:
    """What a sign-up is allowed to record."""

    email: str
    name: str | None
    organization: str | None
    intended_use: str | None


@dataclass
class ApiKeyRecord:
    """One stored key. ``digest`` is the hash, never the secret."""

    digest: str
    email: str
    name: str | None
    organization: str | None
    intended_use: str | None
    created_at: str
    revoked: bool
    signup_net: str

    @property
    def key_id(self) -> str:
        return key_id_for(self.digest)


@dataclass(frozen=True)
class KeyAuth:
    """What a presented credential resolved to.

    ``presented`` is true only for ``Authorization: Bearer umbra_...``.
    Any other ``Authorization`` value is ``anonymous``. ``status`` is
    ``anonymous``, ``ok``, ``invalid``, ``revoked``, or ``unavailable``.
    ``key_id`` is the
    log prefix when the token could be hashed. ``rate_identity`` is set
    only for a valid key.
    """

    presented: bool
    status: str
    key_id: str | None
    rate_identity: str | None
    record: ApiKeyRecord | None


def _split_bearer(value: str) -> tuple[bool, str]:
    """True when ``value`` is a Bearer credential, plus the token (may be empty)."""
    if len(value) < 6 or value[:6].lower() != "bearer":
        return False, ""
    if len(value) == 6:
        return True, ""
    if value[6] not in " \t":
        return False, ""
    return True, value[6:].strip()


def read_presented_token(headers: Mapping[str, Any]) -> tuple[str, str | None]:
    """``(absent|invalid|token, token)``.

    Only ``Authorization: Bearer umbra_...`` is a key. A missing header,
    a non-Bearer scheme, and a Bearer token that does not start with
    ``umbra_`` are absent, and the request stays on the anonymous bucket.
    ``invalid`` is an ``umbra_`` token that is empty of a usable value or
    too long to be a key this server issued.
    """
    raw = headers.get("authorization")
    if not isinstance(raw, str):
        return "absent", None
    bearer_present, token = _split_bearer(raw)
    if not bearer_present or not token.startswith(_KEY_PREFIX):
        return "absent", None
    if len(token) > _TOKEN_MAX or any(ch.isspace() for ch in token):
        return "invalid", None
    return "token", token


def unauthorized_body(status: str) -> dict[str, str]:
    """JSON body for a 401. ``status`` is ``invalid`` or ``revoked``."""
    if status == "revoked":
        message = "API key has been revoked."
    else:
        message = "API key is invalid."
    return {"error": "Unauthorized", "message": message}


def issued_document(secret: str, record: ApiKeyRecord) -> dict[str, str]:
    """The create response. ``secret`` is the only place the key appears."""
    return {
        "key": secret,
        "email": record.email,
        "created_at": record.created_at,
        "message": ISSUED_MESSAGE,
    }


def _record_from_row(row: sqlite3.Row) -> ApiKeyRecord:
    return ApiKeyRecord(
        digest=row["digest"],
        email=row["email"],
        name=row["name"],
        organization=row["organization"],
        intended_use=row["intended_use"],
        created_at=row["created_at"],
        revoked=bool(row["revoked"]),
        signup_net=row["signup_net"],
    )


class ApiKeyStore:
    """Keys in a SQLite file. Every read and revoke hits that file.

    There is no in-memory copy that a later write could flush over a
    revoke another process has committed. Create inserts one row.
    Revoke updates that row's flag. Authenticate selects it.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.path = Path(path)
        self._clock = clock or time.time
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute(_SCHEMA)
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=_DB_TIMEOUT_S, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def authenticate(self, headers: Mapping[str, Any]) -> KeyAuth:
        """Resolve ``Authorization: Bearer umbra_...``. Does not write."""
        kind, token = read_presented_token(headers)
        if kind == "absent":
            return KeyAuth(False, "anonymous", None, None, None)
        if kind != "token" or token is None:
            return KeyAuth(True, "invalid", None, None, None)
        digest = digest_key(token)
        key_id = key_id_for(digest)
        try:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM keys WHERE digest = ?", (digest,)).fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            return KeyAuth(True, "unavailable", key_id, None, None)
        if row is None:
            return KeyAuth(True, "invalid", key_id, None, None)
        record = _record_from_row(row)
        if record.revoked:
            return KeyAuth(True, "revoked", record.key_id, None, record)
        hexpart = digest.split(":", 1)[1]
        return KeyAuth(True, "ok", record.key_id, f"key:{hexpart}", record)

    def create(self, signup: Signup, *, signup_net: str) -> tuple[str, ApiKeyRecord]:
        """Mint a key, store only its hash, and return the secret once.

        ``signup_net`` is the caller address. It is stored as an IPv4
        address or an IPv6 ``/64``. The insert and the active-key counts
        share one write transaction. A cap or a disk error returns no secret.
        """
        net = network_key(signup_net)
        try:
            email = normalize_email(signup.email)
        except SignupError as exc:
            raise UmbraError(str(exc)) from exc
        secret = mint_secret()
        digest = digest_key(secret)
        created = _stamp(self._clock())
        conn = self._connect()
        try:
            try:
                conn.execute("BEGIN IMMEDIATE")
                email_n = conn.execute(
                    "SELECT COUNT(*) FROM keys WHERE email = ? AND revoked = 0",
                    (email,),
                ).fetchone()[0]
                if email_n >= ACTIVE_KEYS_PER_EMAIL:
                    conn.execute("ROLLBACK")
                    raise KeyCapError(
                        f"This email already has {ACTIVE_KEYS_PER_EMAIL} active API keys."
                    )
                net_n = conn.execute(
                    "SELECT COUNT(*) FROM keys WHERE signup_net = ? AND revoked = 0",
                    (net,),
                ).fetchone()[0]
                if net_n >= ACTIVE_KEYS_PER_NET:
                    conn.execute("ROLLBACK")
                    raise KeyCapError(
                        f"This network already has {ACTIVE_KEYS_PER_NET} active API keys."
                    )
                conn.execute(
                    "INSERT INTO keys (digest, email, name, organization, intended_use, "
                    "created_at, revoked, signup_net) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                    (
                        digest,
                        email,
                        signup.name,
                        signup.organization,
                        signup.intended_use,
                        created,
                        net,
                    ),
                )
                conn.execute("COMMIT")
            except KeyCapError:
                raise
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise UmbraError("API keys could not be saved.") from exc
        finally:
            conn.close()
        record = ApiKeyRecord(
            digest=digest,
            email=email,
            name=signup.name,
            organization=signup.organization,
            intended_use=signup.intended_use,
            created_at=created,
            revoked=False,
            signup_net=net,
        )
        logger.info(json.dumps({"msg": "api_key_created", "key_id": record.key_id}))
        return secret, record

    def list_public(self) -> list[dict[str, Any]]:
        """Operator rows, oldest first.

        ``key_id`` is included. The hash and the network are not.
        """
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT digest, email, created_at, revoked, name, organization, intended_use "
                "FROM keys ORDER BY created_at, email, digest"
            ).fetchall()
        finally:
            conn.close()
        return [
            {
                "email": row["email"],
                "key_id": key_id_for(row["digest"]),
                "created_at": row["created_at"],
                "revoked": bool(row["revoked"]),
                "name": row["name"],
                "organization": row["organization"],
                "intended_use": row["intended_use"],
            }
            for row in rows
        ]

    def revoke(
        self,
        email: str | None = None,
        *,
        created_at: str | None = None,
        key_id: str | None = None,
    ) -> list[ApiKeyRecord]:
        """Revoke one active key by email, or by ``key_id``.

        The row is read and updated in the database. Several active keys
        for an email and no ``created_at`` raises
        :class:`~umbra_py.exceptions.UmbraError` and changes nothing. Two
        keys that share a ``created_at`` still match, and that raises too:
        pass ``key_id`` (the 12 hex digits from :meth:`list_public`) to
        revoke one of them. An unknown ``key_id`` raises and changes nothing.
        The message names the email, the id, or the created date, not the hash.
        """
        normalized: str | None = None
        if email is not None:
            try:
                normalized = normalize_email(email)
            except SignupError as exc:
                raise UmbraError(str(exc)) from exc
        prefix = _normalize_key_id(key_id) if key_id is not None else None
        if prefix is None and normalized is None:
            raise UmbraError("Pass an email or a key id.")
        conn = self._connect()
        try:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if prefix is not None:
                    clauses = ["revoked = 0", "digest LIKE ?"]
                    params: list[Any] = [f"sha256:{prefix}%"]
                    if normalized is not None:
                        clauses.append("email = ?")
                        params.append(normalized)
                    if created_at is not None:
                        clauses.append("created_at = ?")
                        params.append(created_at)
                    found = conn.execute(
                        "SELECT * FROM keys WHERE "
                        + " AND ".join(clauses)
                        + " ORDER BY created_at, email",
                        params,
                    ).fetchall()
                else:
                    assert normalized is not None
                    found = conn.execute(
                        "SELECT * FROM keys WHERE email = ? AND revoked = 0 ORDER BY created_at",
                        (normalized,),
                    ).fetchall()
                    if created_at is not None:
                        found = [row for row in found if row["created_at"] == created_at]
                if not found:
                    conn.execute("ROLLBACK")
                    if prefix is not None:
                        who = f" for {normalized}" if normalized is not None else ""
                        when = f" created {created_at}" if created_at is not None else ""
                        raise UmbraError(f"No active key with id {prefix}{who}{when}.")
                    raise UmbraError(f"No active key for {normalized}.")
                if len(found) > 1:
                    conn.execute("ROLLBACK")
                    if prefix is not None:
                        raise UmbraError(f"More than one active key matches id {prefix}.")
                    assert normalized is not None
                    ids = ", ".join(key_id_for(row["digest"]) for row in found)
                    dates = [row["created_at"] for row in found]
                    if created_at is None and len(set(dates)) == len(dates):
                        raise UmbraError(
                            f"More than one active key for {normalized}.",
                            hint="Pass --created with one of: " + ", ".join(dates),
                        )
                    message = (
                        f"More than one active key for {normalized}."
                        if created_at is None
                        else f"More than one active key for {normalized} matches {created_at}."
                    )
                    raise UmbraError(message, hint=f"Pass --key-id with one of: {ids}")
                target = found[0]["digest"]
                updated = conn.execute(
                    "UPDATE keys SET revoked = 1 WHERE digest = ? AND revoked = 0",
                    (target,),
                ).rowcount
                if updated != 1:
                    conn.execute("ROLLBACK")
                    if prefix is not None:
                        raise UmbraError(f"No active key with id {prefix}.")
                    raise UmbraError(f"No active key for {normalized}.")
                conn.execute("COMMIT")
            except UmbraError:
                raise
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise UmbraError("API keys could not be saved.") from exc
        finally:
            conn.close()
        record = _record_from_row(found[0])
        record.revoked = True
        logger.info(json.dumps({"msg": "api_key_revoked", "key_id": record.key_id}))
        return [record]
