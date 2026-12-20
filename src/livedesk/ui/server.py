"""Local control UI: a minimal HTTP/1.1 server on stdlib asyncio, with SSE (D-030).

It runs as one more loop under the coordinator. **Security** (the UI can approve
actions and change modes, so it is guarded even though it is local):

* it binds to ``127.0.0.1`` only;
* the ``Host`` header must be ``127.0.0.1:<port>`` or ``localhost:<port>``, which
  defeats DNS rebinding;
* every API request needs the per-session random token. POSTs take it in the
  ``X-LiveDesk-Token`` header: a custom header cannot be sent cross-site without a
  CORS preflight, which this server never grants. SSE and the frame take it as a
  query parameter, because EventSource cannot set headers;
* the page itself needs the token too (``GET /?token=…``), and it does not embed the
  token. The page reads it from its own URL. Any local process can connect to
  loopback, so a page that embedded the token would hand it to anyone (defect C22).
  ``livedesk ui`` prints the tokenised URL; it is never logged. Responses carry
  ``Referrer-Policy: no-referrer``;
* request bodies are capped at 4 KiB, and headers at 8 KiB (431). There is one
  request per connection (``Connection: close``). A malformed request line or
  ``Content-Length`` gets 400 (C23).

Endpoints: ``GET /``; ``GET /api/state``; ``GET /api/events`` (SSE: ``event`` per
bus event, ``state`` every 0.5 s); ``GET /api/frame.jpg``; ``POST /api/instruct``,
``/api/approve``, ``/api/estop``, ``/api/reset``, ``/api/mode``, ``/api/stop``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets
from importlib import resources
from typing import Any
from urllib.parse import parse_qs, urlsplit

from livedesk.core.state import OperatingMode
from livedesk.perception.encode import encode_image
from livedesk.runtime import Runtime

log = logging.getLogger(__name__)
MAX_BODY = 4096
MAX_HEAD = 8192


class HttpError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


_REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
            405: "Method Not Allowed", 409: "Conflict", 413: "Payload Too Large",
            431: "Request Header Fields Too Large",
            500: "Internal Server Error"}  # fmt: skip


class UIServer:
    name = "ui"

    def __init__(self, rt: Runtime, *, port: int = 8770, token: str | None = None) -> None:
        self.rt = rt
        self.port = port
        self.token = token or secrets.token_urlsafe(18)
        self._server: asyncio.Server | None = None
        self.bound = asyncio.Event()
        self._page = resources.files("livedesk.ui").joinpath("page.html").read_bytes()
        self._csp = page_csp(self._page)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    @property
    def url(self) -> str:
        """The URL to open: it carries the session token. Print it; never log it."""
        return f"{self.base_url}?token={self.token}"

    async def run(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)
        sock = self._server.sockets[0]
        self.port = sock.getsockname()[1]
        self.bound.set()
        log.info("UI at %s (open the tokenised URL printed on start)", self.base_url)
        try:
            await self._server.serve_forever()
        finally:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()

    # -- HTTP --------------------------------------------------------------------------

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            method, target, headers, body = await asyncio.wait_for(self._read(reader), 5.0)
            await self._route(method, target, headers, body, writer)
        except HttpError as exc:
            await self._send(writer, exc.status, "text/plain", str(exc).encode())
        except (TimeoutError, ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception:
            log.exception("UI request failed")
            with contextlib.suppress(Exception):
                await self._send(writer, 500, "text/plain", b"internal error")
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

    async def _read(self, reader: asyncio.StreamReader) -> tuple[str, str, dict[str, str], bytes]:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except asyncio.LimitOverrunError as exc:  # over the stream limit (64 KiB)
            raise HttpError(431, "headers too large") from exc
        if len(head) > MAX_HEAD:
            raise HttpError(431, "headers too large")
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, _version = lines[0].split(" ", 2)
        except ValueError as exc:
            raise HttpError(400, "bad request line") from exc
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        raw_length = headers.get("content-length", "0") or "0"
        if not raw_length.isdigit() or len(raw_length) > 9:  # no sign, no junk, sane size
            raise HttpError(400, "bad Content-Length")
        length = int(raw_length)
        if length > MAX_BODY:
            raise HttpError(413, "body too large")
        body = await reader.readexactly(length) if length else b""
        return method, target, headers, body

    def _check_host(self, headers: dict[str, str]) -> None:
        if headers.get("host") not in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            raise HttpError(403, "bad host")

    def _check_token(self, presented: str | None) -> None:
        if not presented or not hmac.compare_digest(presented, self.token):
            raise HttpError(403, "missing or wrong token")

    async def _route(
        self,
        method: str,
        target: str,
        headers: dict[str, str],
        body: bytes,
        writer: asyncio.StreamWriter,
    ) -> None:
        self._check_host(headers)
        url = urlsplit(target)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        path = url.path
        if method == "GET":
            self._check_token(query.get("token") or headers.get("x-livedesk-token"))
            if path == "/":
                await self._send(writer, 200, "text/html; charset=utf-8", self._page,
                                 extra=f"Content-Security-Policy: {self._csp}\r\n")  # fmt: skip
            elif path == "/api/state":
                await self._json(writer, self.rt.snapshot())
            elif path == "/api/events":
                await self._sse(writer)
            elif path == "/api/frame.jpg":
                frame = self.rt.buffer.peek_latest()
                if frame is None:
                    raise HttpError(404, "no frame yet")
                enc = await asyncio.to_thread(encode_image, frame.image.image, max_side=960)
                await self._send(writer, 200, enc.media_type, enc.data)
            else:
                raise HttpError(404, "not found")
            return
        if method != "POST":
            raise HttpError(405, "method not allowed")
        self._check_token(headers.get("x-livedesk-token"))
        try:
            data: dict[str, Any] = json.loads(body or b"{}")
        except json.JSONDecodeError as exc:
            raise HttpError(400, "invalid JSON") from exc
        await self._json(writer, self._command(path, data))

    def _command(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        rt = self.rt
        match path:
            case "/api/instruct":
                text = str(data.get("text", "")).strip()
                if not text or len(text) > 500:
                    raise HttpError(400, "text must be 1-500 characters")
                rt.instruct(text)
            case "/api/approve":
                if not rt.approve(str(data.get("action_id", "")), bool(data.get("approved"))):
                    raise HttpError(409, "no such pending approval")
            case "/api/estop":
                rt.emergency_stop("ui button")
            case "/api/reset":
                rt.reset_emergency_stop()
            case "/api/mode":
                try:
                    rt.set_mode(OperatingMode(str(data.get("mode"))))
                except ValueError as exc:
                    raise HttpError(400, "unknown mode") from exc
            case "/api/stop":
                rt.stop("ui")
            case _:
                raise HttpError(404, "not found")
        return {"ok": True}

    async def _sse(self, writer: asyncio.StreamWriter) -> None:
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
            b"Cache-Control: no-store\r\nConnection: close\r\n\r\n"
        )
        sub = self.rt.bus.subscribe(maxsize=1000)

        async def states() -> None:
            while True:
                payload = json.dumps(self.rt.snapshot(), default=str)
                writer.write(f"event: state\ndata: {payload}\n\n".encode())
                await writer.drain()
                await asyncio.sleep(0.5)

        ticker = asyncio.create_task(states())
        try:
            while (ev := await sub.get()) is not None:
                writer.write(f"event: event\ndata: {json.dumps(ev.as_dict())}\n\n".encode())
                await writer.drain()
        finally:
            sub.close()
            ticker.cancel()
            await asyncio.gather(ticker, return_exceptions=True)

    async def _json(self, writer: asyncio.StreamWriter, obj: Any) -> None:
        await self._send(writer, 200, "application/json", json.dumps(obj, default=str).encode())

    async def _send(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        ctype: str,
        body: bytes,
        extra: str = "",
    ) -> None:
        head = (
            f"HTTP/1.1 {status} {_REASONS.get(status, 'Error')}\r\n"
            f"Content-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
            "Referrer-Policy: no-referrer\r\nX-Frame-Options: DENY\r\n"
            f"{extra}"
            "Connection: close\r\n\r\n"
        )
        writer.write(head.encode() + body)
        await writer.drain()


def page_csp(page: bytes) -> str:
    """A CSP that allows exactly the page's own inline <script> and <style> blocks.

    Hashes rather than ``'unsafe-inline'``: if text from a web page ever reached the
    DOM as markup, injected scripts and handlers still would not run.
    """
    html = page.decode()

    def hashes(tag: str) -> str:
        blocks = re.findall(rf"<{tag}>(.*?)</{tag}>", html, flags=re.S)
        if not blocks:
            raise ValueError(f"page has no <{tag}> block")
        return " ".join(
            "'sha256-" + base64.b64encode(hashlib.sha256(b.encode()).digest()).decode() + "'"
            for b in blocks
        )

    return (
        f"default-src 'none'; script-src {hashes('script')}; style-src {hashes('style')}; "
        "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    )
