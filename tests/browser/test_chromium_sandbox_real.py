"""The real Chromium LiveDesk launches runs with its sandbox (no --no-sandbox)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("playwright", reason="optional 'browser' extra not installed")

from livedesk.adapters.browser_sessions import launch_chromium

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(sys.platform != "linux", reason="reads /proc"),
]


def chromium_cmdlines() -> list[list[str]]:
    out = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            args = (proc / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        argv = [a.decode(errors="replace") for a in args if a]
        if argv and "playwright_chromiumdev_profile" in " ".join(argv):
            out.append(argv)
    return out


@pytest.mark.asyncio
async def test_launched_chromium_has_its_sandbox_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LIVEDESK_CHROMIUM_SANDBOX", raising=False)
    launched, stop = await launch_chromium()
    browser: Any = launched
    try:
        page = await browser.new_page()
        await page.goto("data:text/html,<p>sandboxed</p>")
        cmdlines = chromium_cmdlines()
        assert cmdlines, "no Chromium process found"
        assert not any("--no-sandbox" in argv for argv in cmdlines), cmdlines[0]
    finally:
        await browser.close()
        await stop()
