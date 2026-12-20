"""SIGTERM to a real `livedesk serve`: live sessions end cleanly and are recorded (P10).

This is what a container stop or a Fly.io deploy does to the process.
"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="optional 'server' extra not installed")
import httpx2 as httpx

from livedesk.server.auth import hash_password
from livedesk.server.db import Store
from livedesk.server.migrate import upgrade

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_sigterm_ends_live_sessions_and_records_why(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'g.db'}"
    upgrade(url)

    async def add_user() -> None:
        s = Store.from_url(url)
        await s.create_user("alice", hash_password("correct horse battery staple"))
        await s.close()

    asyncio.run(add_user())
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ, "LIVEDESK_DATABASE_URL": url, "LIVEDESK_INSECURE_COOKIES": "1",
           "LIVEDESK_ALLOWED_ORIGINS": base}  # fmt: skip
    proc = subprocess.Popen(
        [sys.executable, "-m", "livedesk.cli", "serve", "--port", str(port)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=tmp_path,
    )  # fmt: skip
    try:
        with httpx.Client(base_url=base, timeout=5) as c:
            deadline = time.monotonic() + 30
            while True:
                try:
                    if c.get("/healthz").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                assert time.monotonic() < deadline, "server did not start"
                time.sleep(0.2)
            h = {"origin": base}
            assert (
                c.post(
                    "/api/v1/auth/login",
                    headers=h,
                    json={"username": "alice", "password": "correct horse battery staple"},
                ).status_code
                == 200
            )
            sid = c.post("/api/v1/sessions", headers=h, json={}).json()["id"]
            time.sleep(1.5)  # the session is running
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    log = out.decode(errors="replace")
    # uvicorn re-raises the SIGTERM after its graceful shutdown, so the parent sees the
    # conventional "terminated by SIGTERM" (exit 143 in a container); 0 is also fine.
    assert proc.returncode in (0, -signal.SIGTERM), log
    assert "Traceback" not in log, log
    assert "Application shutdown complete" in log, log

    async def ended() -> tuple[str | None, list[str]]:
        s = Store.from_url(url)
        rows = await s.agent_sessions_for((await s.user_by_name("alice")).id)  # type: ignore[union-attr]
        audit = await s.audit_for(sid, rows[0].user_id)
        await s.close()
        return rows[0].end_reason, [r["event"] for r in audit]

    reason, events = asyncio.run(ended())
    assert reason == "server shutdown", reason
    assert events and events[0] == "session_started"  # audit flushed before exit
