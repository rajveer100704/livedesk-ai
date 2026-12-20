"""BrowserSessionManager: ownership, limits, expiry, crash recovery (fakes)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from livedesk.adapters.browser_sessions import (
    Browser,
    BrowserSessionManager,
    SessionLimitError,
    SessionLimits,
    SessionNotFoundError,
)
from livedesk.core.clock import FakeClock


class FakeBrowser:
    def __init__(self) -> None:
        self.connected = True
        self.closed = False

    def is_connected(self) -> bool:
        return self.connected

    async def close(self) -> None:
        self.closed = True


class FakeSurface:
    def __init__(self, browser: Any, sid: str, fail_close: bool = False) -> None:
        self.browser = browser
        self.sid = sid
        self.started = self.closed = False
        self.fail_close = fail_close

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True
        if self.fail_close:
            raise RuntimeError("context already gone")


def make(**limits: Any) -> tuple[FakeClock, BrowserSessionManager, list[FakeBrowser]]:
    clock = FakeClock()
    browsers: list[FakeBrowser] = []
    stopped: list[int] = []

    async def launcher() -> tuple[Browser, Callable[[], Awaitable[None]]]:
        b = FakeBrowser()
        browsers.append(b)

        async def stop() -> None:
            stopped.append(1)

        return b, stop

    mgr = BrowserSessionManager(
        clock, SessionLimits(**limits), launcher=launcher, surface_factory=FakeSurface
    )
    return clock, mgr, browsers


@pytest.mark.asyncio
async def test_sessions_share_one_browser_with_unguessable_ids() -> None:
    _clock, mgr, browsers = make(max_per_owner=2)
    a = await mgr.create("alice")
    b = await mgr.create("bob")
    assert len(browsers) == 1 and mgr.launches == 1
    assert isinstance(a.surface, FakeSurface) and isinstance(b.surface, FakeSurface)
    assert a.surface.started
    assert a.surface.browser is b.surface.browser
    assert a.session_id != b.session_id and len(a.session_id) >= 22  # 128-bit token


@pytest.mark.asyncio
async def test_another_owners_session_is_indistinguishable_from_a_missing_one() -> None:
    _clock, mgr, _ = make()
    a = await mgr.create("alice")
    with pytest.raises(SessionNotFoundError, match="no such session") as other:
        mgr.get("mallory", a.session_id)
    with pytest.raises(SessionNotFoundError, match="no such session") as missing:
        mgr.get("mallory", "does-not-exist")
    assert str(other.value) == str(missing.value)
    with pytest.raises(SessionNotFoundError):
        await mgr.close("mallory", a.session_id)
    assert mgr.get("alice", a.session_id) is a  # untouched


@pytest.mark.asyncio
async def test_limits_refuse_instead_of_evicting() -> None:
    _clock, mgr, _ = make(max_sessions=2, max_per_owner=1)
    await mgr.create("alice")
    with pytest.raises(SessionLimitError, match="per user"):
        await mgr.create("alice")
    await mgr.create("bob")
    with pytest.raises(SessionLimitError, match="session limit"):
        await mgr.create("carol")
    assert mgr.count() == 2


@pytest.mark.asyncio
async def test_idle_and_lifetime_expiry() -> None:
    clock, mgr, _ = make(max_per_owner=2, idle_timeout_s=60, max_lifetime_s=300)
    idle = await mgr.create("alice")
    busy = await mgr.create("alice")
    for _ in range(4):
        await clock.advance(50)
        mgr.get("alice", busy.session_id)  # use keeps it alive
    assert await mgr.reap() == 1  # idle one: 200 s without use
    assert isinstance(idle.surface, FakeSurface) and idle.surface.closed
    await clock.advance(100)
    mgr.get("alice", busy.session_id)
    assert await mgr.reap() == 1  # 300 s old: lifetime reached despite use
    assert mgr.count() == 0 and mgr.expired == 2


@pytest.mark.asyncio
async def test_run_loop_reaps_periodically() -> None:
    clock, mgr, _ = make(idle_timeout_s=30, reap_interval_s=10)
    await mgr.create("alice")
    import asyncio

    task = asyncio.create_task(mgr.run())
    await clock.advance(45)
    assert mgr.count() == 0
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_a_crashed_browser_drops_its_sessions_and_is_relaunched() -> None:
    _clock, mgr, browsers = make(max_per_owner=1)
    a = await mgr.create("alice")
    browsers[0].connected = False  # Chromium died
    b = await mgr.create("alice")  # alice's old session went with it: not a limit hit
    assert mgr.launches == 2 and b.surface is not a.surface
    with pytest.raises(SessionNotFoundError):
        mgr.get("alice", a.session_id)


@pytest.mark.asyncio
async def test_close_and_shutdown_survive_failing_surfaces() -> None:
    _clock, mgr, browsers = make(max_per_owner=2)
    a = await mgr.create("alice")
    assert isinstance(a.surface, FakeSurface)
    a.surface.fail_close = True
    await mgr.close("alice", a.session_id)  # logged, not raised
    await mgr.create("alice")
    await mgr.shutdown()
    assert mgr.count() == 0 and browsers[0].closed


@pytest.mark.asyncio
async def test_owner_is_required() -> None:
    _clock, mgr, _ = make()
    with pytest.raises(ValueError, match="owner required"):
        await mgr.create("")


def make_process() -> tuple[BrowserSessionManager, list[FakeBrowser], list[FakeBrowser]]:
    browsers: list[FakeBrowser] = []
    stopped: list[FakeBrowser] = []

    async def launcher() -> tuple[Browser, Callable[[], Awaitable[None]]]:
        b = FakeBrowser()
        browsers.append(b)

        async def stop() -> None:
            stopped.append(b)

        return b, stop

    mgr = BrowserSessionManager(FakeClock(), SessionLimits(max_per_owner=2), launcher=launcher,
                                surface_factory=FakeSurface, isolation="process")  # fmt: skip
    return mgr, browsers, stopped


@pytest.mark.asyncio
async def test_process_isolation_gives_each_session_its_own_browser() -> None:
    mgr, browsers, stopped = make_process()
    a = await mgr.create("alice")
    b = await mgr.create("bob")
    assert isinstance(a.surface, FakeSurface) and isinstance(b.surface, FakeSurface)
    assert len(browsers) == 2 and mgr.launches == 2
    assert a.surface.browser is not b.surface.browser
    await mgr.close("alice", a.session_id)
    assert browsers[0].closed and stopped == [browsers[0]]  # its process is stopped
    assert not browsers[1].closed
    await mgr.shutdown()
    assert stopped == browsers


@pytest.mark.asyncio
async def test_process_isolation_a_crash_loses_only_that_users_session() -> None:
    mgr, browsers, stopped = make_process()
    a = await mgr.create("alice")
    b = await mgr.create("bob")
    browsers[0].connected = False  # alice's Chromium crashed
    await mgr.reap()
    assert mgr.crashes == 1 and stopped == [browsers[0]]  # its driver is cleaned up
    with pytest.raises(SessionNotFoundError):
        mgr.get("alice", a.session_id)
    assert mgr.get("bob", b.session_id) is b


@pytest.mark.asyncio
async def test_shared_browser_crash_is_counted() -> None:
    _clock, mgr, browsers = make(max_per_owner=2)
    await mgr.create("alice")
    await mgr.create("bob")
    browsers[0].connected = False
    await mgr.reap()
    assert mgr.crashes == 2 and mgr.count() == 0


def test_unknown_isolation_mode_is_refused() -> None:
    with pytest.raises(ValueError, match="isolation"):
        BrowserSessionManager(FakeClock(), isolation="thread")  # type: ignore[arg-type]
