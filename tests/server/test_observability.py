"""Observability: correlation ids, secret-free logs, metrics exposition, diagnostics (P11)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="optional 'server' extra not installed")
from fastapi.testclient import TestClient

from livedesk.core.logs import JsonFormatter, RedactingFilter
from livedesk.server.app import COOKIE, create_app
from livedesk.server.auth import hash_password
from livedesk.server.db import Store
from livedesk.server.migrate import upgrade
from livedesk.server.observability import LogContextFilter
from livedesk.server.settings import ServerSettings

ORIGIN = "https://app.example.test"
H = {"origin": ORIGIN}
J = {**H, "content-type": "application/json"}
PASSWORD = "correct horse battery staple"
TOKEN = "m" * 32


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []
        self.records: list[logging.LogRecord] = []
        self.setFormatter(JsonFormatter())
        self.addFilter(RedactingFilter())
        self.addFilter(LogContextFilter())

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        self.lines.append(self.format(record))


@pytest.fixture
def setup(tmp_path: Path) -> Iterator[tuple[TestClient, Capture]]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'o.db'}"
    upgrade(url)

    async def add() -> None:
        s = Store.from_url(url)
        await s.create_user("alice", hash_password(PASSWORD))
        await s.close()

    asyncio.run(add())
    cap = Capture()
    root = logging.getLogger()
    old = root.level
    root.addHandler(cap)
    root.setLevel(logging.INFO)
    st = ServerSettings(database_url=url, allowed_origins=(ORIGIN,), metrics_token=TOKEN)
    try:
        with TestClient(create_app(st), base_url="https://testserver") as c:
            yield c, cap
    finally:
        root.removeHandler(cap)
        root.setLevel(old)


def login(c: TestClient) -> None:
    r = c.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD}, headers=H)
    assert r.status_code == 200


def test_request_ids_are_echoed_when_safe_and_replaced_when_not(
    setup: tuple[TestClient, Capture],
) -> None:
    c, _ = setup
    assert len(c.get("/healthz").headers["x-request-id"]) == 16
    assert c.get("/healthz", headers={"x-request-id": "edge-abc123def"}).headers[
        "x-request-id"] == "edge-abc123def"  # fmt: skip
    bad = c.get("/healthz", headers={"x-request-id": 'x" onload=1'}).headers["x-request-id"]
    assert bad != 'x" onload=1' and len(bad) == 16


def run_session(c: TestClient) -> str:
    sid = c.post("/api/v1/sessions", headers=J).json()["id"]
    cookie = {"cookie": f"{COOKIE}={c.cookies[COOKIE]}"}
    with c.websocket_connect(f"/api/v1/sessions/{sid}/ws", headers={**H, **cookie}) as ws:
        ws.send_text(json.dumps({"type": "hello", "protocol": "livedesk.v1"}))
        ws.send_text(json.dumps({"type": "instruct", "text": "open my calendar"}))
        for _ in range(400):
            m = ws.receive_json()
            if (m["type"] == "event" and m["event"]["kind"] == "action.executed"
                    and m["event"]["data"].get("action") == "done"):  # fmt: skip
                break
    assert c.delete(f"/api/v1/sessions/{sid}", headers=H).json() == {"ok": True}
    return str(sid)


def test_logs_carry_correlation_ids_and_no_secrets(setup: tuple[TestClient, Capture]) -> None:
    c, cap = setup
    login(c)
    token = c.cookies[COOKIE]
    sid = run_session(c)
    by_session = [r for r in cap.records if getattr(r, "session_id", None) == sid]
    assert any(r.getMessage() == "agent session started" for r in by_session)
    assert any(r.getMessage() == "agent session ended" for r in by_session)
    # runtime loops (another task tree) log under the same session id
    assert any(r.name.startswith("livedesk.core") for r in by_session), (
        {r.name for r in by_session},
        [
            (r.name, r.getMessage(), getattr(r, "session_id", None))
            for r in cap.records
            if r.name.startswith("livedesk.core")
        ],
    )
    ended = next(r for r in by_session if r.getMessage() == "agent session ended")
    assert not hasattr(ended, "request_id")  # not the id of the request that created it
    user_ids = {getattr(r, "user_id", None) for r in by_session} - {None}
    assert len(user_ids) == 1 and "alice" not in user_ids  # opaque id, not the username
    text = "\n".join(cap.lines)
    assert PASSWORD not in text and token not in text and "alice" not in text


def test_metrics_need_the_token_and_report_server_runtime_and_model_usage(
    setup: tuple[TestClient, Capture],
) -> None:
    c, _ = setup
    assert c.get("/metrics").status_code == 401
    assert c.get("/metrics", headers={"authorization": "Bearer " + "n" * 32}).status_code == 401
    login(c)
    run_session(c)
    auth = {"authorization": f"Bearer {TOKEN}"}
    prom = c.get("/metrics", headers=auth).text
    for needle in ("livedesk_server_auth_login_ok_total 1", "livedesk_server_ws_connected_total 1",
                   "livedesk_server_sessions_created_total 1",
                   "livedesk_server_sessions_ended_stopped_by_user_total 1",
                   'livedesk_runtime_action_execution_ms{quantile="0.99"}',
                   "livedesk_runtime_action_executed_total"):  # fmt: skip
        assert needle in prom, needle
    snap = c.get("/metrics", headers={**auth, "accept": "application/json"}).json()
    assert snap["server"]["gauges"]["ws.active"] == 0
    assert snap["runtime"]["latencies"]["inference.ttft"]["p99_ms"] is not None
    assert snap["model_usage"] == {}  # the mock planner is not billed inference


def test_metrics_endpoint_does_not_exist_without_a_token(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'n.db'}"
    upgrade(url)
    st = ServerSettings(database_url=url, allowed_origins=(ORIGIN,))
    with TestClient(create_app(st), base_url="https://testserver") as c:
        assert c.get("/metrics", headers={"authorization": "Bearer "}).status_code == 404


def test_ended_sessions_persist_their_metrics_in_the_audit(
    setup: tuple[TestClient, Capture],
) -> None:
    c, _ = setup
    login(c)
    sid = run_session(c)
    records = c.get(f"/api/v1/sessions/{sid}/audit").json()["records"]
    last: dict[str, Any] = records[-1]
    assert last["event"] == "session_metrics" and last["end_reason"] == "stopped by user"
    assert last["model"] == "mock" and last["model_usage"] is None
    lat = last["metrics"]["latencies"]
    assert lat["action.execution"]["count"] >= 1 and "p99_ms" in lat["action.execution"]


def test_diagnostics_are_for_signed_in_users_only(setup: tuple[TestClient, Capture]) -> None:
    c, _ = setup
    assert c.get("/api/v1/diagnostics").status_code == 401
    login(c)
    d = c.get("/api/v1/diagnostics").json()
    assert d["database"] == "ok" and d["agent_sessions"]["yours"] == 0
    assert d["model"] == "mock"
