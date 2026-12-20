"""Runtime coordinator: supervision, stop signals and ordered shutdown (task 1.7).

The coordinator runs the session's loops (observe, listen, infer, execute, plus
auxiliary loops such as the UI) as explicitly supervised tasks. It deliberately does
not use ``asyncio.TaskGroup`` for them (D-022): a TaskGroup's exit waits for every
child, so one loop that ignores cancellation would hang shutdown forever and make
the shutdown timeout unenforceable. Here such a loop is reported and abandoned.
Inside each loop, child work (inference requests, actuations) is owned by that
loop and cancelled with it.

Stop sources: :meth:`Coordinator.request_stop` (session end, UI, CLI),
SIGINT/SIGTERM (when ``install_signal_handlers``), a loop failure that exceeds its
restart policy, and a loop listed in ``stop_when_finished`` returning normally. An
emergency stop is handled by the safety controller (latch + cancel), and the
runtime then calls ``request_stop`` when it is configured to end the session.

Shutdown order, each step bounded by a clock-driven timeout:

1. ``before_cancel`` hooks, e.g. block dispatch (no new action may start);
2. cancel every loop task and wait for it, up to ``loop_cancel_timeout_s``;
3. ``after_cancel`` hooks in registration order (close adapters and the browser, flush logs).

A loop that does not finish cancelling within the timeout is reported in
``RunOutcome.unresponsive`` and an error is logged. It is never silently ignored.

Failures are never swallowed. Every loop exception is logged, published as
``loop.failed``, recorded in ``LifecycleState.failures`` and returned in
:class:`RunOutcome`. ``RunOutcome.raise_for_failure()`` re-raises the first one.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Protocol

from livedesk.core.cells import Writer
from livedesk.core.clock import Clock
from livedesk.core.events import EventBus, EventKind
from livedesk.core.state import LifecyclePhase, LifecycleState
from livedesk.core.timeouts import with_timeout

log = logging.getLogger(__name__)


class Loop(Protocol):
    name: str

    async def run(self) -> None: ...


@dataclass(frozen=True, slots=True)
class RestartPolicy:
    """Restart a failed loop up to ``max_restarts`` times, waiting ``backoff_s``
    between attempts. ``0`` means one failure is fatal."""

    max_restarts: int = 0
    backoff_s: float = 0.5


class LoopFailedError(RuntimeError):
    pass


@dataclass
class RunOutcome:
    stop_reason: str
    failures: list[tuple[str, BaseException]] = field(default_factory=list)
    unresponsive: list[str] = field(default_factory=list)
    hook_errors: list[tuple[str, BaseException]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.failures or self.unresponsive or self.hook_errors)

    def raise_for_failure(self) -> None:
        if self.failures:
            name, exc = self.failures[0]
            raise LoopFailedError(f"loop {name!r} failed: {exc!r}") from exc
        if self.unresponsive:
            raise LoopFailedError(f"loops did not stop: {self.unresponsive}")
        if self.hook_errors:
            name, exc = self.hook_errors[0]
            raise LoopFailedError(f"shutdown step {name!r} failed: {exc!r}") from exc


Hook = Callable[[], Awaitable[None] | None]


class Coordinator:
    def __init__(
        self,
        clock: Clock,
        bus: EventBus,
        lifecycle: Writer[LifecycleState],
        loops: Iterable[Loop],
        *,
        restart: dict[str, RestartPolicy] | None = None,
        stop_when_finished: Iterable[str] = (),
        loop_cancel_timeout_s: float = 5.0,
        hook_timeout_s: float = 5.0,
        install_signal_handlers: bool = False,
    ) -> None:
        self._clock = clock
        self._bus = bus
        self._lifecycle = lifecycle
        self._loops = list(loops)
        names = [lp.name for lp in self._loops]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate loop names: {names}")
        self._restart = restart or {}
        self._stop_when_finished = set(stop_when_finished)
        self._loop_cancel_timeout_s = loop_cancel_timeout_s
        self._hook_timeout_s = hook_timeout_s
        self._install_signals = install_signal_handlers
        self._stop = asyncio.Event()
        self._stop_reason: str | None = None
        self._before_cancel: list[tuple[str, Hook]] = []
        self._after_cancel: list[tuple[str, Hook]] = []
        self._failures: list[tuple[str, BaseException]] = []
        self._started = False
        self.started = asyncio.Event()

    # -- configuration -------------------------------------------------------------

    def before_cancel(self, name: str, hook: Hook) -> None:
        self._before_cancel.append((name, hook))

    def after_cancel(self, name: str, hook: Hook) -> None:
        self._after_cancel.append((name, hook))

    # -- control -------------------------------------------------------------------

    def request_stop(self, reason: str) -> None:
        """Ask the session to stop. Idempotent; the first reason wins. Thread-unsafe:
        call on the loop thread (signal handlers are installed via the loop)."""
        if self._stop_reason is None:
            self._stop_reason = reason
            log.info("stop requested: %s", reason)
        self._stop.set()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    async def run(self) -> RunOutcome:
        if self._started:
            raise RuntimeError("Coordinator.run() may only be called once; build a new runtime")
        self._started = True
        self._set_phase(LifecyclePhase.STARTING)
        loop = asyncio.get_running_loop()
        installed: list[signal.Signals] = []
        if self._install_signals:
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, self.request_stop, f"signal:{sig.name}")
                    installed.append(sig)
                except (NotImplementedError, RuntimeError):  # non-main thread / platform
                    log.warning("cannot install handler for %s", sig.name)
        self._bus.publish(EventKind.SESSION_STARTED, loops=",".join(lp.name for lp in self._loops))
        outcome = RunOutcome(stop_reason="")
        tasks = {
            lp.name: asyncio.create_task(self._supervise(lp), name=f"loop:{lp.name}")
            for lp in self._loops
        }
        try:
            self._set_phase(LifecyclePhase.RUNNING)
            self.started.set()
            await self._stop.wait()
            outcome.stop_reason = self._stop_reason or "stopped"
            self._set_phase(LifecyclePhase.STOPPING)
            self._bus.publish(EventKind.SESSION_STOPPING, reason=outcome.stop_reason)
            await self._run_hooks(self._before_cancel, outcome)
            for task in tasks.values():
                task.cancel()
            for name, task in tasks.items():
                try:
                    await with_timeout(
                        self._clock, asyncio.wait({task}), self._loop_cancel_timeout_s
                    )
                except TimeoutError:
                    outcome.unresponsive.append(name)
                    log.error(
                        "loop %s did not stop within %.1fs; abandoned",
                        name,
                        self._loop_cancel_timeout_s,
                    )
                if task.done() and not task.cancelled() and task.exception() is not None:
                    self._record_failure(name, task.exception())  # type: ignore[arg-type]
                self._bus.publish(EventKind.SHUTDOWN_STEP, step=f"cancel:{name}")
        except asyncio.CancelledError:
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            raise
        finally:
            for sig in installed:
                loop.remove_signal_handler(sig)
        await self._run_hooks(self._after_cancel, outcome)
        outcome.failures = list(self._failures)
        self._set_phase(LifecyclePhase.STOPPED, reason=outcome.stop_reason)
        self._bus.publish(
            EventKind.SESSION_STOPPED,
            reason=outcome.stop_reason,
            failures=len(outcome.failures),
            unresponsive=len(outcome.unresponsive),
        )
        return outcome

    # -- internals -----------------------------------------------------------------

    async def _supervise(self, lp: Loop) -> None:
        policy = self._restart.get(lp.name, RestartPolicy())
        restarts = 0
        while True:
            self._bus.publish(EventKind.LOOP_STARTED, loop=lp.name, attempt=restarts)
            try:
                await lp.run()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("loop %s failed", lp.name)
                self._bus.publish(
                    EventKind.LOOP_FAILED, loop=lp.name, error=repr(exc), attempt=restarts
                )
                self._record_failure(lp.name, exc)
                if restarts >= policy.max_restarts or self._stop.is_set():
                    self.request_stop(f"fatal:{lp.name}")
                    return
                restarts += 1
                await self._clock.sleep(policy.backoff_s)
                self._bus.publish(EventKind.LOOP_RESTARTED, loop=lp.name, attempt=restarts)
                continue
            self._bus.publish(EventKind.LOOP_FINISHED, loop=lp.name)
            if lp.name in self._stop_when_finished:
                self.request_stop(f"finished:{lp.name}")
            return

    def _record_failure(self, name: str, exc: BaseException) -> None:
        self._failures.append((name, exc))
        self._lifecycle.update(lambda s: replace(s, failures=(*s.failures, f"{name}: {exc!r}")))

    async def _run_hooks(self, hooks: list[tuple[str, Hook]], outcome: RunOutcome) -> None:
        for name, hook in hooks:
            try:
                result = hook()
                if result is not None:
                    await with_timeout(self._clock, result, self._hook_timeout_s)
            except Exception as exc:
                log.exception("shutdown step %s failed", name)
                outcome.hook_errors.append((name, exc))
            self._bus.publish(EventKind.SHUTDOWN_STEP, step=name)

    def _set_phase(self, phase: LifecyclePhase, reason: str | None = None) -> None:
        self._lifecycle.update(
            lambda s: replace(s, phase=phase, stop_reason=reason or s.stop_reason)
        )
