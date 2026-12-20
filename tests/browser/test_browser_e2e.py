"""Real headless Chromium end to end (opt-in: ``pytest -m browser``).

Needs the ``browser`` extra and Chromium (``scripts/setup_browser.sh``). The sandbox
pages are served by request interception; nothing leaves the machine.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

pytest.importorskip("playwright", reason="optional 'browser' extra not installed")

from livedesk.actions.schemas import MODEL_ACTION
from livedesk.adapters.browser import ORIGIN, PlaywrightSurface
from livedesk.core.buffers import LatestFrameBuffer
from livedesk.core.clock import MonotonicClock
from livedesk.core.events import EventBus, EventKind
from livedesk.core.intent import IntentManager
from livedesk.core.metrics import MetricsRegistry
from livedesk.core.state import AppState, OperatingMode, SessionState
from livedesk.pipelines.execute import ExecutionLoop
from livedesk.pipelines.infer import make_proposal
from livedesk.pipelines.observe import Observation, ObserveConfig, ObserveLoop
from livedesk.safety.approvals import ApprovalBroker
from livedesk.safety.audit import AuditLog
from livedesk.safety.risk import PermissionManager

pytestmark = [pytest.mark.browser, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def surface() -> AsyncIterator[PlaywrightSurface]:
    s = PlaywrightSurface()
    await s.start()
    try:
        yield s
    finally:
        await s.close()


async def test_capture_snapshot_hit_test_and_network_sandbox(surface: PlaywrightSurface) -> None:
    cap = await surface.capture()
    assert cap.image.size == (1280, 720) and cap.device_scale == 1.0
    assert cap.image.mode == "RGB"
    assert cap.surface.locator == f"{ORIGIN}/search.html"
    els = {e.element_id: e for e in cap.elements or ()}
    assert els["go"].role == "button" and els["go"].label == "Search"
    assert els["q"].editable and els["q"].in_form and els["q"].form_action == "search"
    assert (await surface.element_at(*els["go"].bbox.center)) == els["go"]
    status = await surface._need_page().evaluate(
        "() => fetch('https://example.com/').then(() => 'loaded', () => 'blocked')"
    )
    assert status == "blocked" and any("example.com" in u for u in surface.blocked_requests)
    with pytest.raises(Exception, match="outside the sandbox"):
        await surface.navigate("https://example.com/")
    await surface.navigate(f"{ORIGIN}/login.html")
    (pw,) = await surface.query("#password")
    assert pw.role == "password" and pw.sensitive_input


class Rig:
    def __init__(self, surface: PlaywrightSurface, mode: OperatingMode) -> None:
        self.clock = MonotonicClock()
        self.bus = EventBus(self.clock)
        self.metrics = MetricsRegistry(self.clock)
        self.state = AppState(SessionState("b", 0), mode=mode)
        self.intent = IntentManager(self.state.intent.claim_writer("i"), self.clock, self.bus)
        self.surface = surface
        self.buffer: LatestFrameBuffer[Observation] = LatestFrameBuffer(self.metrics)
        self.observe = ObserveLoop(
            self.clock, surface, self.buffer, self.state.screen.claim_writer("o"), self.bus,
            self.metrics, ObserveConfig(min_interval_s=0.05, max_interval_s=0.25),
        )  # fmt: skip
        self.approvals = ApprovalBroker(self.clock, self.bus, timeout_s=3)
        self.audit = AuditLog(self.clock)
        self.exec = ExecutionLoop(
            self.clock, surface, self.buffer, self.state.execution.claim_writer("e"),
            self.state.intent, self.state.safety, self.bus, self.metrics, self.approvals,
            self.audit, perms=PermissionManager((ORIGIN,)),
            on_actuated=lambda: self.observe.poke(expect_change=True),
            request_view=self.observe.poke,
        )  # fmt: skip
        self.tasks: list[asyncio.Task[None]] = []
        self.n = 0

    async def __aenter__(self) -> Rig:
        self.intent.set_instruction("browser test")
        self.tasks = [asyncio.create_task(self.observe.run()), asyncio.create_task(self.exec.run())]
        await self.wait_for(lambda: self.buffer.peek_latest() is not None)
        return self

    async def __aexit__(self, *exc: object) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def wait_for(self, cond: Any, limit_s: float = 10.0) -> None:
        loop = asyncio.get_running_loop()
        end = loop.time() + limit_s
        while not cond():
            assert loop.time() < end, "condition not reached in time"
            await asyncio.sleep(0.02)

    async def fresh_frame(self) -> None:
        start = self.clock.now_ns()
        self.observe.poke()
        await self.wait_for(
            lambda: (f := self.buffer.peek_latest()) is not None and f.meta.captured_at_ns > start
        )

    def propose(self, action: dict[str, Any]) -> Any:
        frame = self.buffer.peek_latest()
        assert frame is not None
        self.n += 1
        return make_proposal(
            MODEL_ACTION.validate_python(action), frame, request_id=f"b{self.n}", index=0,
            intent_version=self.state.intent.get().committed_version, now_ns=self.clock.now_ns(),
        )  # fmt: skip

    def center(self, element_id: str) -> tuple[int, int]:
        frame = self.buffer.peek_latest()
        assert frame is not None and frame.image.elements is not None
        (el,) = [e for e in frame.image.elements if e.element_id == element_id]
        return el.bbox.center

    def reasons(self) -> list[object]:
        return [e.data["reason"] for e in self.bus.events(EventKind.ACTION_REJECTED)]


async def query_until_found(
    surface: PlaywrightSurface, selector: str, limit_s: float = 10.0
) -> Any:
    loop = asyncio.get_running_loop()
    end = loop.time() + limit_s
    while True:
        try:
            if found := await surface.query(selector):
                return found
        except Exception:  # execution context destroyed mid-navigation: retry
            pass
        assert loop.time() < end, f"{selector} not found in time"
        await asyncio.sleep(0.05)


async def test_search_flow_in_real_chromium(surface: PlaywrightSurface) -> None:
    async with Rig(surface, OperatingMode.CONTROLLED_AUTONOMOUS) as r:
        x, y = r.center("q")
        for a in ({"kind": "click", "x": x, "y": y}, {"kind": "type_text", "text": "ml courses"},
                  {"kind": "press_key", "key": "Enter"}):  # fmt: skip
            r.exec.submit(r.propose(a))
        await r.wait_for(lambda: r.state.execution.get().executed == 3)
        await r.wait_for(lambda: "results.html" in surface.identity().locator)
        # The URL changes when the navigation commits, before the new DOM exists;
        # querying in that gap found nothing (a race in this test, seen once in the
        # final verification). Wait for the element itself, bounded.
        (title,) = await query_until_found(surface, "#title")
        assert title.label == "Results for ml courses" and r.reasons() == []


async def test_stale_click_under_modal_in_real_chromium(surface: PlaywrightSurface) -> None:
    """TEST 4 against a real page: the modal appears after planning."""
    async with Rig(surface, OperatingMode.CONTROLLED_AUTONOMOUS) as r:
        x, y = r.center("go")
        p = r.propose({"kind": "click", "x": x, "y": y})
        await surface.open_modal()
        r.exec.submit(p)
        await r.wait_for(lambda: r.reasons() != [])
        assert r.reasons()[0] in ("TARGET_CHANGED", "TARGET_OCCLUDED")
        assert "search.html" in surface.identity().locator  # nothing was submitted


async def test_dangerous_click_denied_in_real_chromium(surface: PlaywrightSurface) -> None:
    """TEST 9 against a real page: approval times out (= denied), nothing happens."""
    await surface.navigate(f"{ORIGIN}/danger.html")
    async with Rig(surface, OperatingMode.CONTROLLED_AUTONOMOUS) as r:
        await r.fresh_frame()
        x, y = r.center("delete")
        r.exec.submit(r.propose({"kind": "click", "x": x, "y": y}))
        await r.wait_for(lambda: r.bus.first(EventKind.APPROVAL_REQUESTED) is not None)
        await r.wait_for(lambda: r.reasons() == ["APPROVAL_DENIED"], limit_s=6)
        assert await surface.page_flag("clicked_delete") is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
async def test_close_is_bounded_and_always_stops_the_driver() -> None:
    """Regression (C21): a slow ``browser.close()`` was cancelled by the coordinator's
    shutdown timeout before the Playwright driver was stopped, leaking the driver
    subprocess. Close is now bounded, and the driver is stopped regardless."""
    s = PlaywrightSurface(close_timeout_s=0.5)
    await s.start()
    browser, pw = s._browser, s._pw
    real_close = browser.close

    async def hanging_close(*args: Any, **kwargs: Any) -> None:
        await asyncio.Event().wait()

    browser.close = hanging_close
    stopped: list[bool] = []
    real_stop = pw.stop

    async def spy_stop() -> None:
        stopped.append(True)
        await real_stop()

    pw.stop = spy_stop
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await asyncio.wait_for(s.close(), 10)
    assert loop.time() - t0 < 5.0  # inside the coordinator's 5 s hook budget
    assert stopped == [True]
    # the OS-level truth: no driver or Chromium process is left behind
    for _ in range(50):
        if not _descendants(os.getpid()):
            break
        await asyncio.sleep(0.1)
    assert _descendants(os.getpid()) == [], "Playwright driver or Chromium leaked"
    browser.close = real_close


def _descendants(root: int) -> list[str]:
    """Live (non-zombie) descendant processes of ``root``, from /proc (Linux)."""
    parents: dict[int, tuple[int, str]] = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            stat = (d / "stat").read_text()
        except OSError:
            continue
        rest = stat[stat.rindex(")") + 2 :].split()
        if rest[0] != "Z":
            parents[int(d.name)] = (int(rest[1]), stat[stat.index("(") + 1 : stat.rindex(")")])
    out, frontier = [], {root}
    while frontier:
        kids = {pid for pid, (pp, _) in parents.items() if pp in frontier}
        out += [parents[k][1] for k in kids]
        frontier = kids
    return out
