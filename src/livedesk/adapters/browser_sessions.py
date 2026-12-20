"""Browser sessions for many users on one machine (v0.2, P6; D-037).

One Chromium process is shared, and each session gets its **own browser context**: no
cookies, storage, cache, permissions or history are shared between sessions. The
manager enforces:

* **ownership:** a session is bound to the owner who created it. Every lookup checks
  the owner, and "not yours" is indistinguishable from "does not exist"
  (:class:`SessionNotFoundError`), so ids cannot be probed;
* **unguessable ids:** 128-bit random (``secrets``);
* **limits:** at most ``max_per_owner`` live sessions per owner, and ``max_sessions``
  in total. Over a limit, creation fails (:class:`SessionLimitError`); nothing is
  evicted silently;
* **expiry:** a session idle for ``idle_timeout_s`` or older than ``max_lifetime_s``
  is closed by ``reap()``. The ``run()`` loop calls it every ``reap_interval_s``;
* **crash recovery:** if the shared Chromium dies, its sessions are dropped (their
  pages are gone) and the next ``create()`` launches a new browser.

Times come from the injected :class:`~livedesk.core.clock.Clock`, so expiry is
testable with ``FakeClock``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from livedesk.core.clock import Clock

log = logging.getLogger(__name__)


class SessionError(Exception):
    pass


class SessionNotFoundError(SessionError):
    """No such session *for this owner* (also raised for another owner's session)."""


class SessionLimitError(SessionError):
    pass


class Surface(Protocol):
    async def start(self) -> None: ...

    async def close(self) -> None: ...


class Browser(Protocol):
    def is_connected(self) -> bool: ...

    async def close(self) -> None: ...


SurfaceFactory = Callable[[Any, str], Surface]  # (shared browser, session id) -> surface
BrowserLauncher = Callable[[], Awaitable[tuple[Browser, Callable[[], Awaitable[None]]]]]


@dataclass(frozen=True, slots=True)
class SessionLimits:
    max_sessions: int = 4
    max_per_owner: int = 1
    idle_timeout_s: float = 600.0
    max_lifetime_s: float = 3_600.0
    reap_interval_s: float = 15.0


@dataclass(slots=True)
class BrowserSession:
    session_id: str
    owner: str
    surface: Surface
    created_ns: int
    last_used_ns: int


async def launch_chromium() -> tuple[Browser, Callable[[], Awaitable[None]]]:
    """The real launcher: one headless Chromium, and a function that stops it."""
    from playwright.async_api import async_playwright

    from livedesk.adapters.browser import _browser_env

    pw: Any = await async_playwright().start()  # same launch path as PlaywrightSurface
    try:
        browser = await pw.chromium.launch(headless=True, env=_browser_env())
    except Exception:
        await pw.stop()
        raise
    return browser, pw.stop


def playwright_surface(browser: Any, session_id: str) -> Surface:
    from livedesk.adapters.browser import PlaywrightSurface

    return PlaywrightSurface(browser=browser, surface_id=f"session-{session_id[:8]}")


class BrowserSessionManager:
    def __init__(
        self,
        clock: Clock,
        limits: SessionLimits | None = None,
        *,
        launcher: BrowserLauncher = launch_chromium,
        surface_factory: SurfaceFactory = playwright_surface,
    ) -> None:
        self._clock = clock
        self.limits = limits or SessionLimits()
        self._launcher = launcher
        self._factory = surface_factory
        self._sessions: dict[str, BrowserSession] = {}
        self._browser: Browser | None = None
        self._stop_browser: Callable[[], Awaitable[None]] | None = None
        self._lock = asyncio.Lock()  # creation and teardown are serialised
        self.created = 0
        self.expired = 0
        self.launches = 0

    # -- queries ---------------------------------------------------------------------

    def count(self, owner: str | None = None) -> int:
        return sum(1 for s in self._sessions.values() if owner is None or s.owner == owner)

    def get(self, owner: str, session_id: str) -> BrowserSession:
        s = self._sessions.get(session_id)
        if s is None or not secrets.compare_digest(s.owner, owner):
            raise SessionNotFoundError("no such session")
        s.last_used_ns = self._clock.now_ns()
        return s

    def list(self, owner: str) -> list[BrowserSession]:
        return [s for s in self._sessions.values() if s.owner == owner]

    # -- lifecycle -------------------------------------------------------------------

    async def create(self, owner: str) -> BrowserSession:
        if not owner:
            raise ValueError("owner required")
        async with self._lock:
            self._drop_if_browser_died()
            lim = self.limits
            if self.count(owner) >= lim.max_per_owner:
                raise SessionLimitError(f"at most {lim.max_per_owner} session(s) per user")
            if self.count() >= lim.max_sessions:
                raise SessionLimitError("the server is at its session limit; try again later")
            browser = await self._ensure_browser()
            sid = secrets.token_urlsafe(16)
            surface = self._factory(browser, sid)
            await surface.start()
            now = self._clock.now_ns()
            session = BrowserSession(sid, owner, surface, now, now)
            self._sessions[sid] = session
            self.created += 1
            return session

    async def close(self, owner: str, session_id: str) -> None:
        session = self.get(owner, session_id)  # ownership check
        async with self._lock:
            await self._close(session)

    async def _close(self, session: BrowserSession) -> None:
        if self._sessions.pop(session.session_id, None) is None:
            return
        try:
            await session.surface.close()
        except Exception as exc:
            log.warning("closing session %s failed: %r", session.session_id[:8], exc)

    def _expired(self, s: BrowserSession, now: int) -> bool:
        lim = self.limits
        return (
            now - s.last_used_ns >= lim.idle_timeout_s * 1e9
            or now - s.created_ns >= lim.max_lifetime_s * 1e9
        )

    async def reap(self) -> int:
        """Close expired sessions; returns how many."""
        async with self._lock:
            self._drop_if_browser_died()
            now = self._clock.now_ns()
            stale = [s for s in self._sessions.values() if self._expired(s, now)]
            for s in stale:
                await self._close(s)
            self.expired += len(stale)
            return len(stale)

    async def run(self) -> None:
        while True:
            await self._clock.sleep(self.limits.reap_interval_s)
            n = await self.reap()
            if n:
                log.info("closed %d expired browser session(s)", n)

    async def shutdown(self) -> None:
        async with self._lock:
            for s in list(self._sessions.values()):
                await self._close(s)
            browser, stop = self._browser, self._stop_browser
            self._browser = self._stop_browser = None
        if browser is not None:
            with contextlib.suppress(Exception):
                await browser.close()
        if stop is not None:
            with contextlib.suppress(Exception):
                await stop()

    # -- shared browser ----------------------------------------------------------------

    async def _ensure_browser(self) -> Browser:
        if self._browser is None or not self._browser.is_connected():
            if self._stop_browser is not None:
                with contextlib.suppress(Exception):
                    await self._stop_browser()
            self._browser, self._stop_browser = await self._launcher()
            self.launches += 1
        return self._browser

    def _drop_if_browser_died(self) -> None:
        if self._browser is not None and not self._browser.is_connected():
            lost = len(self._sessions)
            self._sessions.clear()  # their contexts died with the browser
            if lost:
                log.warning("Chromium exited; dropped %d session(s)", lost)
