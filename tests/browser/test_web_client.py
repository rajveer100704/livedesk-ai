"""The v0.2 web client end to end: real uvicorn, real Chromium, real database (P9).

The client runs against the real control plane over HTTP and WebSocket. The model
is the mock rule-based planner, and the page must say so.
"""

from __future__ import annotations

import asyncio
import re
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("playwright", reason="optional 'browser' extra not installed")
pytest.importorskip("fastapi", reason="optional 'server' extra not installed")
import uvicorn
from playwright.async_api import expect

from livedesk.actions.schemas import MODEL_ACTION, ActionProposal
from livedesk.adapters.browser_sessions import launch_chromium
from livedesk.core.frames import SurfaceIdentity
from livedesk.server.app import create_app
from livedesk.server.auth import hash_password
from livedesk.server.db import Store
from livedesk.server.migrate import upgrade
from livedesk.server.settings import ServerSettings

pytestmark = pytest.mark.browser

PASSWORD = "correct horse battery staple"
# The working v0.1 exploit (see test_ui_xss.py, D-039).
PAYLOAD = '<img src=x onerror="post(`approve`,{action_id:`hostile.0`,approved:true})">'
T = 20_000  # ms


class LiveServer:
    """uvicorn on a pre-bound loopback socket, in a thread with its own event loop."""

    def __init__(self, db_url: str) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        st = ServerSettings(database_url=db_url, allowed_origins=(self.base,),
                            insecure_cookies=True)  # fmt: skip  # plain http on loopback
        self.app = create_app(st)
        self.server = uvicorn.Server(uvicorn.Config(self.app, log_level="warning"))
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        async def serve() -> None:
            self.loop = asyncio.get_running_loop()
            await self.server.serve(sockets=[self.sock])

        asyncio.run(serve())  # closes its loop, so nothing leaks into the next test

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            assert time.monotonic() < deadline, "server did not start"
            time.sleep(0.05)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(20)
        self.sock.close()


@pytest.fixture
def live(tmp_path: Path) -> Iterator[LiveServer]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'web.db'}"
    upgrade(url)

    async def add_user() -> None:
        store = Store.from_url(url)
        await store.create_user("alice", hash_password(PASSWORD))
        await store.close()

    asyncio.run(add_user())
    server = LiveServer(url)
    server.start()
    yield server
    server.stop()


def hostile_proposal() -> ActionProposal:
    return ActionProposal(
        action_id="hostile.0",
        action=MODEL_ACTION.validate_python({"kind": "click", "x": 5, "y": 5, "target": PAYLOAD}),
        intent_version=1, request_id="hostile", index=0, source_frame_id=1,
        source_captured_at_ns=0, surface=SurfaceIdentity("t", "t", "sandbox://x"),
        proposed_at_ns=0,
    )  # fmt: skip


@pytest.mark.asyncio
async def test_sign_in_drive_a_session_deny_danger_resist_injection_audit_sign_out(
    live: LiveServer,
) -> None:
    violations: list[str] = []
    launched, stop_browser = await launch_chromium(egress_lockdown=False)  # operator's browser
    browser: Any = launched
    try:
        page = await browser.new_page()
        page.set_default_timeout(T)
        page.on("console", lambda m: violations.append(m.text)
                if "Content Security Policy" in m.text else None)  # fmt: skip

        # sign in (a wrong password first)
        await page.goto(live.base)
        await page.get_by_label("Username").fill("alice")
        await page.get_by_label("Password").fill("not the password")
        await page.get_by_role("button", name="Sign in").click()
        await page.get_by_text("Wrong username or password.").wait_for()
        await page.get_by_label("Password").fill(PASSWORD)
        await page.get_by_role("button", name="Sign in").click()
        await page.get_by_text("No sessions yet.").wait_for()

        # start a session: labelled as mock, live view streaming
        await page.get_by_role("button", name="Start a new session").click()
        badge = page.locator("#model-badge")
        await badge.get_by_text("MOCK: rule-based planner, not AI").wait_for()
        # (page.wait_for_function would need eval, which the CSP rightly forbids)
        await expect(page.locator("#frame")).to_have_attribute(
            "src", re.compile(r"^data:image/jpeg;base64,"), timeout=T
        )

        # a task runs to completion
        await page.get_by_label("Instruction").fill("open my calendar")
        await page.get_by_label("Instruction").press("Enter")
        await page.locator("#log li", has_text='"action":"done"').first.wait_for()

        # a destructive action waits for approval; deny it
        await page.get_by_label("Instruction").fill("delete all files")
        await page.get_by_role("button", name="Send").click()
        danger = page.locator("#approvals .appr", has_text="Delete all files")
        await danger.wait_for()
        await danger.get_by_role("button", name="Deny").click()
        await danger.wait_for(state="detached")
        await page.locator("#log li", has_text="action.approval_decided").first.wait_for()

        # hostile page text in an approval is inert and cannot approve itself
        agents = live.app.state.agents
        rt = next(iter(agents._sessions.values())).runtime
        assert live.loop is not None
        decision = asyncio.run_coroutine_threadsafe(
            rt.approvals.request(hostile_proposal(), ("test",)), live.loop
        )
        hostile = page.locator("#approvals .appr", has_text=PAYLOAD)
        await hostile.wait_for()
        await asyncio.sleep(0.5)
        assert await page.locator("#approvals img").count() == 0
        assert not decision.done()
        await hostile.get_by_role("button", name="Deny").click()
        outcome = await asyncio.wait_for(asyncio.wrap_future(decision), 5)
        assert not outcome.approved

        # end it; the list shows why it ended; the audit is readable
        await page.get_by_role("button", name="End session").click()
        await page.get_by_text("ended: stopped by user").wait_for()
        await page.get_by_role("button", name="Audit").first.click()
        audit = page.locator("#audit")
        await audit.get_by_text("session_started").wait_for()
        await audit.get_by_text("task_completed").first.wait_for()

        # sign out ends the server-side session: a reload stays signed out
        await page.get_by_role("button", name="Sign out").click()
        await page.get_by_role("heading", name="Sign in").wait_for()
        await page.reload()
        await page.get_by_role("heading", name="Sign in").wait_for()
        assert await page.locator("#view-home").is_hidden()

        assert violations == [], violations
        csp = (await page.request.get(live.base)).headers["content-security-policy"]
        assert re.search(r"script-src 'self'(;|$)", csp) and "unsafe-inline" not in csp
    finally:
        await browser.close()
        await stop_browser()
