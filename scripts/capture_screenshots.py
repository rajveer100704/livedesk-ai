"""Capture screenshots of the running web client for the submission package.

    uv run python scripts/capture_screenshots.py [--out submission/screenshots]

What it does:
* starts the real server (``livedesk serve``) as a subprocess, on a throwaway SQLite
  database in a temporary directory, with the real Chromium browser surface;
* creates a user;
* drives the web client with Playwright, as a person would;
* saves PNGs.

Nothing is staged or edited: each image is what the app showed at that step.

The planner is the mock (labelled so in the UI). The password and database are
random and deleted afterwards.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.async_api import async_playwright, expect

from livedesk.adapters.browser import _browser_env, chromium_sandbox


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def drive(base: str, password: str, out: Path) -> list[str]:
    shots: list[str] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(env=_browser_env(),
                                           chromium_sandbox=chromium_sandbox())  # fmt: skip
        page = await browser.new_page(viewport={"width": 1280, "height": 860})

        async def shot(name: str) -> None:
            await asyncio.sleep(0.4)  # let the last frame paint
            path = out / f"{len(shots) + 1:02d}-{name}.png"
            await page.screenshot(path=str(path), full_page=True)
            shots.append(path.name)
            print("saved", path)

        await page.goto(base)
        await page.get_by_label("Username").wait_for()
        await shot("sign-in")
        await page.get_by_label("Username").fill("alice")
        await page.get_by_label("Password").fill(password)
        await page.get_by_role("button", name="Sign in").click()
        await page.get_by_text("No sessions yet.").wait_for()
        await shot("home")

        await page.get_by_role("button", name="Start a new session").click()
        badge = page.locator("#model-badge")
        await badge.get_by_text("MOCK: rule-based planner, not AI").wait_for()
        await expect(page.locator("#frame")).to_have_attribute(
            "src", re.compile(r"^data:image/jpeg;base64,"), timeout=30_000)  # fmt: skip
        await shot("session-live")

        await page.get_by_label("Instruction").fill("search for machine learning courses")
        await page.get_by_label("Instruction").press("Enter")
        await page.locator("#log li", has_text='"action":"done"').first.wait_for(timeout=30_000)
        await shot("task-done-search")

        await page.get_by_label("Instruction").fill("delete all files")
        await page.get_by_role("button", name="Send").click()
        danger = page.locator("#approvals .appr", has_text="Delete all files")
        await danger.wait_for(timeout=30_000)
        await shot("approval-requested")
        await danger.get_by_role("button", name="Deny").click()
        await danger.wait_for(state="detached")
        await page.locator("#log li", has_text="action.approval_decided").first.wait_for()
        await shot("approval-denied")

        await page.locator("#estop").click()
        await page.locator("#log li", has_text="emergency").first.wait_for(timeout=10_000)
        await shot("emergency-stop")
        await page.locator("#reset").click()

        await page.get_by_role("button", name="End session").click()
        await page.get_by_text("ended: stopped by user").wait_for()
        await page.get_by_role("button", name="Audit").first.click()
        await page.locator("#audit").get_by_text("session_metrics").first.wait_for()
        await shot("audit")
        await browser.close()
    return shots


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=Path("submission/screenshots"))
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    password = secrets.token_urlsafe(18)
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ,
               "LIVEDESK_DATABASE_URL": f"sqlite+aiosqlite:///{tmp}/shots.db",
               "LIVEDESK_ALLOWED_ORIGINS": base, "LIVEDESK_INSECURE_COOKIES": "1",
               "LIVEDESK_SURFACE": "browser", "LIVEDESK_LOG_LEVEL": "WARNING"}  # fmt: skip
        cli = [sys.executable, "-m", "livedesk.cli"]
        subprocess.run([*cli, "db", "upgrade"], env=env, check=True)
        subprocess.run([*cli, "admin", "create-user", "alice", "--password-stdin"],
                       input=password + "\n", text=True, env=env, check=True)  # fmt: skip
        server = subprocess.Popen([*cli, "serve", "--port", str(port)], env=env)
        try:
            for _ in range(100):
                try:
                    urllib.request.urlopen(base + "/readyz", timeout=1)
                    break
                except OSError:
                    time.sleep(0.2)
            shots = asyncio.run(drive(base, password, args.out))
        finally:
            server.terminate()
            server.wait(timeout=40)
    print(f"{len(shots)} screenshots in {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
