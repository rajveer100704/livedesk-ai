"""Local control UI over a real loopback socket (stdlib HTTP + SSE)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from livedesk.core.state import OperatingMode
from livedesk.runtime import Runtime, RuntimeConfig
from livedesk.ui.server import UIServer


async def request(
    ui: UIServer, method: str, path: str, *, body: object = None,
    token: str | None = "ok", host: str | None = None,
) -> tuple[int, bytes]:  # fmt: skip
    reader, writer = await asyncio.open_connection("127.0.0.1", ui.port)
    data = b"" if body is None else json.dumps(body).encode()
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host or f'127.0.0.1:{ui.port}'}",
             f"Content-Length: {len(data)}", "Connection: close"]  # fmt: skip
    if token is not None:
        lines.append(f"X-LiveDesk-Token: {ui.token if token == 'ok' else token}")
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + data)
    await writer.drain()
    raw = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    head, _, payload = raw.partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), payload


@pytest_asyncio.fixture
async def ui() -> AsyncIterator[UIServer]:
    rt = Runtime(RuntimeConfig(approval_timeout_s=5.0))
    server = UIServer(rt, port=0)
    rt.add_loop(server)
    await rt.build()
    task = asyncio.create_task(rt.run(max_duration_s=20))
    await asyncio.wait_for(server.bound.wait(), 5)
    yield server
    rt.stop("test over")
    outcome = await asyncio.wait_for(task, 10)
    assert outcome.ok, outcome


@pytest.mark.asyncio
async def test_page_state_and_frame(ui: UIServer) -> None:
    status, page = await request(ui, "GET", f"/?token={ui.token}", token=None)
    assert status == 200 and b"EMERGENCY STOP" in page
    # C22: the page must not embed the token; it reads it from its own URL
    assert ui.token.encode() not in page
    assert ui.url.endswith(f"?token={ui.token}")
    status, body = await request(ui, "GET", "/api/state")
    assert status == 200 and json.loads(body)["safety"]["estop_latched"] is False
    for _ in range(50):
        status, body = await request(ui, "GET", f"/api/frame.jpg?token={ui.token}", token=None)
        if status == 200:
            break
        await asyncio.sleep(0.05)
    assert status == 200 and body[:2] == b"\xff\xd8"


@pytest.mark.asyncio
async def test_security_token_host_and_input_validation(ui: UIServer) -> None:
    assert (await request(ui, "GET", "/api/state", token=None))[0] == 403
    assert (await request(ui, "POST", "/api/estop", token="wrong"))[0] == 403
    # DNS-rebinding: right token, foreign Host header
    assert (await request(ui, "POST", "/api/estop", host="evil.example:80"))[0] == 403
    assert (await request(ui, "POST", "/api/mode", body={"mode": "root"}))[0] == 400
    assert (await request(ui, "POST", "/api/instruct", body={"text": ""}))[0] == 400
    assert (await request(ui, "POST", "/api/approve", body={"action_id": "x"}))[0] == 409
    assert (await request(ui, "POST", "/api/instruct", body={"text": "x" * 5000}))[0] == 413
    assert ui.rt.state.safety.get().estop_latched is False


async def raw(ui: UIServer, data: bytes) -> int:
    reader, writer = await asyncio.open_connection("127.0.0.1", ui.port)
    writer.write(data)
    await writer.drain()
    resp = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    return int(resp.split(b" ")[1])


@pytest.mark.asyncio
async def test_page_needs_the_token_and_malformed_requests_get_4xx(ui: UIServer) -> None:
    """Regressions C22 (the page handed the token to any loopback client) and C23
    (malformed headers produced a 500 and a logged traceback)."""
    assert (await request(ui, "GET", "/", token=None))[0] == 403
    assert (await request(ui, "GET", "/?token=wrong", token=None))[0] == 403
    host = f"Host: 127.0.0.1:{ui.port}\r\n"
    for length in (b"-1", b"abc", b"1e3", b"99999999999999999999"):
        req = b"POST /api/estop HTTP/1.1\r\n" + host.encode() + b"Content-Length: " + length
        assert await raw(ui, req + b"\r\n\r\n") == 400, length
    flood = b"GET / HTTP/1.1\r\n" + host.encode() + b"X-Pad: " + b"a" * 20000 + b"\r\n\r\n"
    assert await raw(ui, flood) == 431
    assert ui.rt.state.safety.get().estop_latched is False


@pytest.mark.asyncio
async def test_controls_drive_the_runtime(ui: UIServer) -> None:
    rt = ui.rt
    assert (await request(ui, "POST", "/api/mode", body={"mode": "approval"}))[0] == 200
    assert rt.state.safety.get().mode is OperatingMode.APPROVAL
    assert (await request(ui, "POST", "/api/instruct", body={"text": "open my calendar"}))[0] == 200
    for _ in range(100):
        if pending := rt.approvals.describe_pending():
            break
        await asyncio.sleep(0.05)
    assert pending, "an approval request should be pending in approval mode"
    aid = str(pending[0]["action_id"])
    status, _ = await request(ui, "POST", "/api/approve", body={"action_id": aid, "approved": True})
    assert status == 200
    assert (await request(ui, "POST", "/api/estop"))[0] == 200
    assert rt.state.safety.get().estop_latched
    assert rt.approvals.pending == ()
    assert (await request(ui, "POST", "/api/reset"))[0] == 200
    assert not rt.state.safety.get().estop_latched


@pytest.mark.asyncio
async def test_sse_streams_events(ui: UIServer) -> None:
    reader, writer = await asyncio.open_connection("127.0.0.1", ui.port)
    writer.write(f"GET /api/events?token={ui.token} HTTP/1.1\r\nHost: 127.0.0.1:{ui.port}"
                 "\r\n\r\n".encode())  # fmt: skip
    await writer.drain()
    ui.rt.instruct("open my calendar")
    seen: set[str] = set()
    async with asyncio.timeout(5):
        while not {"state", "event"} <= seen:
            line = (await reader.readline()).decode()
            if line.startswith("event: "):
                seen.add(line[7:].strip())
    writer.close()


@pytest.mark.asyncio
async def test_cli_prints_the_tokenised_url_immediately_when_piped() -> None:
    """Regression (C25): with stdout piped (a log file, a supervisor), the URL sat in
    Python's block buffer until exit, so the console could not be opened."""
    import signal
    import sys

    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "from livedesk.cli import main; raise SystemExit(main())",
        "ui", "--port", "0",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    try:
        assert proc.stdout is not None
        line = (await asyncio.wait_for(proc.stdout.readline(), 20)).decode()
        assert line.startswith("LiveDesk UI: http://127.0.0.1:") and "/?token=" in line
    finally:
        proc.send_signal(signal.SIGTERM)
        await asyncio.wait_for(proc.wait(), 20)


@pytest.mark.asyncio
async def test_page_has_a_strict_csp_pinning_its_own_inline_blocks(ui: UIServer) -> None:
    import base64
    import hashlib
    import re

    reader, writer = await asyncio.open_connection("127.0.0.1", ui.port)
    writer.write(f"GET /?token={ui.token} HTTP/1.1\r\nHost: 127.0.0.1:{ui.port}\r\n"
                 "Connection: close\r\n\r\n".encode())  # fmt: skip
    raw = (await asyncio.wait_for(reader.read(), 5)).decode()
    writer.close()
    head, _, page = raw.partition("\r\n\r\n")
    csp = next(h.split(":", 1)[1] for h in head.split("\r\n")
               if h.lower().startswith("content-security-policy:"))  # fmt: skip
    assert "unsafe-inline" not in csp and "default-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    script = re.search(r"<script>(.*?)</script>", page, re.S)
    assert script is not None
    digest = base64.b64encode(hashlib.sha256(script.group(1).encode()).digest()).decode()
    assert f"'sha256-{digest}'" in csp
    # page text reaches the DOM only as text: no HTML sinks, no inline handlers
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write",
                 " onclick=", " onchange=", " onsubmit=", " style="):  # fmt: skip
        assert sink not in page, sink
