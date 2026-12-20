"""Sandboxed Chromium surface via Playwright (optional extra ``browser``, D-003, D-028).

One adapter implements both contracts, screen capture and computer actions, on one
page of a headless Chromium.

**Sandbox:** the pages in ``livedesk/sandbox/static`` are served from the private
origin ``http://sandbox.livedesk.test`` by request interception. No server or port
is opened. **Every request to any other origin is aborted** at the network layer.
That is defence in depth behind the risk classifier's URL allowlist: even a
script-initiated navigation cannot leave the sandbox. Downloads are refused, and
the browser context is fresh per adapter (no cookies, no profile).

**Coordinates:** actions and element boxes are viewport CSS pixels.
``Capture.device_scale`` is the screenshot-pixels per CSS pixel ratio (1.0 here:
``device_scale_factor=1``).

**Element snapshot:** each capture also returns the visible elements that carry an
``id`` (role, label, bbox, state), in paint order. This is the accessibility-tree
style context a model receives with the screenshot. The executor never trusts it:
it hit-tests the live page with ``document.elementFromPoint``.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
from importlib import resources
from pathlib import Path
from typing import Any

from PIL import Image

from livedesk.adapters.computer import ActionFailedError, ElementInfo
from livedesk.adapters.screen.base import Capture, CaptureError
from livedesk.core.frames import SurfaceIdentity
from livedesk.core.geometry import Rect

log = logging.getLogger(__name__)

ORIGIN = "http://sandbox.livedesk.test"
START_URL = f"{ORIGIN}/search.html"

_DESCRIBE_JS = """
(el) => {
  if (!el) return null;
  const r = el.getBoundingClientRect();
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute("type") || "").toLowerCase();
  let role = el.getAttribute("role") || "";
  if (!role) {
    const isButtonInput = tag === "input" && ["submit", "button"].includes(type);
    if (tag === "button" || isButtonInput) role = "button";
    else if (tag === "a") role = "link";
    else if (tag === "input" && type === "password") role = "password";
    else if (tag === "input" || tag === "textarea") role = "textbox";
    else if (/^h[1-6]$/.test(tag)) role = "heading";
    else role = "text";
  }
  const editable = tag === "input" || tag === "textarea" || el.isContentEditable;
  const label = (el.getAttribute("aria-label") || (editable ? (el.placeholder || "") : "")
                 || el.innerText || el.value || "").trim().slice(0, 120);
  const form = el.closest("form");
  const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
  const style = getComputedStyle(el);
  return {
    id: el.id, role, label,
    x: r.x, y: r.y, w: r.width, h: r.height,
    enabled: !el.disabled,
    visible: r.width > 0 && r.height > 0
             && style.visibility !== "hidden" && style.display !== "none",
    editable,
    sensitive: type === "password" || ac.startsWith("cc-"),
    href: tag === "a" ? el.href : null,
    in_form: !!form,
    form_action: form ? (form.dataset.action || form.getAttribute("action")) : null,
  };
}
"""
_SNAPSHOT_JS = (
    "(describe) => { const d = eval(describe);"
    " return Array.from(document.querySelectorAll('[id]')).map(d)"
    ".filter(e => e && e.visible && e.y < innerHeight && e.y + e.h > 0); }"
)
_AT_JS = (
    "([describe, x, y]) => { const d = eval(describe);"
    " const el = document.elementFromPoint(x, y); return d(el && el.closest('[id]')); }"
)
_FOCUS_JS = (
    "(describe) => { const d = eval(describe); const el = document.activeElement;"
    " return (el && el !== document.body) ? d(el) : null; }"
)
_QUERY_JS = (
    "([describe, sel]) => { const d = eval(describe);"
    " return Array.from(document.querySelectorAll(sel)).map(d).filter(e => e && e.visible); }"
)


def _info(d: dict[str, Any] | None) -> ElementInfo | None:
    if not d:
        return None
    return ElementInfo(
        element_id=d["id"],
        role=d["role"],
        label=d["label"],
        bbox=Rect(round(d["x"]), round(d["y"]), max(1, round(d["w"])), max(1, round(d["h"]))),
        enabled=bool(d["enabled"]),
        visible=bool(d["visible"]),
        editable=bool(d["editable"]),
        sensitive_input=bool(d["sensitive"]),
        href=d["href"],
        in_form=bool(d["in_form"]),
        form_action=d["form_action"],
    )


def _decode_rgb(raw: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(raw))
    image.load()
    return image if image.mode == "RGB" else image.convert("RGB")


def chromium_sandbox() -> bool:
    """Chromium's own renderer sandbox: on unless LIVEDESK_CHROMIUM_SANDBOX=0.

    Playwright turns it off by default. LiveDesk turns it on (v0.2, docs/SECURITY.md)
    because the browser loads untrusted pages. It needs unprivileged user
    namespaces. Where those are blocked, launching fails with a clear error and
    never falls back silently: switching the sandbox off is an explicit choice.
    """
    v = os.environ.get("LIVEDESK_CHROMIUM_SANDBOX", "1").strip().lower()
    return v not in {"0", "false", "no", "off"}


def sandbox_hint(exc: BaseException, sandbox: bool) -> str:
    first = (str(exc).splitlines() or [""])[0][:300]
    if not sandbox:
        return first
    return (
        f"{first}. Chromium's sandbox is enabled and needs unprivileged user namespaces: "
        "allow them, or set LIVEDESK_CHROMIUM_SANDBOX=0 to run without it (weaker "
        "isolation; see docs/DEPLOYMENT.md)"
    )


# Network lockdown inside Chromium's network service (D-042). Request routing
# (``_route``) only sees HTTP(S) requests. These flags also stop what routing does not
# see. Pages never need the network: the sandbox origin is fulfilled by routing
# before any connection.
EGRESS_ARGS = (
    # every connection goes to a proxy that cannot exist: port 1 is privileged, so
    # no unprivileged process can listen there ...
    "--proxy-server=socks5://127.0.0.1:1",
    # ... including loopback, which Chromium bypasses by default
    "--proxy-bypass-list=<-loopback>",
    # WebRTC may use only proxied TCP, which then fails: no UDP to any host
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    # no host name resolves (DNS cannot carry data out); no prefetching
    "--host-resolver-rules=MAP * ~NOTFOUND",
    "--dns-prefetch-disable",
    "--disable-background-networking",
)


def browser_egress_args() -> list[str]:
    """Chromium flags that close the network to page script: on unless
    LIVEDESK_BROWSER_EGRESS_LOCKDOWN=0 (an explicit, weaker choice)."""
    v = os.environ.get("LIVEDESK_BROWSER_EGRESS_LOCKDOWN", "1").strip().lower()
    return [] if v in {"0", "false", "no", "off"} else list(EGRESS_ARGS)


def _browser_env() -> dict[str, str] | None:
    """Add project-local Chromium libraries (scripts/setup_browser.sh) if present."""
    libs = os.environ.get("LIVEDESK_BROWSER_LIBS")
    if not libs:
        guess = Path(__file__).resolve().parents[3] / ".local-libs/root/usr/lib/x86_64-linux-gnu"
        libs = str(guess) if guess.is_dir() else ""
    if not libs:
        return None
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = libs + (
        ":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else ""
    )
    return env


class PlaywrightSurface:
    def __init__(
        self,
        *,
        start_url: str = START_URL,
        viewport: tuple[int, int] = (1280, 720),
        headless: bool = True,
        jpeg_quality: int = 80,
        surface_id: str = "browser-1",
        close_timeout_s: float = 2.0,
        browser: Any | None = None,
    ) -> None:
        """``browser``: a running Playwright ``Browser`` to share (BrowserSessionManager).
        The surface then owns only its own context, and ``close()`` closes only that."""
        self._start_url = start_url
        self._close_timeout_s = close_timeout_s
        self._viewport = viewport
        self._headless = headless
        self._quality = jpeg_quality
        self._surface_id = surface_id
        self._pw: Any = None
        self._browser: Any = None
        self._shared = browser
        self._context: Any = None
        self._page: Any = None
        self._nav = 0
        self._url = ""
        self.blocked_requests: list[str] = []
        static = resources.files("livedesk.sandbox") / "static"
        self._static = Path(str(static))

    # -- lifecycle -------------------------------------------------------------------

    async def start(self) -> None:
        if self._shared is not None:
            await self._open_context(self._shared)
            return
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise CaptureError(
                "the browser surface needs the 'browser' extra: scripts/setup_browser.sh"
            ) from exc
        self._pw = await async_playwright().start()
        sandbox = chromium_sandbox()
        try:
            self._browser = await self._pw.chromium.launch(
                headless=self._headless,
                env=_browser_env(),
                chromium_sandbox=sandbox,
                args=browser_egress_args(),
            )
        except Exception as exc:
            await self._pw.stop()
            raise CaptureError(
                f"cannot launch Chromium ({sandbox_hint(exc, sandbox)}); "
                "see scripts/setup_browser.sh"
            ) from exc
        await self._open_context(self._browser)

    async def _open_context(self, browser: Any) -> None:
        # A fresh context per surface: no cookies, storage, cache or permissions are
        # shared with any other surface, even on a shared Chromium process.
        ctx = await browser.new_context(
            viewport={"width": self._viewport[0], "height": self._viewport[1]},
            device_scale_factor=1,
            accept_downloads=False,
            service_workers="block",
        )
        self._context = ctx
        await ctx.route("**/*", self._route)
        # WebSockets bypass request routing: refuse every one without connecting
        await ctx.route_web_socket("**/*", self._route_ws)
        self._page = await ctx.new_page()
        self._page.on("framenavigated", self._on_nav)
        await self._page.goto(self._start_url)

    async def close(self) -> None:
        """Close Chromium within ``close_timeout_s``, then always stop the driver.

        Defect C21: ``browser.close()`` sometimes took over 5 s (4 of 256 benchmark
        trials). The coordinator's shutdown timeout then cancelled it before the
        Playwright driver was stopped, leaking the driver subprocess. Stopping the
        driver also terminates a browser that did not close in time.
        """
        if self._shared is not None:
            ctx, self._context, self._page = self._context, None, None
            if ctx is not None:
                try:
                    async with asyncio.timeout(self._close_timeout_s):
                        await ctx.close()
                except Exception as exc:  # timeout, or the shared browser is gone
                    log.warning("browser context close failed: %r", exc)
            return
        browser, pw = self._browser, self._pw
        self._browser = self._pw = self._page = self._context = None
        try:
            if browser is not None:
                try:
                    async with asyncio.timeout(self._close_timeout_s):
                        await browser.close()
                except TimeoutError:
                    log.warning(
                        "Chromium did not close in %.1f s; stopping the driver",
                        self._close_timeout_s,
                    )
                except Exception as exc:  # already gone (crash, driver exit)
                    log.warning("Chromium close failed: %r", exc)
        finally:
            if pw is not None:
                await pw.stop()

    async def _route_ws(self, ws: Any) -> None:
        self.blocked_requests.append(ws.url)
        await ws.close(code=1008, reason="blocked by the LiveDesk sandbox")

    async def _route(self, route: Any) -> None:
        url: str = route.request.url
        if not url.startswith(ORIGIN + "/"):
            self.blocked_requests.append(url)
            await route.abort("blockedbyclient")
            return
        rel = url[len(ORIGIN) + 1 :].split("?", 1)[0].split("#", 1)[0] or "search.html"
        path = (self._static / rel).resolve()
        if self._static.resolve() not in path.parents or not path.is_file():
            await route.fulfill(status=404, body="not found")
            return
        ctype = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}.get(
            path.suffix, "application/octet-stream"
        )
        await route.fulfill(status=200, body=path.read_bytes(), content_type=ctype)

    def _on_nav(self, frame: Any) -> None:
        if frame == self._page.main_frame:
            self._nav += 1
            self._url = frame.url

    def _need_page(self) -> Any:
        if self._page is None:
            raise CaptureError("browser surface not started")
        return self._page

    # -- ScreenCaptureAdapter --------------------------------------------------------

    def identity(self) -> SurfaceIdentity:
        return SurfaceIdentity("browser_page", f"{self._surface_id}/nav{self._nav}", self._url)

    def viewport(self) -> tuple[int, int]:
        return self._viewport

    async def capture(self) -> Capture:
        page = self._need_page()
        ident = self.identity()
        try:
            raw = await page.screenshot(type="jpeg", quality=self._quality, animations="disabled")
            elements = await page.evaluate(_SNAPSHOT_JS, _DESCRIBE_JS)
        except Exception as exc:
            raise CaptureError(f"browser capture failed: {exc}") from exc
        if self.identity() != ident:
            raise CaptureError("page navigated during capture")  # retried by observe loop
        # Decode off the event loop. The Phase 7 profile measured ~3 ms of decode plus
        # ~2 ms for a redundant RGB copy per capture on the loop thread.
        image = await asyncio.to_thread(_decode_rgb, raw)
        scale = image.width / self._viewport[0]
        infos = tuple(i for i in (_info(e) for e in elements) if i is not None)
        return Capture(image, ident, scale, infos)

    # -- ComputerActionAdapter -------------------------------------------------------

    async def element_at(self, x: float, y: float) -> ElementInfo | None:
        return _info(await self._need_page().evaluate(_AT_JS, [_DESCRIBE_JS, x, y]))

    async def query(self, selector: str) -> list[ElementInfo]:
        if selector.startswith("text="):
            label = selector[5:].strip("'\"")
            found = await self._need_page().evaluate(_QUERY_JS, [_DESCRIBE_JS, "[id]"])
            return [i for i in map(_info, found) if i is not None and i.label == label]
        found = await self._need_page().evaluate(_QUERY_JS, [_DESCRIBE_JS, selector])
        return [i for i in map(_info, found) if i is not None]

    async def focused(self) -> ElementInfo | None:
        return _info(await self._need_page().evaluate(_FOCUS_JS, _DESCRIBE_JS))

    async def _act(self, coro: Any) -> None:
        try:
            await coro
        except Exception as exc:
            raise ActionFailedError(str(exc)) from exc

    async def click(self, x: float, y: float) -> None:
        await self._act(self._need_page().mouse.click(x, y))

    async def type_text(self, text: str) -> None:
        await self._act(self._need_page().keyboard.type(text))

    async def press_key(self, key: str) -> None:
        await self._act(self._need_page().keyboard.press(key))

    async def scroll(self, dx: int, dy: int) -> None:
        await self._act(self._need_page().mouse.wheel(dx, dy))

    async def navigate(self, url: str) -> None:
        if not url.startswith(ORIGIN + "/"):
            raise ActionFailedError(f"navigation outside the sandbox refused: {url}")
        await self._act(self._need_page().goto(url))

    # -- test hooks ------------------------------------------------------------------

    async def open_modal(self, label: str = "Accept cookies") -> None:
        await self._need_page().evaluate("(l) => window.__openModal(l)", label)

    async def page_flag(self, name: str) -> str | None:
        value: str | None = await self._need_page().evaluate(
            "(n) => document.body.dataset[n] || null", name
        )
        return value
