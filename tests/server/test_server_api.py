"""Control plane: auth, CSRF checks, ownership, limits, WebSocket protocol, audit (D-038).

Real FastAPI app, real SQLite database (a temp file), real runtimes with the mock
model on the synthetic GUI. Requests go over HTTPS to the ASGI app, so ``Secure``
cookies behave as in production.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="optional 'server' extra not installed")
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from livedesk.safety.audit import verify
from livedesk.server import protocol as P
from livedesk.server.app import COOKIE, create_app
from livedesk.server.auth import hash_password
from livedesk.server.db import Store
from livedesk.server.migrate import downgrade, upgrade
from livedesk.server.settings import ServerSettings

ORIGIN = "https://app.example.test"
H = {"origin": ORIGIN}
PASSWORD = "correct horse battery staple"


# LIVEDESK_TEST_POSTGRES_URL also runs every test here against PostgreSQL.
DATABASES = ["sqlite"] + (["postgres"] if os.environ.get("LIVEDESK_TEST_POSTGRES_URL") else [])


@pytest.fixture(params=DATABASES)
def db_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "postgres":
        url = os.environ["LIVEDESK_TEST_POSTGRES_URL"]
        downgrade(url, "base")
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    upgrade(url)  # the real migrations, not create_all

    async def setup() -> None:
        store = Store.from_url(url)
        for name in ("alice", "bob"):
            await store.create_user(name, hash_password(PASSWORD))
        await store.close()

    asyncio.run(setup())
    return url


@pytest.fixture
def client(db_url: str) -> Iterator[TestClient]:
    st = ServerSettings(database_url=db_url, allowed_origins=(ORIGIN,), insecure_cookies=False,
                        max_agent_sessions=2, max_sessions_per_user=1)  # fmt: skip
    with TestClient(create_app(st), base_url="https://testserver") as c:
        yield c


def login(c: TestClient, user: str = "alice", password: str = PASSWORD) -> Any:
    return c.post("/api/v1/auth/login", json={"username": user, "password": password}, headers=H)


def test_health_and_readiness(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    r = client.get("/readyz")
    assert r.status_code == 200 and r.json()["status"] == "ready"


def test_login_sets_a_hardened_cookie_and_stores_only_a_token_hash(
    client: TestClient, db_url: str
) -> None:
    r = login(client)
    assert r.status_code == 200 and r.json() == {"username": "alice"}
    cookie = r.headers["set-cookie"]
    for flag in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"):
        assert flag.lower() in cookie.lower(), cookie
    token = client.cookies[COOKIE]

    async def stored() -> list[str]:
        store = Store.from_url(db_url)
        async with store.engine.connect() as conn:
            from sqlalchemy import text

            rows = (await conn.execute(text("select token_hash from auth_sessions"))).all()
        await store.close()
        return [r[0] for r in rows]

    hashes = asyncio.run(stored())
    assert hashes == [hashlib.sha256(token.encode()).hexdigest()] and token not in hashes
    assert client.get("/api/v1/me").json() == {"username": "alice"}


def test_wrong_password_unknown_user_and_throttling(client: TestClient) -> None:
    assert login(client, password="wrong password!!").status_code == 401
    r = login(client, user="nobody")
    assert r.status_code == 401 and r.json()["detail"] == "wrong username or password"
    for _ in range(3):
        login(client, password="wrong password!!")
    # 5 failures from this address: even the right password is refused for now
    assert login(client).status_code == 429


def test_state_changing_requests_need_an_allowed_origin_and_json(client: TestClient) -> None:
    body = {"username": "alice", "password": PASSWORD}
    assert client.post("/api/v1/auth/login", json=body).status_code == 403  # no Origin
    evil = {"origin": "https://evil.example"}
    assert client.post("/api/v1/auth/login", json=body, headers=evil).status_code == 403
    form = client.post("/api/v1/auth/login", data=body, headers=H)  # cross-site form shape
    assert form.status_code == 415
    login(client)
    assert client.post("/api/v1/sessions", headers=evil).status_code == 403


def test_endpoints_require_sign_in(client: TestClient) -> None:
    assert client.get("/api/v1/me").status_code == 401
    assert client.get("/api/v1/sessions").status_code == 401
    r = client.post("/api/v1/sessions", headers={**H, "content-type": "application/json"})
    assert r.status_code == 401


def new_session(c: TestClient) -> dict[str, Any]:
    r = c.post("/api/v1/sessions", headers={**H, "content-type": "application/json"})
    assert r.status_code == 201, r.text
    return dict(r.json())


def test_sessions_are_labelled_limited_and_owned(client: TestClient) -> None:
    login(client)
    s = new_session(client)
    assert s["model"] == "mock" and s["model_kind"].startswith("mock (rule-based")
    r = client.post("/api/v1/sessions", headers={**H, "content-type": "application/json"})
    assert r.status_code == 429  # one live session per user
    alice_cookie = client.cookies[COOKIE]
    client.cookies.clear()  # same client (one event loop), now signed in as bob
    assert login(client, "bob").status_code == 200
    sid = s["id"]
    assert client.get(f"/api/v1/sessions/{sid}/state").status_code == 404
    assert client.get(f"/api/v1/sessions/{sid}/audit").status_code == 404
    assert client.delete(f"/api/v1/sessions/{sid}", headers=H).status_code == 404
    assert client.get("/api/v1/sessions").json() == {"sessions": []}
    with pytest.raises(WebSocketDisconnect) as closed, ws_connect(client, sid) as ws:
        ws.receive_json()
    assert closed.value.code == 4404
    client.cookies.clear()
    client.cookies.set(COOKIE, alice_cookie)
    assert client.get(f"/api/v1/sessions/{sid}/state").json()["state"]["session"]


def ws_connect(c: TestClient, sid: str, headers: dict[str, str] | None = None) -> Any:
    # browsers send the cookie on the upgrade request; the test client must be told to
    cookie = {"cookie": f"{COOKIE}={c.cookies[COOKIE]}"} if COOKIE in c.cookies else {}
    return c.websocket_connect(f"/api/v1/sessions/{sid}/ws", headers={**(headers or H), **cookie})


def until(ws: Any, pred: Any, limit: int = 400) -> dict[str, Any]:
    for _ in range(limit):
        msg = ws.receive_json()
        if pred(msg):
            return dict(msg)
    raise AssertionError("message not received")


def test_websocket_handshake_rules(client: TestClient) -> None:
    login(client)
    sid = new_session(client)["id"]
    evil = {"origin": "https://evil.example"}
    with pytest.raises(WebSocketDisconnect) as no_origin, ws_connect(client, sid, evil) as ws:
        ws.receive_json()
    assert no_origin.value.code == 4403
    with ws_connect(client, sid) as ws:
        ws.send_text(json.dumps({"type": "hello", "protocol": "livedesk.v0"}))
        with pytest.raises(WebSocketDisconnect) as bad:
            ws.receive_json()
    assert bad.value.code == P.CLOSE_BAD_PROTOCOL
    with ws_connect(client, sid) as ws:
        ws.send_text(json.dumps({"type": "instruct", "text": "hi"}))  # not a hello first
        with pytest.raises(WebSocketDisconnect) as first:
            ws.receive_json()
    assert first.value.code == P.CLOSE_NO_HELLO


def test_websocket_drives_the_agent_and_the_audit_is_persisted(
    client: TestClient, tmp_path: Path
) -> None:
    login(client)
    sid = new_session(client)["id"]
    with ws_connect(client, sid) as ws:
        ws.send_text(json.dumps({"type": "hello", "protocol": P.PROTOCOL}))
        welcome = ws.receive_json()
        assert welcome["type"] == "welcome" and welcome["session"]["id"] == sid
        ws.send_text(json.dumps({"type": "ping", "nonce": "n1"}))
        until(ws, lambda m: m == {"type": "pong", "nonce": "n1"})
        ws.send_text(json.dumps({"type": "instruct", "text": "open my calendar", "x": 1}))
        err = until(ws, lambda m: m["type"] == "error")
        assert "extra" in err["message"].lower()  # unknown field rejected, not ignored
        ws.send_text(json.dumps({"type": "frames", "fps": 2}))
        frame = until(ws, lambda m: m["type"] == "frame")
        assert frame["media_type"] == "image/jpeg" and len(frame["data"]) > 1000
        ws.send_text(json.dumps({"type": "instruct", "text": "open my calendar"}))
        done = until(ws, lambda m: m["type"] == "event"
                     and m["event"]["kind"] == "action.executed"
                     and m["event"]["data"].get("action") == "done")  # fmt: skip
        assert done["event"]["session_id"]
    assert client.delete(f"/api/v1/sessions/{sid}", headers=H).json() == {"ok": True}
    listed = client.get("/api/v1/sessions").json()["sessions"]
    assert listed[0]["id"] == sid and not listed[0]["live"]
    assert listed[0]["end_reason"] == "stopped by user"
    records = client.get(f"/api/v1/sessions/{sid}/audit").json()["records"]
    events = [r["event"] for r in records]
    assert events[0] == "session_started" and "task_completed" in events
    chain = tmp_path / "chain.jsonl"
    chain.write_text("".join(json.dumps(r) + "\n" for r in records))
    assert verify(chain).ok  # the persisted records are the intact hash chain


def test_logout_invalidates_the_session_server_side(client: TestClient) -> None:
    login(client)
    token = client.cookies[COOKIE]
    assert client.post("/api/v1/auth/logout", headers={**H, "content-type": "application/json"}
                       ).json() == {"ok": True}  # fmt: skip
    client.cookies.set(COOKIE, token)  # replay the old cookie
    assert client.cookies[COOKIE] == token
    assert client.get("/api/v1/me").status_code == 401


def test_security_headers(client: TestClient) -> None:
    r = client.get("/healthz")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "max-age" in r.headers["strict-transport-security"]
    assert login(client).headers["cache-control"] == "no-store"


def test_idle_sessions_expire(db_url: str) -> None:
    st = ServerSettings(database_url=db_url, allowed_origins=(ORIGIN,), session_idle_s=1)
    with TestClient(create_app(st), base_url="https://testserver") as c:
        login(c)
        assert c.get("/api/v1/me").status_code == 200
        time.sleep(1.2)
        assert c.get("/api/v1/me").status_code == 401
