"""Optional API keys on ``umbra serve --public``.

Anonymous traffic keeps the per-IP bucket. A valid ``umbra_`` key gets a
higher burst and a higher sustained rate, at the same in-flight cap.
These tests never call the live host.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import sys

import pytest
from click.testing import CliRunner

from umbra_py import serve
from umbra_py.api_keys import (
    ApiKeyStore,
    KeyCapError,
    Signup,
    SignupError,
    digest_key,
    key_id_for,
    keys_path_for,
    network_key,
    signup_from_mapping,
)
from umbra_py.cli import cli
from umbra_py.cli._root import main
from umbra_py.exceptions import UmbraError

from .test_public_limits import _client, _index, pytestmark_public_app, pytestmark_serve

REPO = __import__("pathlib").Path(__file__).resolve().parents[1]


def _fast_search(monkeypatch) -> None:
    monkeypatch.setattr(serve, "run_search", lambda source, **kwargs: ([], False))


def _rows(path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT COUNT(*) FROM keys").fetchone()[0]
    finally:
        conn.close()


def test_signup_rejects_a_bad_email_and_bounds_fields(tmp_path):
    with pytest.raises(SignupError):
        signup_from_mapping({"email": "not-an-email"})
    with pytest.raises(SignupError):
        signup_from_mapping({"name": "Ada"})
    with pytest.raises(SignupError):
        signup_from_mapping({"email": "ada@example.com", "name": "a" * 201})
    with pytest.raises(SignupError):
        signup_from_mapping({"email": "ada@example.com", "organization": "lab\nname"})
    with pytest.raises(SignupError):
        signup_from_mapping({"email": "ada@example.com", "intended_use": "bad\x00use"})
    signup = signup_from_mapping(
        {
            "email": " Ada@Example.com ",
            "name": "Ada",
            "organization": "Example Lab",
            "intended_use": "short bursts",
            "client_ip": "203.0.113.9",
        }
    )
    assert signup.email == "ada@example.com"
    assert not hasattr(signup, "client_ip")
    path = tmp_path / "api-keys.db"
    store = ApiKeyStore(path, clock=lambda: 1_700_000_000.0)
    secret, record = store.create(signup, signup_net="203.0.113.9")
    raw = path.read_bytes()
    assert secret.encode() not in raw
    assert record.digest.startswith("sha256:")
    assert record.signup_net == "203.0.113.9"
    listed = store.list_public()
    assert "digest" not in listed[0]
    assert "signup_net" not in listed[0]
    assert "sha256" not in json.dumps(listed)


def test_network_key_collapses_ipv6_to_a_slash_64():
    left = network_key("2001:db8:1:2::1")
    right = network_key("2001:db8:1:2::abcd")
    assert left == right == "2001:db8:1:2::/64"
    assert network_key("2001:db8:9:9::1") != left
    assert network_key("203.0.113.9") == "203.0.113.9"
    assert network_key("203.0.113.10") != "203.0.113.9"
    assert network_key("::ffff:203.0.113.9") == "203.0.113.9"
    assert network_key("2001:db8:1:2::/64") == "2001:db8:1:2::/64"
    assert network_key("testclient") == "testclient"
    assert network_key("") == "unknown"


def test_a_revoke_in_another_process_survives_the_next_write(tmp_path):
    """The running server reads the row. Its next insert cannot clear a revoke."""
    path = tmp_path / "api-keys.db"
    running = ApiKeyStore(path, clock=lambda: 1_700_000_000.0)
    other = ApiKeyStore(path, clock=lambda: 1_700_000_100.0)
    secret, record = running.create(
        Signup("ada@example.com", None, None, None), signup_net="203.0.113.1"
    )
    headers = {"authorization": f"Bearer {secret}"}
    assert running.authenticate(headers).status == "ok"
    other.revoke("ada@example.com")
    assert running.authenticate(headers).status == "revoked"
    running.create(Signup("bea@example.com", None, None, None), signup_net="203.0.113.2")
    assert running.authenticate(headers).status == "revoked"
    assert record.digest not in secret
    raw = path.read_bytes()
    assert secret.encode() not in raw


def test_one_network_cannot_fill_the_store(tmp_path):
    """25 active keys per network, 3 per email. Revoked rows do not count."""
    path = tmp_path / "api-keys.db"
    store = ApiKeyStore(path, clock=lambda: 1_700_000_000.0)
    conn = sqlite3.connect(path)
    try:
        for i in range(200):
            conn.execute(
                "INSERT INTO keys (digest, email, name, organization, intended_use, "
                "created_at, revoked, signup_net) VALUES (?, ?, NULL, NULL, NULL, ?, 1, ?)",
                (f"sha256:{i:064x}", f"old{i}@example.com", "2020-01-01T00:00:00Z", "198.51.100.1"),
            )
        conn.commit()
    finally:
        conn.close()
    for i in range(25):
        store.create(Signup(f"ada{i}@example.com", None, None, None), signup_net="203.0.113.9")
    with pytest.raises(KeyCapError, match="network"):
        store.create(Signup("ada25@example.com", None, None, None), signup_net="203.0.113.9")
    store.create(Signup("bea@example.com", None, None, None), signup_net="203.0.113.10")
    for i in range(3):
        store.create(Signup("ada@example.com", None, None, None), signup_net=f"198.51.100.{i}")
    with pytest.raises(KeyCapError, match="email"):
        store.create(Signup("Ada@Example.com", None, None, None), signup_net="198.51.100.9")
    assert _rows(path) == 229


def test_revoke_is_ambiguous_until_created_is_given(tmp_path):
    moments = [1_700_000_000.0, 1_700_086_400.0]

    def clock() -> float:
        return moments.pop(0)

    path = tmp_path / "api-keys.db"
    store = ApiKeyStore(path, clock=clock)
    signup = Signup("ada@example.com", None, None, None)
    _first, earlier = store.create(signup, signup_net="203.0.113.1")
    _second, later = store.create(signup, signup_net="203.0.113.2")
    with pytest.raises(UmbraError) as excinfo:
        store.revoke("Ada@Example.com")
    assert earlier.created_at in (excinfo.value.hint or "")
    assert later.created_at in (excinfo.value.hint or "")
    assert "sha256" not in str(excinfo.value)
    assert store.authenticate({"authorization": "Bearer umbra_nope"}).status == "invalid"
    assert store.authenticate({"authorization": "Bearer nope"}).status == "anonymous"
    revoked = store.revoke("ada@example.com", created_at=earlier.created_at)
    assert revoked[0].revoked is True
    still = [row for row in store.list_public() if not row["revoked"]]
    assert len(still) == 1
    assert still[0]["created_at"] == later.created_at


def test_keyed_in_flight_cap_matches_anonymous():
    gate = serve.ClientInFlight(serve.PUBLIC_CLIENT_CONCURRENCY)
    assert gate.limit == 8
    assert not hasattr(gate, "key_limit")
    assert gate.acquire("ip:203.0.113.9") is True
    assert gate.acquire("key:abc") is True


def test_key_bucket_allows_a_burst_of_64_then_refuses():
    """Frozen clock: 64 tokens, then a 429's worth of wait. No refill mid-burst."""
    limiter = serve.RateLimiter(600, burst=64, time_fn=lambda: 0.0)
    for _ in range(64):
        allowed, _remaining, retry_after = limiter.hit("key:abc")
        assert allowed
        assert retry_after == 0
    allowed, _remaining, retry_after = limiter.hit("key:abc")
    assert allowed is False
    assert retry_after >= 1
    message = limiter.rejection(retry_after, scope="key")["message"]
    assert "600" in message
    assert "burst 64" in message
    assert "per key" in message


@pytestmark_public_app
def test_signup_validates_email_stores_a_hash_and_is_rate_limited(tmp_path, monkeypatch, caplog):
    _fast_search(monkeypatch)
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, cache_dir=tmp_path / "art")
    headers = {"x-real-ip": "203.0.113.40"}
    caplog.set_level(logging.INFO, logger="umbra_py.api_keys")
    with _client(app) as client:
        explained = client.get("/keys", headers=headers)
        assert explained.status_code == 200
        assert "POST" in explained.text
        assert "umbra keys request --email" in explained.text
        assert explained.headers["content-type"].startswith("text/plain")
        bad = client.post("/keys", json={"email": "not-an-email"}, headers=headers)
        assert bad.status_code == 400
        assert _rows(keys_path_for(index)) == 0
        form = client.post("/keys", data={"email": "ada@example.com"}, headers=headers)
        assert form.status_code == 415
        huge = b'{"email":"ada@example.com","name":"' + (b"a" * 9000) + b'"}'
        oversized = client.post(
            "/keys",
            content=huge,
            headers={**headers, "content-type": "application/json"},
        )
        assert oversized.status_code == 413
        long_name = client.post(
            "/keys",
            json={"email": "ada@example.com", "name": "a" * 201},
            headers=headers,
        )
        assert long_name.status_code == 400
        created = []
        for i in range(3):
            resp = client.post(
                "/keys",
                json={"email": f"ada{i}@example.com", "name": "Ada", "client_ip": "203.0.113.40"},
                headers=headers,
            )
            assert resp.status_code == 201, resp.text
            assert resp.headers["cache-control"] == "no-store"
            created.append(resp.json()["key"])
        blocked = client.post("/keys", json={"email": "ada3@example.com"}, headers=headers)
        assert blocked.status_code == 429
        assert blocked.headers["retry-after"]
        assert "Sign-up" in blocked.json()["message"]
        assert "per network" in blocked.json()["message"]
        assert "POST /keys" not in blocked.json()["hint"]
        assert blocked.headers["x-ratelimit-limit"] == "5"
    raw = keys_path_for(index).read_bytes()
    for secret in created:
        assert secret.encode() not in raw
    assert b"client_ip" not in raw
    logged = " ".join(rec.message for rec in caplog.records if rec.name == "umbra_py.api_keys")
    assert "api_key_created" in logged
    for secret in created:
        assert secret not in logged
    assert "ada0@example.com" not in logged
    conn = sqlite3.connect(keys_path_for(index))
    try:
        digests = [row[0] for row in conn.execute("SELECT digest FROM keys")]
    finally:
        conn.close()
    assert len(digests) == 3
    assert all(item.startswith("sha256:") for item in digests)


@pytestmark_public_app
def test_caps_are_409_and_a_slash_64_shares_the_signup_limit(tmp_path):
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    store = app.state.api_keys
    for i in range(25):
        store.create(Signup(f"seed{i}@example.com", None, None, None), signup_net="203.0.113.50")
    with _client(app) as client:
        capped = client.post(
            "/keys",
            json={"email": "new@example.com"},
            headers={"x-real-ip": "203.0.113.50"},
        )
        assert capped.status_code == 409
        assert capped.json()["error"] == "Conflict"
        assert "network" in capped.json()["message"]
        other = client.post(
            "/keys",
            json={"email": "other@example.com"},
            headers={"x-real-ip": "203.0.113.51"},
        )
        assert other.status_code == 201
        for i, host in enumerate(("2001:db8:1:2::1", "2001:db8:1:2::abcd", "2001:db8:1:2::9")):
            resp = client.post(
                "/keys",
                json={"email": f"v6{i}@example.com"},
                headers={"x-real-ip": host},
            )
            assert resp.status_code == 201, resp.text
        fourth = client.post(
            "/keys",
            json={"email": "v6-4@example.com"},
            headers={"x-real-ip": "2001:db8:1:2::ffff"},
        )
        assert fourth.status_code == 429
        fresh = client.post(
            "/keys",
            json={"email": "v6-other@example.com"},
            headers={"x-real-ip": "2001:db8:9:9::1"},
        )
        assert fresh.status_code == 201


@pytestmark_public_app
def test_invalid_and_revoked_keys_are_401_and_other_auth_is_anonymous(tmp_path, monkeypatch):
    _fast_search(monkeypatch)
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, cache_dir=tmp_path / "art")
    with _client(app) as client:
        issued = client.post(
            "/keys",
            json={"email": "ada@example.com"},
            headers={"x-real-ip": "198.51.100.21"},
        )
        secret = issued.json()["key"]
        missing = client.get(
            "/search?limit=1",
            headers={"authorization": "Bearer umbra_not-a-real-key"},
        )
        assert missing.status_code == 401
        assert missing.json()["message"] == "API key is invalid."
        assert missing.headers["www-authenticate"].startswith("Bearer")
        assert missing.headers["access-control-allow-origin"] == "*"
        by_header = client.get("/search?limit=1", headers={"x-api-key": secret})
        assert by_header.status_code == 200
        assert by_header.headers["x-ratelimit-limit"] == "120"
        unrelated = client.get(
            "/search?limit=1",
            headers={"authorization": "Bearer not-ours", "x-real-ip": "203.0.113.70"},
        )
        assert unrelated.status_code == 200
        assert unrelated.headers["x-ratelimit-limit"] == "120"
        app.state.api_keys.revoke("ada@example.com")
        revoked = client.get("/search?limit=1", headers={"authorization": f"Bearer {secret}"})
        assert revoked.status_code == 401
        assert "revoked" in revoked.json()["message"]
        assert revoked.headers["access-control-allow-origin"] == "*"


@pytestmark_public_app
def test_keyed_burst_of_23_succeeds_where_anonymous_429s(tmp_path, monkeypatch):
    """23 /search calls fit in the keyed burst. The same address is already 429."""
    _fast_search(monkeypatch)
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, cache_dir=tmp_path / "art")
    with _client(app) as client:
        issued = client.post(
            "/keys",
            json={"email": "ada@example.com"},
            headers={"x-real-ip": "198.51.100.22"},
        )
        assert issued.status_code == 201, issued.text
        secret = issued.json()["key"]
        anon = {"x-real-ip": "203.0.113.9"}
        for _ in range(16):
            assert client.get("/search?limit=1", headers=anon).status_code == 200
        blocked = client.get("/search?limit=1", headers=anon)
        assert blocked.status_code == 429
        assert blocked.headers["retry-after"]
        assert blocked.headers["access-control-allow-origin"] == "*"
        assert "per IP" in blocked.json()["message"]
        assert "POST /keys" in blocked.json()["hint"]
        assert "curl" in blocked.json()["hint"]
        keyed = {"authorization": f"Bearer {secret}", "x-real-ip": "203.0.113.9"}
        for n in range(23):
            resp = client.get("/search?limit=1", headers=keyed)
            assert resp.status_code == 200, (n, resp.status_code, resp.text)
            assert resp.headers["x-ratelimit-limit"] == "600"


@pytestmark_public_app
def test_keyed_sustained_abuse_is_429_with_retry_after(tmp_path, monkeypatch):
    """A key still has a ceiling. Past it, the 429 names the key and Retry-After."""
    _fast_search(monkeypatch)
    monkeypatch.setattr(serve, "API_KEY_RATE_LIMIT", 4)
    monkeypatch.setattr(serve, "API_KEY_BURST", 4)
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, cache_dir=tmp_path / "art")
    with _client(app) as client:
        issued = client.post(
            "/keys",
            json={"email": "ada@example.com"},
            headers={"x-real-ip": "198.51.100.26"},
        )
        secret = issued.json()["key"]
        headers = {"authorization": f"Bearer {secret}", "x-real-ip": "203.0.113.11"}
        for _ in range(4):
            assert client.get("/search?limit=1", headers=headers).status_code == 200
        over = client.get("/search?limit=1", headers=headers)
        assert over.status_code == 429
        assert int(over.headers["retry-after"]) >= 1
        assert "per key" in over.json()["message"]
        assert "POST /keys" not in over.json()["hint"]


@pytestmark_public_app
def test_keys_persist_across_an_app_restart(tmp_path, monkeypatch):
    _fast_search(monkeypatch)
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, rate_limit=0, cache_dir=tmp_path / "a")
    with _client(app) as client:
        issued = client.post(
            "/keys",
            json={"email": "ada@example.com"},
            headers={"x-real-ip": "198.51.100.23"},
        )
        secret = issued.json()["key"]
    restarted = serve.build_app(index, public=True, rate_limit=0, cache_dir=tmp_path / "b")
    with _client(restarted) as client:
        ok = client.get("/search?limit=1", headers={"authorization": f"Bearer {secret}"})
        assert ok.status_code == 200
        conn = sqlite3.connect(keys_path_for(index))
        try:
            saved = conn.execute("SELECT digest, email FROM keys").fetchone()
        finally:
            conn.close()
        assert saved[0] == digest_key(secret)
        assert secret not in saved[0]
        restarted.state.api_keys.revoke("ada@example.com")
        denied = client.get("/search?limit=1", headers={"authorization": f"Bearer {secret}"})
        assert denied.status_code == 401
        assert "revoked" in denied.json()["message"]


@pytestmark_public_app
def test_stats_hides_emails_and_still_skips_smoke(tmp_path, monkeypatch):
    _fast_search(monkeypatch)
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    with _client(app) as client:
        issued = client.post(
            "/keys",
            json={"email": "ada@example.com"},
            headers={"x-real-ip": "198.51.100.24"},
        )
        secret = issued.json()["key"]
        smoke = client.get(
            "/search?limit=1",
            headers={"x-umbra-smoke": "1", "authorization": f"Bearer {secret}"},
        )
        assert smoke.status_code == 200
        real = client.get("/search?limit=1", headers={"x-real-ip": "203.0.113.80"})
        assert real.status_code == 200
        stats = client.get("/stats")
        assert stats.status_code == 200
        body = stats.text
        assert "ada@example.com" not in body
        assert secret not in body
        assert stats.json()["searches_served"] == 1


@pytestmark_public_app
def test_keyed_search_log_keeps_the_address_and_omits_the_secret(tmp_path, monkeypatch, caplog):
    _fast_search(monkeypatch)
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    caplog.set_level(logging.INFO, logger="umbra_py.mcp.requests")
    with _client(app) as client:
        issued = client.post(
            "/keys",
            json={"email": "ada@example.com"},
            headers={"x-real-ip": "198.51.100.25"},
        )
        secret = issued.json()["key"]
        resp = client.get(
            "/search?limit=1",
            headers={"authorization": f"Bearer {secret}", "x-real-ip": "203.0.113.81"},
        )
        assert resp.status_code == 200
    lines = [
        json.loads(rec.message)
        for rec in caplog.records
        if rec.name == "umbra_py.mcp.requests" and rec.message.startswith("{")
    ]
    search_lines = [line for line in lines if line.get("msg") == "stac_search"]
    assert search_lines
    line = search_lines[-1]
    assert line["client_ip"] == "203.0.113.81"
    assert line["key_id"] == key_id_for(digest_key(secret))
    http_lines = [
        item
        for item in lines
        if item.get("msg") == "http_request" and item.get("path") == "/search"
    ]
    assert http_lines[-1]["key_id"] == line["key_id"]
    assert http_lines[-1]["status"] == 200
    rendered = json.dumps(lines)
    assert secret not in rendered
    assert "ada@example.com" not in rendered


def _json_logs(caplog) -> list[dict]:
    return [
        json.loads(rec.message)
        for rec in caplog.records
        if rec.name == "umbra_py.mcp.requests" and rec.message.startswith("{")
    ]


@pytestmark_public_app
def test_request_log_names_a_valid_key_on_every_route(tmp_path, monkeypatch, caplog):
    """A valid key is on the access line for every route. A 401 names nothing.

    Anonymous lines omit ``key_id``. Unknown, revoked, and malformed keys
    are HTTP 401 and omit it too. The token, the email, and the rest of
    the hash stay out of the log.
    """
    from umbra_py import mcp_server as ms

    def fake_search(
        bbox: list[float] | None = None,
        intersects: dict | None = None,
        place: str | None = None,
        area: str | None = None,
        fuzzy: bool = False,
        semantic: bool = False,
        min_score: float = 0.0,
        start: str | None = None,
        end: str | None = None,
        products: list[str] | None = None,
        polarizations: list[str] | None = None,
        min_incidence: float | None = None,
        max_incidence: float | None = None,
        max_resolution: float | None = None,
        canonical: bool | None = None,
        limit: int = 20,
        max_per_task: int | None = None,
        local: bool | None = None,
    ) -> dict:
        return {"count": 0, "items": []}

    fake_search.__name__ = "search_catalog"
    monkeypatch.setattr(ms, "search_catalog", fake_search)
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    email = "log-check@example.com"
    other_email = "second-log@example.com"
    revoked_email = "revoked-log@example.com"
    unknown = "umbra_unknown-token-should-not-be-logged"
    malformed = "umbra_" + ("z" * 200)
    spaced = "umbra_bad token"
    with _client(app) as client:
        issued = client.post(
            "/keys",
            json={"email": email},
            headers={"x-real-ip": "198.51.100.30"},
        )
        assert issued.status_code == 201, issued.text
        secret = issued.json()["key"]
        key_id = key_id_for(digest_key(secret))
        store = ApiKeyStore(keys_path_for(index))
        revoked_secret, revoked = store.create(
            Signup(revoked_email, None, None, None), signup_net="203.0.113.70"
        )
        store.revoke(key_id=revoked.key_id)
        caplog.set_level(logging.INFO)
        caplog.clear()
        auth = {"authorization": f"Bearer {secret}", "x-real-ip": "203.0.113.81"}
        routes = [
            ("GET", "/search?limit=1&note=DoNotLogThisNote"),
            ("GET", "/collections"),
            ("GET", "/collections/umbra-open-data/items?limit=1"),
            ("GET", "/collections/umbra-open-data/items/item-0"),
            ("GET", "/artifacts/thumbnail/item-0.png"),
            ("GET", "/stats"),
        ]
        seen_status: dict[str, int] = {}
        for method, url in routes:
            resp = client.request(method, url, headers=auth)
            seen_status[url.split("?", 1)[0]] = resp.status_code
            assert resp.status_code != 401, url
        created = client.post("/keys", json={"email": other_email}, headers=auth)
        assert created.status_code == 201, created.text
        second_secret = created.json()["key"]
        anon = client.get("/search?limit=1", headers={"x-real-ip": "203.0.113.82"})
        assert anon.status_code == 200
        denied_unknown = client.get(
            "/search?limit=1",
            headers={"authorization": f"Bearer {unknown}", "x-real-ip": "203.0.113.83"},
        )
        denied_revoked = client.get(
            "/collections",
            headers={
                "authorization": f"Bearer {revoked_secret}",
                "x-real-ip": "203.0.113.84",
            },
        )
        denied_long = client.get(
            "/artifacts/thumbnail/item-0.png",
            headers={"authorization": f"Bearer {malformed}", "x-real-ip": "203.0.113.85"},
        )
        denied_space = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={
                "authorization": f"Bearer {spaced}",
                "accept": "application/json, text/event-stream",
                "x-real-ip": "203.0.113.86",
            },
        )
        mcp = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "search_catalog", "arguments": {"limit": 1}},
            },
            headers={
                **auth,
                "accept": "application/json, text/event-stream",
                "content-type": "application/json",
            },
        )
        denied_mcp = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers={
                "authorization": f"Bearer {unknown}",
                "accept": "application/json, text/event-stream",
                "content-type": "application/json",
                "x-real-ip": "203.0.113.87",
            },
        )
    assert seen_status["/search"] == 200
    assert seen_status["/collections"] == 200
    assert seen_status["/collections/umbra-open-data/items"] == 200
    assert seen_status["/collections/umbra-open-data/items/item-0"] == 200
    assert seen_status["/stats"] == 200
    assert denied_unknown.status_code == 401
    assert denied_revoked.status_code == 401
    assert denied_long.status_code == 401
    assert denied_space.status_code == 401
    assert mcp.status_code == 200
    assert denied_mcp.status_code == 401

    lines = _json_logs(caplog)
    http = [line for line in lines if line.get("msg") == "http_request"]
    by_path: dict[str, list[dict]] = {}
    for line in http:
        by_path.setdefault(line["path"], []).append(line)

    keyed_paths = [
        "/search",
        "/collections",
        "/collections/umbra-open-data/items",
        "/collections/umbra-open-data/items/item-0",
        "/artifacts/thumbnail/item-0.png",
        "/stats",
        "/keys",
        "/mcp",
    ]
    for path in keyed_paths:
        keyed = [line for line in by_path[path] if line.get("key_id") == key_id]
        assert keyed, path
        assert all("note" not in json.dumps(line) for line in keyed)
    anon_search = [line for line in by_path["/search"] if line.get("client_ip") == "203.0.113.82"]
    assert len(anon_search) == 1
    assert "key_id" not in anon_search[0]
    assert anon_search[0]["status"] == 200

    rejected = [line for line in http if line.get("status") == 401]
    assert rejected
    assert all("key_id" not in line for line in rejected)
    assert any(line["path"] == "/mcp" for line in rejected)

    search_ok = [
        line
        for line in lines
        if line.get("msg") == "stac_search" and line.get("status") == 200 and line.get("key_id")
    ]
    assert search_ok[-1]["key_id"] == key_id
    search_denied = [
        line for line in lines if line.get("msg") == "stac_search" and line.get("status") == 401
    ]
    assert search_denied
    assert all("key_id" not in line for line in search_denied)

    mcp_requests = [line for line in lines if line.get("msg") == "mcp_request"]
    assert mcp_requests
    assert all(line.get("key_id") == key_id for line in mcp_requests)
    tools = [line for line in lines if line.get("msg") == "mcp_tool"]
    assert tools
    assert tools[0]["key_id"] == key_id
    assert tools[0]["tool"] == "search_catalog"

    ours = "\n".join(rec.getMessage() for rec in caplog.records if rec.name.startswith("umbra_py."))
    everything = "\n".join(rec.getMessage() for rec in caplog.records)
    for hidden in (
        secret,
        second_secret,
        revoked_secret,
        unknown,
        malformed,
        spaced,
        email,
        other_email,
        revoked_email,
        digest_key(secret),
        digest_key(unknown),
        digest_key(revoked_secret),
        revoked.key_id,
        key_id_for(digest_key(unknown)),
    ):
        assert hidden not in everything
    assert "DoNotLogThisNote" not in ours


@pytestmark_public_app
def test_mcp_post_with_a_bad_umbra_key_is_401(tmp_path):
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    with _client(app) as client:
        denied = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={"authorization": "Bearer umbra_nope"},
        )
        assert denied.status_code == 401
        other = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={"authorization": "Bearer not-an-umbra-key"},
        )
        assert other.status_code != 401
        spec = client.get("/openapi.json").json()
        assert "/keys" in spec["paths"]
        assert "get" in spec["paths"]["/keys"]
        get_content = spec["paths"]["/keys"]["get"]["responses"]["200"]["content"]
        assert "text/plain" in get_content
        assert "application/json" not in get_content
        assert get_content["text/plain"]["schema"] == {"type": "string"}
        post = spec["paths"]["/keys"]["post"]
        ref = post["responses"]["201"]["content"]["application/json"]
        assert ref["schema"] == {"$ref": "#/components/schemas/ApiKeyIssued"}
        assert "ApiKeyIssued" in spec["components"]["schemas"]
        assert "application/json" in post["description"]


@pytestmark_serve
def test_local_serve_has_no_key_route(tmp_path):
    index = _index(tmp_path)
    app = serve.build_app(index, cache_dir=tmp_path / "art")
    with _client(app) as client:
        assert client.get("/keys").status_code == 404
        spec = client.get("/openapi.json").json()
        assert "/keys" not in spec["paths"]
        assert "ApiKeyIssued" not in spec["components"]["schemas"]


def test_keys_cli_lists_email_and_revokes(tmp_path, monkeypatch, capsys):
    index = _index(tmp_path)
    moments = [1_700_000_000.0, 1_700_086_400.0]

    def clock() -> float:
        return moments.pop(0) if moments else 1_700_086_400.0

    store = ApiKeyStore(keys_path_for(index), clock=clock)
    signup = Signup("ada@example.com", "Ada", None, None)
    secret, earlier = store.create(signup, signup_net="203.0.113.1")
    _other, later = store.create(signup, signup_net="203.0.113.2")
    runner = CliRunner()
    listed = runner.invoke(cli, ["keys", "export", "--format", "json", "--db", str(index)])
    assert listed.exit_code == 0, listed.output
    assert "ada@example.com" in listed.output
    assert earlier.created_at in listed.output
    assert "active" in listed.output
    assert secret not in listed.output
    assert "sha256" not in listed.output
    help_revoke = runner.invoke(cli, ["keys", "revoke", "--help"])
    help_request = runner.invoke(cli, ["keys", "request", "--help"])
    assert "--db" in help_revoke.output
    assert "--created" in help_revoke.output
    assert "--key-id" in help_revoke.output
    assert "--base-url" not in help_request.output
    assert "--name" in help_request.output
    assert "--organization" in help_request.output
    assert "--intended-use" in help_request.output
    assert runner.invoke(cli, ["keys", "list", "--help"]).exit_code != 0
    ambiguous = runner.invoke(cli, ["keys", "revoke", "ada@example.com", "--db", str(index)])
    assert ambiguous.exit_code != 0
    assert "More than one active key" in ambiguous.output
    assert secret not in ambiguous.output
    monkeypatch.setattr(
        sys,
        "argv",
        ["umbra", "keys", "revoke", "ada@example.com", "--db", str(index)],
    )
    with pytest.raises(SystemExit) as excinfo:
        main()
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "Pass --created" in err
    assert earlier.created_at in err
    assert later.created_at in err
    assert secret not in err
    assert "sha256" not in err
    revoked = runner.invoke(
        cli,
        [
            "keys",
            "revoke",
            "ada@example.com",
            "--created",
            earlier.created_at,
            "--db",
            str(index),
        ],
    )
    assert revoked.exit_code == 0, revoked.output
    assert secret not in revoked.output
    assert "sha256" not in revoked.output
    again = runner.invoke(cli, ["keys", "export", "--format", "json", "--db", str(index)])
    assert "revoked" in again.output
    missing = runner.invoke(
        cli, ["keys", "export", "--format", "json", "--db", str(tmp_path / "other" / "empty.db")]
    )
    assert missing.exit_code == 0
    assert json.loads(missing.output) == []
    exported = runner.invoke(cli, ["keys", "export", "--format", "json", "--db", str(index)])
    assert exported.exit_code == 0, exported.output
    document = json.loads(exported.output)
    assert document[0]["email"] == "ada@example.com"
    assert document[0]["key_id"] == earlier.key_id
    assert document[1]["key_id"] == later.key_id
    assert len(earlier.key_id) == 12
    assert "digest" not in document[0]
    assert "signup_net" not in document[0]
    assert secret not in exported.output
    assert "sha256" not in exported.output
    csv_out = runner.invoke(cli, ["keys", "export", "--format", "csv", "--db", str(index)])
    assert csv_out.exit_code == 0
    assert csv_out.output.splitlines()[0] == (
        "email,key_id,created_at,status,name,organization,intended_use"
    )
    assert earlier.key_id in csv_out.output
    assert secret not in csv_out.output
    assert "203.0.113.1" not in csv_out.output


def test_keys_request_posts_json_and_prints_the_secret_once(monkeypatch):
    seen = {}

    class _Resp:
        status = 201

        def read(self):
            return json.dumps(
                {
                    "key": "umbra_issuedsecretvalue",
                    "email": "ada@example.com",
                    "created_at": "2026-11-25T16:43:00Z",
                    "message": "Copy this key now. It is shown only once and cannot be recovered.",
                }
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake(request, timeout=30):
        seen["url"] = request.full_url
        seen["body"] = json.loads(request.data)
        seen["type"] = request.get_header("Content-type")
        return _Resp()

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    result = CliRunner().invoke(cli, ["keys", "request", "--email", "Ada@Example.com"])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == "umbra_issuedsecretvalue"
    assert seen["url"] == "https://api.umbra-py.space/keys"
    assert seen["body"]["email"] == "Ada@Example.com"
    assert seen["type"] == "application/json"
    bad = CliRunner().invoke(cli, ["keys", "request", "--email", "not-an-email"])
    assert bad.exit_code != 0
    assert "valid address" in bad.output


def test_hosted_smoke_sends_umbra_api_key_when_it_is_clean(monkeypatch):
    from umbra_py.mcp_smoke import list_tool_names

    seen = {}

    class _Resp:
        def read(self):
            return b'{"result":{"tools":[{"name":"search_catalog"}]}}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def opener(request, timeout=0):
        seen["auth"] = request.get_header("Authorization")
        return _Resp()

    monkeypatch.setenv("UMBRA_API_KEY", "umbra_clientkey")
    assert list_tool_names(opener=opener) == ["search_catalog"]
    assert seen["auth"] == "Bearer umbra_clientkey"
    monkeypatch.setenv("UMBRA_API_KEY", "not-a-key")
    list_tool_names(opener=opener)
    assert seen["auth"] is None


@pytestmark_public_app
def test_unknown_umbra_key_401_spends_the_anonymous_bucket(tmp_path, monkeypatch):
    """A bad umbra_ key is 401 only while the per-IP bucket still has a token."""
    import asyncio

    _fast_search(monkeypatch)
    calls: list[object] = []
    real = asyncio.to_thread

    async def spy(func, /, *args, **kwargs):
        calls.append(func)
        return await real(func, *args, **kwargs)

    monkeypatch.setattr(serve.asyncio, "to_thread", spy)
    app = serve.build_app(_index(tmp_path), public=True, rate_limit=2, cache_dir=tmp_path / "art")
    headers = {"x-real-ip": "203.0.113.60", "authorization": "Bearer umbra_not-a-real-key"}
    with _client(app) as client:
        assert client.get("/search?limit=1", headers=headers).status_code == 401
        assert client.get("/search?limit=1", headers=headers).status_code == 401
        blocked = client.get("/search?limit=1", headers=headers)
        assert blocked.status_code == 429
        assert "per IP" in blocked.json()["message"]
        other = client.get(
            "/search?limit=1",
            headers={"x-real-ip": "203.0.113.61", "authorization": "Bearer umbra_also-missing"},
        )
        assert other.status_code == 401
    assert any(getattr(func, "__func__", None) is ApiKeyStore.authenticate for func in calls)


@pytestmark_public_app
def test_oversized_body_charges_the_anonymous_ip_not_the_key(tmp_path, monkeypatch):
    _fast_search(monkeypatch)
    app = serve.build_app(_index(tmp_path), public=True, rate_limit=2, cache_dir=tmp_path / "art")
    big = b'{"limit":1}' + b" " * serve.PUBLIC_MAX_BODY_BYTES
    with _client(app) as client:
        issued = client.post(
            "/keys",
            json={"email": "ada@example.com"},
            headers={"x-real-ip": "198.51.100.40"},
        )
        secret = issued.json()["key"]
        headers = {
            "content-type": "application/json",
            "authorization": f"Bearer {secret}",
            "x-real-ip": "203.0.113.77",
        }
        assert client.post("/search", content=big, headers=headers).status_code == 413
        assert client.post("/search", content=big, headers=headers).status_code == 413
        blocked = client.post("/search", content=big, headers=headers)
        assert blocked.status_code == 429
        assert "per IP" in blocked.json()["message"]
        assert "per key" not in blocked.json()["message"]
        still = client.get("/search?limit=1", headers=headers)
        assert still.status_code == 200
        assert still.headers["x-ratelimit-limit"] == "600"


def test_authenticate_reports_an_unreadable_database(tmp_path):
    path = tmp_path / "api-keys.db"
    store = ApiKeyStore(path)
    path.write_bytes(b"not a database")
    auth = store.authenticate({"authorization": "Bearer umbra_abc"})
    assert auth.status == "unavailable"
    assert store.authenticate({}).status == "anonymous"


@pytestmark_public_app
def test_unreadable_key_database_keeps_anonymous_traffic_up(tmp_path, monkeypatch):
    _fast_search(monkeypatch)
    index = _index(tmp_path)
    path = keys_path_for(index)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"this is not a database")
    app = serve.build_app(index, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    with _client(app) as client:
        assert client.get("/livez").status_code == 200
        health = client.get("/healthz")
        assert health.status_code == 200
        anon = client.get("/search?limit=1", headers={"x-real-ip": "203.0.113.90"})
        assert anon.status_code == 200
        keyed = client.get(
            "/search?limit=1",
            headers={"authorization": "Bearer umbra_nope", "x-real-ip": "203.0.113.90"},
        )
        assert keyed.status_code == 503
        assert keyed.json()["error"] == "Unavailable"
        assert keyed.headers["access-control-allow-origin"] == "*"
        signup = client.post("/keys", json={"email": "ada@example.com"})
        assert signup.status_code == 503
        assert signup.headers["access-control-allow-origin"] == "*"
        assert signup.json()["error"] == "Unavailable"


def test_revoke_created_refuses_two_keys_in_the_same_second(tmp_path):
    path = tmp_path / "api-keys.db"
    store = ApiKeyStore(path, clock=lambda: 1_700_000_000.0)
    signup = Signup("ada@example.com", None, None, None)
    _first, earlier = store.create(signup, signup_net="203.0.113.1")
    _second, later = store.create(signup, signup_net="203.0.113.2")
    assert earlier.created_at == later.created_at
    assert earlier.key_id != later.key_id
    with pytest.raises(UmbraError, match="More than one") as excinfo:
        store.revoke("ada@example.com", created_at=earlier.created_at)
    assert "--key-id" in (excinfo.value.hint or "")
    assert earlier.key_id in (excinfo.value.hint or "")
    assert later.key_id in (excinfo.value.hint or "")
    active = [row for row in store.list_public() if not row["revoked"]]
    assert len(active) == 2
    revoked = store.revoke(key_id=earlier.key_id)
    assert revoked[0].key_id == earlier.key_id
    assert revoked[0].revoked is True
    still = [row for row in store.list_public() if not row["revoked"]]
    assert [row["key_id"] for row in still] == [later.key_id]
    unknown_id = "0123456789ab"
    assert unknown_id != later.key_id
    with pytest.raises(UmbraError, match=unknown_id):
        store.revoke(key_id=unknown_id)
    assert [row["key_id"] for row in store.list_public() if not row["revoked"]] == [later.key_id]


def test_keys_export_includes_key_id_and_revoke_splits_one_second(tmp_path):
    """Two keys for one email in one second stay distinct in export and revoke."""
    index = _index(tmp_path)
    store = ApiKeyStore(keys_path_for(index), clock=lambda: 1_700_000_000.0)
    signup = Signup("ada@example.com", "Ada", None, None)
    secret_a, first = store.create(signup, signup_net="203.0.113.1")
    secret_b, second = store.create(signup, signup_net="203.0.113.2")
    assert first.created_at == second.created_at
    assert first.key_id != second.key_id
    unknown_id = "0123456789ab"
    assert unknown_id not in {first.key_id, second.key_id}
    runner = CliRunner()
    exported = runner.invoke(cli, ["keys", "export", "--format", "json", "--db", str(index)])
    assert exported.exit_code == 0, exported.output
    rows = json.loads(exported.output)
    assert [row["key_id"] for row in rows] == sorted([first.key_id, second.key_id])
    assert all(row["status"] == "active" for row in rows)
    assert "digest" not in rows[0]
    assert secret_a not in exported.output
    assert secret_b not in exported.output
    csv_out = runner.invoke(cli, ["keys", "export", "--format", "csv", "--db", str(index)])
    assert csv_out.exit_code == 0, csv_out.output
    assert csv_out.output.splitlines()[0].split(",")[1] == "key_id"
    assert first.key_id in csv_out.output
    assert second.key_id in csv_out.output
    assert secret_a not in csv_out.output
    ambiguous = runner.invoke(
        cli,
        [
            "keys",
            "revoke",
            "ada@example.com",
            "--created",
            first.created_at,
            "--db",
            str(index),
        ],
    )
    assert ambiguous.exit_code != 0
    assert "More than one" in ambiguous.output
    assert store.authenticate({"authorization": f"Bearer {secret_b}"}).status == "ok"
    revoked = runner.invoke(cli, ["keys", "revoke", "--key-id", first.key_id, "--db", str(index)])
    assert revoked.exit_code == 0, revoked.output
    assert first.key_id in revoked.output
    assert secret_a not in revoked.output
    assert "sha256" not in revoked.output
    again = json.loads(
        runner.invoke(cli, ["keys", "export", "--format", "json", "--db", str(index)]).output
    )
    by_id = {row["key_id"]: row["status"] for row in again}
    assert by_id[first.key_id] == "revoked"
    assert by_id[second.key_id] == "active"
    assert store.authenticate({"authorization": f"Bearer {secret_b}"}).status == "ok"
    assert store.authenticate({"authorization": f"Bearer {secret_a}"}).status == "revoked"
    unknown = runner.invoke(cli, ["keys", "revoke", "--key-id", unknown_id, "--db", str(index)])
    assert unknown.exit_code != 0
    assert unknown_id in unknown.output
    assert "No active key" in unknown.output
    malformed = runner.invoke(
        cli, ["keys", "revoke", "--key-id", "not-a-key-id", "--db", str(index)]
    )
    assert malformed.exit_code != 0
    assert "12 hex digits" in malformed.output
    assert store.authenticate({"authorization": f"Bearer {secret_b}"}).status == "ok"
    missing = runner.invoke(cli, ["keys", "revoke", "--db", str(index)])
    assert missing.exit_code != 0
    assert "--key-id" in missing.output
    other = runner.invoke(
        cli,
        ["keys", "revoke", "ada@example.com", "--key-id", second.key_id, "--db", str(index)],
    )
    assert other.exit_code == 0, other.output
    assert store.authenticate({"authorization": f"Bearer {secret_b}"}).status == "revoked"


def test_revoke_by_key_id_leaves_every_other_key_active(tmp_path):
    """A key id revokes one row. A shared prefix, or a selector that does not match, does not."""
    path = tmp_path / "api-keys.db"
    store = ApiKeyStore(path, clock=lambda: 1_700_000_000.0)
    _secret, record = store.create(
        Signup("ada@example.com", None, None, None), signup_net="203.0.113.1"
    )
    with pytest.raises(UmbraError, match="valid address"):
        store.revoke("not-an-email")
    with pytest.raises(UmbraError, match="nobody@example.com"):
        store.revoke("nobody@example.com")
    with pytest.raises(UmbraError, match=record.key_id):
        store.revoke("bea@example.com", key_id=record.key_id)
    with pytest.raises(UmbraError, match="1999-01-01T00:00:00Z"):
        store.revoke(key_id=record.key_id, created_at="1999-01-01T00:00:00Z")
    assert [row for row in store.list_public() if row["revoked"]] == []
    prefix = "abcdefabcdef"
    assert prefix != record.key_id
    conn = sqlite3.connect(path)
    try:
        for index, email in enumerate(("bea@example.com", "cy@example.com")):
            conn.execute(
                "INSERT INTO keys (digest, email, name, organization, intended_use, "
                "created_at, revoked, signup_net) VALUES (?, ?, NULL, NULL, NULL, ?, 0, ?)",
                (
                    f"sha256:{prefix}{index}{'0' * 51}",
                    email,
                    "2020-01-01T00:00:00Z",
                    "198.51.100.9",
                ),
            )
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(UmbraError, match="More than one"):
        store.revoke(key_id=prefix)
    active = {row["email"] for row in store.list_public() if not row["revoked"]}
    assert active == {"ada@example.com", "bea@example.com", "cy@example.com"}


def test_hosted_limits_documents_the_key_and_the_cli():
    page = (REPO / "docs" / "hosted-limits.md").read_text(encoding="utf-8")
    assert "https://api.umbra-py.space/keys" in page
    assert "requests.post" in page
    assert 'headers={"Authorization": f"Bearer {key}"}' in page
    assert "umbra keys list" not in page
    assert "--base-url" not in page
    assert "umbra keys revoke" in page
    assert "umbra keys request --email" in page
    assert "umbra keys export" in page
    assert "--created" in page
    assert "umbra keys revoke --key-id" in page
    assert "`key_id`" in page
    assert "http_request" in page
    assert "Anonymous requests omit `key_id`" in page
    assert "api-keys.db" in page
    assert "accepted sign-up attempts" in page
    assert "successful creates" not in page
    assert "600" in page
    assert "**burst of 64**" in page
    assert "/64" in page
    assert "**3** active" in page
    assert "**25** active" in page
    assert "POST /keys" in page
    assert "curl" in page
    assert "no-store" in page
    assert "X-API-Key" not in page
    assert "api-keys.json" not in page
    assert "UMBRA_API_KEY_PEPPER" not in page
    assert "UMBRA_API_KEY_CONCURRENCY" not in page
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "POST /keys" in changelog
    assert "api-keys.db" in changelog
    assert "umbria" not in page.lower()
    assert "umbria" not in changelog.lower()


def _assert_license_and_optional_help(link: str, *, help_present: bool) -> None:
    assert 'rel="license"' in link
    assert serve.LICENSE_URL in link
    if help_present:
        assert 'rel="help"' in link
        assert serve.KEY_DOCS_URL in link
        assert link.index('rel="license"') < link.index('rel="help"')
    else:
        assert 'rel="help"' not in link
        assert serve.KEY_DOCS_URL not in link


@pytestmark_public_app
def test_anonymous_429_and_low_remaining_merge_the_key_docs_link(tmp_path, monkeypatch):
    _fast_search(monkeypatch)
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, cache_dir=tmp_path / "art")
    headers = {"x-real-ip": "203.0.113.80"}
    with _client(app) as client:
        first = client.get("/search?limit=1", headers=headers)
        assert first.status_code == 200
        remaining = int(first.headers["x-ratelimit-remaining"])
        assert remaining > serve.ANON_KEY_LINK_REMAINING
        _assert_license_and_optional_help(first.headers["Link"], help_present=False)
        # Spend tokens until remaining is at the documented threshold.
        while remaining > serve.ANON_KEY_LINK_REMAINING:
            resp = client.get("/search?limit=1", headers=headers)
            assert resp.status_code == 200
            remaining = int(resp.headers["x-ratelimit-remaining"])
        low = client.get("/search?limit=1", headers=headers)
        # The previous loop already landed on the threshold; this call may
        # still be allowed with remaining below it, or it may 429.
        if low.status_code == 200:
            assert int(low.headers["x-ratelimit-remaining"]) <= serve.ANON_KEY_LINK_REMAINING
        _assert_license_and_optional_help(low.headers["Link"], help_present=True)
        while True:
            blocked = client.get("/search?limit=1", headers=headers)
            if blocked.status_code == 429:
                break
            assert blocked.status_code == 200
        _assert_license_and_optional_help(blocked.headers["Link"], help_present=True)
        assert "POST /keys" in blocked.json()["hint"]
        assert "umbra keys request --email" in blocked.json()["hint"]


@pytestmark_public_app
def test_keyed_responses_do_not_advertise_the_key_docs_link(tmp_path, monkeypatch):
    _fast_search(monkeypatch)
    monkeypatch.setattr(serve, "API_KEY_RATE_LIMIT", 4)
    monkeypatch.setattr(serve, "API_KEY_BURST", 4)
    index = _index(tmp_path)
    app = serve.build_app(index, public=True, cache_dir=tmp_path / "art")
    with _client(app) as client:
        issued = client.post(
            "/keys",
            json={"email": "ada@example.com"},
            headers={"x-real-ip": "198.51.100.80"},
        )
        secret = issued.json()["key"]
        headers = {"authorization": f"Bearer {secret}", "x-real-ip": "203.0.113.81"}
        ok = client.get("/search?limit=1", headers=headers)
        assert ok.status_code == 200
        _assert_license_and_optional_help(ok.headers["Link"], help_present=False)
        for _ in range(3):
            assert client.get("/search?limit=1", headers=headers).status_code == 200
        over = client.get("/search?limit=1", headers=headers)
        assert over.status_code == 429
        _assert_license_and_optional_help(over.headers["Link"], help_present=False)
        assert "POST /keys" not in over.json()["hint"]


@pytestmark_serve
def test_local_get_keys_stays_absent(tmp_path):
    index = _index(tmp_path)
    app = serve.build_app(index, cache_dir=tmp_path / "art")
    with _client(app) as client:
        assert client.get("/keys").status_code == 404


def test_keys_request_429_mentions_the_cli(monkeypatch):
    import urllib.error
    import urllib.request

    def boom(request, timeout=30):
        raise urllib.error.HTTPError(
            request.full_url,
            429,
            "Too Many Requests",
            hdrs={},
            fp=__import__("io").BytesIO(b'{"message":"Sign-up rate limit exceeded"}'),
        )

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    result = CliRunner().invoke(cli, ["keys", "request", "--email", "ada@example.com"])
    assert result.exit_code != 0
    assert "429" in result.output
    assert "umbra keys request --email" in result.output
