"""Security properties of the control plane, by threat (docs/SECURITY.md, P14).

Runs on SQLite, and on PostgreSQL when LIVEDESK_TEST_POSTGRES_URL is set.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="optional 'server' extra not installed")
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from starlette.websockets import WebSocketDisconnect

from livedesk.safety.audit import verify
from livedesk.server import protocol as P
from livedesk.server.app import COOKIE, create_app
from livedesk.server.db import Store, agent_sessions, audit_events
from livedesk.server.settings import ServerSettings
from tests.server.test_server_api import ORIGIN, H, db_url, login, until

__all__ = ["db_url"]  # the fixture, re-used: same databases as the API tests
J = {**H, "content-type": "application/json"}
EVIL = "https://evil.example"


@pytest.fixture
def client(db_url: str) -> Iterator[TestClient]:
    st = ServerSettings(database_url=db_url, allowed_origins=(ORIGIN,), insecure_cookies=False,
                        max_agent_sessions=2, max_sessions_per_user=1,
                        instructions_per_minute=3)  # fmt: skip
    with TestClient(create_app(st), base_url="https://testserver") as c:
        yield c


def ws_headers(c: TestClient) -> dict[str, str]:
    return {**H, "cookie": f"{COOKIE}={c.cookies[COOKIE]}"}


def drain(ws: Any) -> None:
    for _ in range(200):
        ws.receive_json()


def hello(ws: Any) -> None:
    ws.send_text(json.dumps({"type": "hello", "protocol": P.PROTOCOL}))
    until(ws, lambda m: m["type"] == "welcome")


# -- browser-facing headers: CORS, framing, sniffing, caching ------------------------------


def test_no_cross_origin_reads_are_granted(client: TestClient) -> None:
    login(client)
    pre = client.options("/api/v1/sessions", headers={
        "origin": EVIL, "access-control-request-method": "POST",
        "access-control-request-headers": "content-type"})  # fmt: skip
    assert "access-control-allow-origin" not in pre.headers
    r = client.get("/api/v1/sessions", headers={"origin": EVIL})
    assert "access-control-allow-origin" not in r.headers
    assert "access-control-allow-credentials" not in r.headers
    # and a state change from that origin is refused outright (CSRF)
    assert client.post("/api/v1/sessions", headers={"origin": EVIL,
                       "content-type": "application/json"}).status_code == 403  # fmt: skip


def test_every_response_carries_the_hardening_headers(client: TestClient) -> None:
    for path in ("/", "/healthz", "/api/v1/me", "/static/app.js"):
        h = client.get(path).headers
        assert "script-src 'self'" in h["content-security-policy"], path
        assert "unsafe-inline" not in h["content-security-policy"].split("script-src")[1], path
        assert h["x-frame-options"] == "DENY" and h["x-content-type-options"] == "nosniff"
        assert h["referrer-policy"] == "no-referrer"
        assert h["strict-transport-security"].startswith("max-age=")
    assert client.get("/api/v1/me").headers["cache-control"] == "no-store"


# -- denial of service: message size, garbage, instruction floods --------------------------


def test_oversized_and_repeated_invalid_messages_are_bounded(client: TestClient) -> None:
    login(client)
    sid = client.post("/api/v1/sessions", headers=J).json()["id"]
    with client.websocket_connect(f"/api/v1/sessions/{sid}/ws", headers=ws_headers(client)) as ws:
        hello(ws)
        ws.send_text(json.dumps({"type": "instruct", "text": "x" * (P.MAX_MESSAGE_BYTES + 1)}))
        err = until(ws, lambda m: m["type"] == "error")
        assert "larger than" in err["message"]
        for _ in range(P.MAX_INVALID):
            ws.send_text("{not json")
        with pytest.raises(WebSocketDisconnect) as closed:
            drain(ws)
        assert closed.value.code == P.CLOSE_TOO_MANY_ERRORS


def test_instruction_floods_are_rate_limited_across_reconnects(client: TestClient) -> None:
    login(client)
    sid = client.post("/api/v1/sessions", headers=J).json()["id"]
    url = f"/api/v1/sessions/{sid}/ws"
    with client.websocket_connect(url, headers=ws_headers(client)) as ws:
        hello(ws)
        for i in range(3):  # the burst
            ws.send_text(json.dumps({"type": "instruct", "text": f"open my calendar {i}"}))
        ws.send_text(json.dumps({"type": "instruct", "text": "open my calendar again"}))
        err = until(ws, lambda m: m["type"] == "error")
        assert "too many instructions" in err["message"]
    with client.websocket_connect(url, headers=ws_headers(client)) as ws:  # reconnect
        hello(ws)
        ws.send_text(json.dumps({"type": "instruct", "text": "open my calendar"}))
        err = until(ws, lambda m: m["type"] == "error")
        assert "too many instructions" in err["message"]  # not refilled by reconnecting
    snap = client.get("/api/v1/diagnostics").json()
    assert snap["agent_sessions"]["yours"] == 1


# -- audit integrity and retention ----------------------------------------------------------


def _run_session(c: TestClient) -> str:
    sid = str(c.post("/api/v1/sessions", headers=J).json()["id"])
    with c.websocket_connect(f"/api/v1/sessions/{sid}/ws", headers=ws_headers(c)) as ws:
        hello(ws)
        ws.send_text(json.dumps({"type": "instruct", "text": "open my calendar"}))
        until(ws, lambda m: m["type"] == "event" and m["event"]["kind"] == "action.executed"
              and m["event"]["data"].get("action") == "done")  # fmt: skip
    assert c.delete(f"/api/v1/sessions/{sid}", headers=H).json() == {"ok": True}
    return sid


def test_tampering_with_the_persisted_audit_is_detected(
    client: TestClient, db_url: str, tmp_path: Path
) -> None:
    login(client)
    sid = _run_session(client)

    async def tamper() -> None:
        store = Store.from_url(db_url)
        async with store.engine.begin() as conn:
            row = (await conn.execute(select(audit_events).where(
                audit_events.c.agent_session_id == sid,
                audit_events.c.event == "task_completed"))).first()  # fmt: skip
            assert row is not None
            record = dict(row.record)
            record["summary"] = "something else happened"
            await conn.execute(update(audit_events).where(audit_events.c.id == row.id)
                               .values(record=record))  # fmt: skip
        await store.close()

    def chain_ok() -> bool:
        records = client.get(f"/api/v1/sessions/{sid}/audit").json()["records"]
        path = tmp_path / "chain.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        return verify(path).ok

    assert chain_ok()
    asyncio.run(tamper())
    assert not chain_ok()


def test_purge_deletes_only_old_ended_sessions_and_their_audit(
    client: TestClient, db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from livedesk.server import cli

    login(client)
    old = _run_session(client)
    recent = _run_session(client)
    live = client.post("/api/v1/sessions", headers=J)
    assert live.status_code == 201

    async def age(sid: str, days: int) -> None:
        store = Store.from_url(db_url)
        async with store.engine.begin() as conn:
            await conn.execute(update(agent_sessions).where(agent_sessions.c.id == sid).values(
                ended_at=dt.datetime.now(dt.UTC) - dt.timedelta(days=days)))  # fmt: skip
        await store.close()

    asyncio.run(age(old, 40))
    asyncio.run(age(recent, 2))
    monkeypatch.setenv("LIVEDESK_DATABASE_URL", db_url)
    monkeypatch.setenv("LIVEDESK_ALLOWED_ORIGINS", ORIGIN)
    assert cli.run(argparse.Namespace(cmd="admin", admin_cmd="purge", older_than_days=30)) == 0

    async def remaining() -> tuple[set[str], set[str]]:
        store = Store.from_url(db_url)
        async with store.engine.connect() as conn:
            ss = {r.id for r in await conn.execute(select(agent_sessions.c.id))}
            ev = {r.agent_session_id for r in await conn.execute(
                select(audit_events.c.agent_session_id))}  # fmt: skip
        await store.close()
        return ss, ev

    sessions, with_audit = asyncio.run(remaining())
    assert old not in sessions and old not in with_audit
    assert recent in sessions and recent in with_audit
    assert live.json()["id"] in sessions  # a live session is never purged
