"""Real Chromium: sessions on one shared browser are isolated from each other."""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("playwright", reason="optional 'browser' extra not installed")

from livedesk.adapters.browser import PlaywrightSurface
from livedesk.adapters.browser_sessions import (
    BrowserSessionManager,
    SessionLimits,
)
from livedesk.core.clock import MonotonicClock

pytestmark = pytest.mark.browser


def page(surface: Any) -> Any:
    assert isinstance(surface, PlaywrightSurface)
    return surface._need_page()


@pytest.mark.asyncio
async def test_two_sessions_share_chromium_but_not_cookies_storage_or_navigation() -> None:
    mgr = BrowserSessionManager(MonotonicClock(), SessionLimits(max_per_owner=1))
    try:
        a = await mgr.create("alice")
        b = await mgr.create("bob")
        assert mgr.launches == 1  # one Chromium process
        pa, pb = page(a.surface), page(b.surface)
        await pa.evaluate(
            "() => { document.cookie = 'secret=alice; path=/';"
            " localStorage.setItem('token', 'alice-token'); }"
        )
        assert "secret=alice" in await pa.evaluate("() => document.cookie")
        assert await pb.evaluate("() => document.cookie") == ""
        assert await pb.evaluate("() => localStorage.getItem('token')") is None
        await a.surface.navigate("http://sandbox.livedesk.test/calendar.html")  # type: ignore[attr-defined]
        assert "calendar" in pa.url and "calendar" not in pb.url
        # closing alice's session leaves bob's page working
        await mgr.close("alice", a.session_id)
        assert await pb.evaluate("() => 1 + 1") == 2
    finally:
        await mgr.shutdown()
