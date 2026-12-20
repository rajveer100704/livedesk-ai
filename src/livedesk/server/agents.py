"""Agent sessions on the server: one Runtime per session, bound to its owner (D-038).

* **Ownership:** every lookup checks the owner. Another user's session id gets the
  same "no such session" error as a missing one.
* **Limits:** ``max_sessions_per_user`` and ``max_agent_sessions``. Over a limit,
  creation is refused; nothing is evicted.
* **Surface:** the synthetic sandbox GUI, or a browser context from the shared
  :class:`BrowserSessionManager`, so each user gets their own isolated context.
* **Model:** the server's configured model. Mock sessions are labelled
  ``mock (rule-based planner, not AI)`` in every response.
* **Audit:** the session's hash-chained audit records are written to the database
  every second, and once more when the session ends.
* **Lifetime:** a session ends when its user stops it, at
  ``agent_max_duration_s``, or at server shutdown. The end and its reason are
  recorded.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from livedesk.adapters.browser_sessions import BrowserSessionManager, SessionLimitError
from livedesk.core.state import OperatingMode
from livedesk.runtime import Runtime, RuntimeConfig
from livedesk.server.db import Store
from livedesk.server.settings import ServerSettings

log = logging.getLogger(__name__)

MOCK_LABEL = "mock (rule-based planner, not AI)"


class AgentNotFoundError(Exception):
    pass


class AgentLimitError(Exception):
    pass


@dataclass(eq=False)
class AgentSession:
    id: str
    owner: str
    runtime: Runtime
    surface: str
    model: str
    browser_session: str | None = None
    task: asyncio.Task[None] | None = None
    flushed: int = 0
    ended: asyncio.Event = field(default_factory=asyncio.Event)

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id, "surface": self.surface, "model": self.model,
            "model_kind": MOCK_LABEL if self.model == "mock" else "real model (billed)",
            "live": not self.ended.is_set(),
        }  # fmt: skip


class AgentManager:
    def __init__(
        self,
        settings: ServerSettings,
        store: Store,
        *,
        browsers: BrowserSessionManager | None = None,
        runtime_options: dict[str, Any] | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.browsers = browsers
        self._runtime_options = runtime_options or {}  # tests: clock, model
        self._sessions: dict[str, AgentSession] = {}
        self._lock = asyncio.Lock()

    def count(self, owner: str | None = None) -> int:
        return sum(1 for s in self._sessions.values() if owner is None or s.owner == owner)

    def get(self, owner: str, sid: str) -> AgentSession:
        s = self._sessions.get(sid)
        if s is None or s.owner != owner:
            raise AgentNotFoundError("no such session")
        return s

    def live_for(self, owner: str) -> list[AgentSession]:
        return [s for s in self._sessions.values() if s.owner == owner]

    async def create(self, owner: str) -> AgentSession:
        st = self.settings
        async with self._lock:
            if self.count(owner) >= st.max_sessions_per_user:
                raise AgentLimitError(
                    f"at most {st.max_sessions_per_user} live session(s) per user"
                )
            if self.count() >= st.max_agent_sessions:
                raise AgentLimitError("the server is at its session limit; try again later")
            sid = str(uuid.uuid4())
            surface: Any = None
            bsid: str | None = None
            if st.surface == "browser":
                if self.browsers is None:
                    raise RuntimeError("browser surface configured without a session manager")
                try:
                    bs = await self.browsers.create(owner)
                except SessionLimitError as exc:
                    raise AgentLimitError(str(exc)) from exc
                surface, bsid = bs.surface, bs.session_id
            budget = None
            if st.model == "anthropic":
                from livedesk.inference.usage import BudgetConfig

                budget = BudgetConfig.from_env()
            cfg = RuntimeConfig(
                surface=st.surface, model=st.model, mode=OperatingMode.CONTROLLED_AUTONOMOUS,
                approval_timeout_s=120.0, model_budget=budget,
            )  # fmt: skip
            rt = Runtime(cfg, surface=surface, **self._runtime_options)
            try:
                await rt.build()
                await self.store.create_agent_session(sid, owner, st.surface, st.model)
            except BaseException:
                await self._release_browser(owner, bsid)
                raise
            session = AgentSession(sid, owner, rt, st.surface, st.model, bsid)
            self._sessions[sid] = session
            session.task = asyncio.create_task(self._run(session), name=f"agent:{sid[:8]}")
            return session

    async def _run(self, s: AgentSession) -> None:
        reason = "unknown"
        flusher = asyncio.create_task(self._flush_loop(s))
        try:
            outcome = await s.runtime.run(max_duration_s=self.settings.agent_max_duration_s)
            reason = outcome.stop_reason
        except asyncio.CancelledError:
            reason = "server shutdown"
            raise
        except Exception as exc:
            reason = f"crashed: {type(exc).__name__}"
            log.exception("agent session %s crashed", s.id[:8])
        finally:
            flusher.cancel()
            await asyncio.gather(flusher, return_exceptions=True)
            with contextlib.suppress(Exception):
                await self._flush(s)
                await self.store.end_agent_session(s.id, reason)
            await self._release_browser(s.owner, s.browser_session)
            self._sessions.pop(s.id, None)
            s.ended.set()

    async def _flush(self, s: AgentSession) -> None:
        records = s.runtime.audit.records[s.flushed :]
        if records:
            await self.store.append_audit(s.id, list(records))
            s.flushed += len(records)

    async def _flush_loop(self, s: AgentSession) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                await self._flush(s)
            except Exception as exc:  # the database is briefly unavailable: retry
                log.warning("audit flush for %s failed: %r", s.id[:8], exc)

    async def _release_browser(self, owner: str, bsid: str | None) -> None:
        if bsid is not None and self.browsers is not None:
            with contextlib.suppress(Exception):
                await self.browsers.close(owner, bsid)

    async def stop(self, owner: str, sid: str, reason: str = "stopped by user") -> None:
        s = self.get(owner, sid)
        s.runtime.stop(reason)
        await s.ended.wait()

    async def shutdown(self) -> None:
        for s in list(self._sessions.values()):
            s.runtime.stop("server shutdown")
        tasks = [s.task for s in list(self._sessions.values()) if s.task is not None]
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=10)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
