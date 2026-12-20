"""FastAPI control plane (D-038). Run: ``livedesk serve`` (extra ``server``).

Routes, all under ``/api/v1`` except the health checks:

==========================================  =============================================
``GET  /healthz``                           liveness (no dependencies)
``GET  /readyz``                            readiness (database reachable)
``POST /api/v1/auth/login``                 username and password → session cookie
``POST /api/v1/auth/logout``                ends the session
``GET  /api/v1/me``                         the signed-in user
``POST /api/v1/sessions``                   start an agent session (201; 429 at a limit)
``GET  /api/v1/sessions``                   your sessions (live and past)
``GET  /api/v1/sessions/{id}/state``        live state snapshot
``GET  /api/v1/sessions/{id}/audit``        audit records
``DELETE /api/v1/sessions/{id}``            stop a live session
``WS   /api/v1/sessions/{id}/ws``           protocol ``livedesk.v1`` (server/protocol.py)
==========================================  =============================================

**Request checks**, in this order:
* *Origin:* every state-changing request and every WebSocket upgrade must carry an
  ``Origin`` in ``allowed_origins``. This is the CSRF defence, together with
  ``SameSite=Strict`` cookies.
* *Content type:* POST bodies must be ``application/json``, which a cross-site form
  cannot send.
* *Authentication:* the session cookie.
* *Ownership:* every session route checks it.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from importlib import resources
from typing import Any

import anyio
import anyio.abc
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.websockets import WebSocketDisconnect, WebSocketState

from livedesk.core.state import OperatingMode
from livedesk.perception.encode import encode_image
from livedesk.server import protocol as P
from livedesk.server.agents import AgentLimitError, AgentManager, AgentNotFoundError, AgentSession
from livedesk.server.auth import (
    DUMMY_HASH,
    LoginThrottle,
    new_token,
    token_hash,
    verify_password,
)
from livedesk.server.db import Store, User
from livedesk.server.settings import ServerSettings

log = logging.getLogger(__name__)

COOKIE = "livedesk_session"
CSP = (
    "default-src 'self'; img-src 'self' data:; connect-src 'self'; style-src 'self'; "
    "script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


def create_app(
    settings: ServerSettings | None = None,
    *,
    store: Store | None = None,
    agents: AgentManager | None = None,
    browsers: Any = None,
) -> FastAPI:
    st = settings or ServerSettings()
    db = store or Store.from_url(st.database_url)
    throttle = LoginThrottle(st.login_max_failures, st.login_window_s)
    if browsers is None and st.surface == "browser":
        from livedesk.adapters.browser_sessions import BrowserSessionManager, SessionLimits
        from livedesk.core.clock import MonotonicClock

        browsers = BrowserSessionManager(MonotonicClock(), SessionLimits(
            max_sessions=st.max_agent_sessions,
            max_per_owner=st.max_sessions_per_user))  # fmt: skip
    mgr = agents or AgentManager(st, db, browsers=browsers)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        orphaned = await db.end_orphaned_agent_sessions()
        if orphaned:
            log.warning("marked %d agent session(s) left open by a previous run as ended", orphaned)
        background = [asyncio.create_task(_purge_loop(db))]
        if browsers is not None:
            background.append(asyncio.create_task(browsers.run()))
        try:
            yield
        finally:
            for t in background:
                t.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            await mgr.shutdown()
            if browsers is not None:
                await browsers.shutdown()
            await db.close()

    app = FastAPI(title="LiveDesk AI", version="0.2.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url="/api/v1/openapi.json")  # fmt: skip
    app.state.settings, app.state.store, app.state.agents = st, db, mgr

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        h = response.headers
        h["Content-Security-Policy"] = CSP
        h["X-Content-Type-Options"] = "nosniff"
        h["X-Frame-Options"] = "DENY"
        h["Referrer-Policy"] = "no-referrer"
        h["Cross-Origin-Opener-Policy"] = "same-origin"
        if request.url.path.startswith("/api/"):
            h["Cache-Control"] = "no-store"
        if not st.insecure_cookies:
            h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    # -- dependencies --------------------------------------------------------------------

    def check_origin(request: Request) -> None:
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return
        origin = (request.headers.get("origin") or "").rstrip("/")
        if origin not in st.allowed_origins:
            raise HTTPException(403, "origin not allowed")
        if request.method == "POST":
            ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype != "application/json":
                raise HTTPException(415, "content type must be application/json")

    async def user_from_cookie(token: str | None) -> User | None:
        if not token or len(token) > 128:
            return None
        return await db.resolve_auth_session(token_hash(token), st.session_idle_s)

    async def current_user(request: Request) -> User:
        user = await user_from_cookie(request.cookies.get(COOKIE))
        if user is None:
            raise HTTPException(401, "sign in required")
        return user

    def session_for(user: User, sid: str) -> AgentSession:
        try:
            return mgr.get(user.id, sid)
        except AgentNotFoundError as exc:
            raise HTTPException(404, "no such session") from exc

    guard = [Depends(check_origin)]

    # -- web client (static ES modules, same origin; D-039) ----------------------------------

    static_dir = resources.files("livedesk.server") / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(str(static_dir / "index.html"), media_type="text/html")

    # -- health ----------------------------------------------------------------------------

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        try:
            await asyncio.wait_for(db.ping(), timeout=2)
        except Exception:
            return JSONResponse({"status": "database unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    # -- auth ------------------------------------------------------------------------------

    @app.post("/api/v1/auth/login", dependencies=guard)
    async def login(body: LoginBody, request: Request, response: Response) -> dict[str, str]:
        client = request.client.host if request.client else "?"
        keys = (f"user:{body.username.lower()}", f"addr:{client}")
        if throttle.blocked(*keys):
            raise HTTPException(429, "too many failed sign-ins; try again later")
        user = await db.user_by_name(body.username)
        stored = user.password_hash if user is not None else DUMMY_HASH
        ok = await asyncio.to_thread(verify_password, body.password, stored)
        if user is None or user.disabled or not ok:
            throttle.fail(*keys)
            raise HTTPException(401, "wrong username or password")
        throttle.succeed(*keys)
        token = new_token()
        await db.create_auth_session(token_hash(token), user.id, st.session_ttl_s)
        response.set_cookie(
            COOKIE, token, max_age=st.session_ttl_s, httponly=True,
            secure=not st.insecure_cookies, samesite="strict", path="/",
        )  # fmt: skip
        return {"username": user.username}

    @app.post("/api/v1/auth/logout", dependencies=guard)
    async def logout(request: Request, response: Response) -> dict[str, bool]:
        token = request.cookies.get(COOKIE)
        if token:
            await db.delete_auth_session(token_hash(token))
        response.delete_cookie(COOKIE, path="/", secure=not st.insecure_cookies,
                               httponly=True, samesite="strict")  # fmt: skip
        return {"ok": True}

    @app.get("/api/v1/me")
    async def me(user: User = Depends(current_user)) -> dict[str, str]:  # noqa: B008
        return {"username": user.username}

    # -- agent sessions ----------------------------------------------------------------------

    @app.post("/api/v1/sessions", status_code=201, dependencies=guard)
    async def create_session(user: User = Depends(current_user)) -> dict[str, Any]:  # noqa: B008
        try:
            s = await mgr.create(user.id)
        except AgentLimitError as exc:
            raise HTTPException(429, str(exc)) from exc
        return s.describe()

    @app.get("/api/v1/sessions")
    async def list_sessions(user: User = Depends(current_user)) -> dict[str, Any]:  # noqa: B008
        live = {s.id for s in mgr.live_for(user.id)}
        rows = await db.agent_sessions_for(user.id)
        return {"sessions": [{
            "id": r.id, "surface": r.surface, "model": r.model, "live": r.id in live,
            "created_at": r.created_at.isoformat(),
            "ended_at": r.ended_at.isoformat() if r.ended_at else None,
            "end_reason": r.end_reason} for r in rows]}  # fmt: skip

    @app.get("/api/v1/sessions/{sid}/state")
    async def session_state(sid: str, user: User = Depends(current_user)) -> dict[str, Any]:  # noqa: B008
        s = session_for(user, sid)
        return {**s.describe(), "state": s.runtime.snapshot()}

    @app.get("/api/v1/sessions/{sid}/audit")
    async def session_audit(sid: str, user: User = Depends(current_user)) -> dict[str, Any]:  # noqa: B008
        if not await db.owns_agent_session(sid, user.id):
            raise HTTPException(404, "no such session")
        return {"records": await db.audit_for(sid, user.id)}

    @app.delete("/api/v1/sessions/{sid}", dependencies=guard)
    async def stop_session(sid: str, user: User = Depends(current_user)) -> dict[str, bool]:  # noqa: B008
        session_for(user, sid)
        await mgr.stop(user.id, sid)
        return {"ok": True}

    # -- WebSocket ---------------------------------------------------------------------------

    @app.websocket("/api/v1/sessions/{sid}/ws")
    async def session_ws(ws: WebSocket, sid: str) -> None:
        if (ws.headers.get("origin") or "").rstrip("/") not in st.allowed_origins:
            await ws.close(code=4403)
            return
        user = await user_from_cookie(ws.cookies.get(COOKIE))
        if user is None:
            await ws.close(code=P.CLOSE_UNAUTHORISED)
            return
        try:
            session = mgr.get(user.id, sid)
        except AgentNotFoundError:
            await ws.close(code=4404)
            return
        await ws.accept()
        await _serve_ws(ws, session)

    return app


async def _purge_loop(db: Store) -> None:
    while True:
        await asyncio.sleep(600)
        with contextlib.suppress(Exception):
            await db.purge_expired_auth_sessions()


async def _serve_ws(ws: WebSocket, s: AgentSession) -> None:
    rt = s.runtime
    lock = asyncio.Lock()
    fps = 0.0

    async def send(obj: dict[str, Any]) -> None:
        async with lock:
            await ws.send_json(obj)

    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=P.HELLO_TIMEOUT_S)
        hello = P.parse_client(raw)
    except (TimeoutError, ValueError, WebSocketDisconnect):
        await _close(ws, P.CLOSE_NO_HELLO)
        return
    if not isinstance(hello, P.Hello):
        await _close(ws, P.CLOSE_NO_HELLO)
        return
    if hello.protocol != P.PROTOCOL:
        await _close(ws, P.CLOSE_BAD_PROTOCOL)
        return
    await send({"type": "welcome", "protocol": P.PROTOCOL, "session": s.describe()})
    sub = rt.bus.subscribe(maxsize=512)

    async def events() -> None:
        reported = 0
        while (ev := await sub.get()) is not None:
            if sub.dropped > reported:
                await send({"type": "gap", "dropped": sub.dropped - reported})
                reported = sub.dropped
            await send({"type": "event", "event": ev.as_dict()})

    async def states() -> None:
        while True:
            await send({"type": "state", "state": rt.snapshot()})
            await asyncio.sleep(0.5)

    async def frames() -> None:
        last = -1
        while True:
            if fps <= 0:
                await asyncio.sleep(0.25)
                continue
            frame = rt.buffer.peek_latest()
            if frame is not None and frame.frame_id != last:
                enc = await asyncio.to_thread(encode_image, frame.image.image, max_side=960)
                await send({"type": "frame", "frame_id": frame.frame_id,
                            "media_type": enc.media_type,
                            "data": base64.b64encode(enc.data).decode()})  # fmt: skip
                last = frame.frame_id
            await asyncio.sleep(1 / fps)

    async def receive() -> None:
        nonlocal fps
        invalid = 0
        while True:
            raw = await ws.receive_text()
            try:
                msg = P.parse_client(raw)
                reply = _apply(rt, msg)
                if isinstance(msg, P.Frames):
                    fps = msg.fps
                if reply is not None:
                    await send(reply)
            except (ValueError, LookupError) as exc:
                invalid += 1
                await send({"type": "error", "message": str(exc)[:300]})
                if invalid > P.MAX_INVALID:
                    await _close(ws, P.CLOSE_TOO_MANY_ERRORS)
                    return

    # Structured concurrency: when any part finishes (client gone, session ended,
    # protocol error), the others are cancelled and awaited inside this block.
    # An anyio task group composes with the server's own cancel scopes, so a cancel
    # arriving mid-cleanup is never leaked as a bare CancelledError (seen in CI with
    # raw asyncio tasks).
    async def part(fn: Callable[[], Awaitable[Any]], tg: anyio.abc.TaskGroup) -> None:
        try:
            await fn()
        except Exception as exc:  # the socket closed under a send, or the client left
            log.debug("websocket %s: %s ended: %r", s.id[:8], fn.__name__, exc)
        finally:
            tg.cancel_scope.cancel()

    try:
        async with anyio.create_task_group() as tg:
            for fn in (events, states, frames, receive, s.ended.wait):
                tg.start_soon(part, fn, tg)
    finally:
        sub.close()
    if s.ended.is_set():
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "closed", "reason": "session ended"})
        await _close(ws, P.CLOSE_SESSION_ENDED)


def _apply(rt: Any, msg: P.ClientMessage) -> dict[str, Any] | None:
    match msg:
        case P.Instruct(text=text):
            rt.instruct(text.strip())
        case P.Approve(action_id=aid, approved=approved):
            if not rt.approve(aid, approved):
                raise LookupError("no such pending approval")
        case P.EStop():
            rt.emergency_stop("web client")
        case P.Reset():
            rt.reset_emergency_stop()
        case P.Mode(mode=mode):
            try:
                rt.set_mode(OperatingMode(mode))
            except ValueError as exc:
                raise ValueError("unknown mode") from exc
        case P.Stop():
            rt.stop("stopped by user")
        case P.Ping(nonce=nonce):
            return {"type": "pong", "nonce": nonce}
        case P.Hello():
            raise ValueError("already greeted")
        case P.Frames():
            return None
    return {"type": "ack", "for": msg.type}


async def _close(ws: WebSocket, code: int) -> None:
    if ws.application_state != WebSocketState.DISCONNECTED:
        with contextlib.suppress(Exception):
            await ws.close(code=code)
