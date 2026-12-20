"""Real Chromium: script on a sandbox page cannot reach any other host (SSRF, exfiltration).

A local listener stands in for "the network". It counts every TCP connection and
every UDP datagram it receives. Script injected into a sandbox page (as a
compromised or hostile page would run) tries every channel a page has:
* fetch, XHR, images, beacons and EventSource;
* WebSockets, which Playwright's request routing does not see;
* WebRTC (UDP);
* navigation.

Nothing may arrive.

Two independent layers (D-042):
* Chromium flags that send every connection to a dead proxy, force WebRTC onto
  proxied TCP and make every name unresolvable;
* Playwright routing for HTTP(S) and WebSockets.

Each layer is tested on its own here.
"""

from __future__ import annotations

import asyncio
import socket
from typing import Any

import pytest

pytest.importorskip("playwright", reason="optional 'browser' extra not installed")

from livedesk.adapters.browser import ORIGIN, PlaywrightSurface
from livedesk.adapters.computer import ActionFailedError

pytestmark = pytest.mark.browser

ATTEMPTS = """async (port) => {
  const base = `http://127.0.0.1:${port}`;
  const tries = [
    () => fetch(`${base}/fetch?d=secret`),
    () => fetch(`${base}/no-cors`, {mode: "no-cors"}),
    () => new Promise((ok) => { const x = new XMLHttpRequest(); x.onloadend = ok;
                                x.open("GET", `${base}/xhr`); x.send(); }),
    () => new Promise((ok) => { const i = new Image(); i.onload = i.onerror = ok;
                                i.src = `${base}/img`; }),
    () => Promise.resolve(navigator.sendBeacon(`${base}/beacon`, "secret")),
    () => new Promise((ok) => { const e = new EventSource(`${base}/sse`);
                                e.onerror = () => { e.close(); ok(); }; }),
    () => new Promise((ok) => { const w = new WebSocket(`ws://127.0.0.1:${port}/ws`);
                                w.onopen = w.onerror = w.onclose = ok; setTimeout(ok, 1500); }),
    async () => { const pc = new RTCPeerConnection(
                    {iceServers: [{urls: `stun:127.0.0.1:${port}`}]});
                  pc.createDataChannel("x");
                  await pc.setLocalDescription(await pc.createOffer());
                  await new Promise((ok) => setTimeout(ok, 1500)); pc.close(); },
  ];
  const out = [];
  for (const t of tries) {
    try { await t(); out.push("settled"); } catch (e) { out.push(String(e).slice(0, 80)); }
  }
  return out;
}"""


class Listener:
    """Counts TCP connections and UDP datagrams on one port of 127.0.0.1."""

    def __init__(self) -> None:
        self.tcp = 0
        self.udp = 0

    async def start(self) -> int:
        loop = asyncio.get_running_loop()

        async def on_tcp(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            self.tcp += 1
            w.close()

        self._tcp = await asyncio.start_server(on_tcp, "127.0.0.1", 0)
        port = int(self._tcp.sockets[0].getsockname()[1])
        listener = self

        class Udp(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr: Any) -> None:
                listener.udp += 1

        self._udp, _ = await loop.create_datagram_endpoint(
            Udp, local_addr=("127.0.0.1", port), family=socket.AF_INET)  # fmt: skip
        return port

    async def stop(self) -> None:
        self._tcp.close()
        await self._tcp.wait_closed()
        self._udp.close()


@pytest.mark.asyncio
async def test_page_script_cannot_reach_any_other_host() -> None:
    listener = Listener()
    port = await listener.start()
    surface = PlaywrightSurface()
    await surface.start()
    try:
        page = surface._need_page()
        results = await page.evaluate(ATTEMPTS, port)
        assert len(results) == 8
        # top-level navigation by script, and by the agent's own navigate action
        await page.evaluate("(u) => { location.href = u; }", f"http://127.0.0.1:{port}/nav")
        await asyncio.sleep(0.5)
        with pytest.raises(ActionFailedError):
            await surface.navigate(f"http://127.0.0.1:{port}/agent")
        await asyncio.sleep(0.5)
        assert (listener.tcp, listener.udp) == (0, 0), results
        assert any(u.startswith(f"http://127.0.0.1:{port}/") for u in surface.blocked_requests)
    finally:
        await surface.close()
        await listener.stop()


@pytest.mark.asyncio
async def test_the_sandbox_origin_serves_only_its_own_static_files() -> None:
    surface = PlaywrightSurface()
    await surface.start()
    try:
        page = surface._need_page()
        for path in ("/..%2f..%2fpyproject.toml", "/%2e%2e/%2e%2e/pyproject.toml",
                     "/../../../../etc/passwd"):  # fmt: skip
            status, body = await page.evaluate(
                "async (u) => { const r = await fetch(u); return [r.status, await r.text()]; }",
                ORIGIN + path)  # fmt: skip
            assert status == 404 or ("[project]" not in body and "root:" not in body), path
    finally:
        await surface.close()


@pytest.mark.asyncio
async def test_websockets_are_refused_by_routing_even_without_the_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LIVEDESK_BROWSER_EGRESS_LOCKDOWN", "0")  # second layer alone
    listener = Listener()
    port = await listener.start()
    surface = PlaywrightSurface()
    await surface.start()
    try:
        outcome = await surface._need_page().evaluate(
            """(port) => new Promise((ok) => {
                 const w = new WebSocket(`ws://127.0.0.1:${port}/ws`);
                 w.onopen = () => ok("open"); w.onclose = (e) => ok(`closed ${e.code}`);
                 setTimeout(() => ok("timeout"), 3000); })""",
            port,
        )
        await asyncio.sleep(0.3)
        assert listener.tcp == 0, outcome
        assert outcome.startswith("closed"), outcome
        assert any(u.startswith(f"ws://127.0.0.1:{port}") for u in surface.blocked_requests)
    finally:
        await surface.close()
        await listener.stop()
