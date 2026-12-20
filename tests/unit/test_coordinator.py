from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import pytest

from livedesk.core.cells import StateCell
from livedesk.core.clock import FakeClock, MonotonicClock
from livedesk.core.coordinator import Coordinator, LoopFailedError, RestartPolicy
from livedesk.core.events import EventBus, EventKind
from livedesk.core.state import LifecyclePhase, LifecycleState


@dataclass
class FnLoop:
    name: str
    body: Callable[[], Awaitable[None]]
    runs: int = 0
    cancelled: bool = False

    async def run(self) -> None:
        self.runs += 1
        try:
            await self.body()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


async def forever() -> None:
    await asyncio.Event().wait()


@dataclass
class Rig:
    clock: FakeClock | MonotonicClock = field(default_factory=FakeClock)

    def __post_init__(self) -> None:
        self.bus = EventBus(self.clock)
        self.cell = StateCell("lifecycle", LifecycleState())

    def coord(self, *loops: FnLoop, **kw: object) -> Coordinator:
        return Coordinator(self.clock, self.bus, self.cell.claim_writer("c"), loops, **kw)  # type: ignore[arg-type]


def other_tasks() -> set[asyncio.Task[object]]:
    return {t for t in asyncio.all_tasks() if t is not asyncio.current_task()}


@pytest.mark.asyncio
async def test_normal_start_and_stop_leaves_no_tasks() -> None:
    rig = Rig()
    loops = [FnLoop(n, forever) for n in ("observe", "listen", "infer", "execute")]
    c = rig.coord(*loops)
    run = asyncio.create_task(c.run())
    await c.started.wait()
    assert rig.cell.get().phase is LifecyclePhase.RUNNING
    c.request_stop("test")
    c.request_stop("second reason ignored")
    outcome = await run
    assert outcome.ok and outcome.stop_reason == "test"
    assert all(lp.runs == 1 and lp.cancelled for lp in loops)
    assert rig.cell.get().phase is LifecyclePhase.STOPPED
    assert other_tasks() == set()
    kinds = [e.kind for e in rig.bus.events()]
    assert kinds[0] is EventKind.SESSION_STARTED and kinds[-1] is EventKind.SESSION_STOPPED
    assert kinds.count(EventKind.LOOP_STARTED) == 4


@pytest.mark.asyncio
async def test_loop_failure_is_fatal_propagated_and_others_cancelled() -> None:
    rig = Rig()

    async def crash() -> None:
        await asyncio.sleep(0)
        raise ValueError("capture device vanished")

    healthy = FnLoop("listen", forever)
    c = rig.coord(FnLoop("observe", crash), healthy)
    outcome = await asyncio.wait_for(c.run(), 5)
    assert outcome.stop_reason == "fatal:observe"
    assert [n for n, _ in outcome.failures] == ["observe"]
    assert healthy.cancelled
    assert rig.cell.get().failures and "capture device vanished" in rig.cell.get().failures[0]
    assert rig.bus.first(EventKind.LOOP_FAILED, loop="observe") is not None
    with pytest.raises(LoopFailedError, match="observe"):
        outcome.raise_for_failure()
    assert other_tasks() == set()


@pytest.mark.asyncio
async def test_restart_policy_retries_then_continues() -> None:
    rig = Rig()
    attempts = 0

    async def flaky() -> None:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise RuntimeError(f"transient {attempts}")
        await forever()

    c = rig.coord(FnLoop("observe", flaky), restart={"observe": RestartPolicy(2, 0.1)})
    run = asyncio.create_task(c.run())
    await rig.clock.advance(0.1)  # type: ignore[union-attr]
    await rig.clock.advance(0.1)  # type: ignore[union-attr]
    assert attempts == 3 and not run.done()
    c.request_stop("done")
    outcome = await run
    assert outcome.stop_reason == "done"
    assert len(outcome.failures) == 2  # transient failures are still reported
    assert len(rig.bus.events(EventKind.LOOP_RESTARTED)) == 2


@pytest.mark.asyncio
async def test_stop_when_finished() -> None:
    rig = Rig()

    async def short() -> None:
        await asyncio.sleep(0)

    c = rig.coord(
        FnLoop("scenario", short), FnLoop("observe", forever), stop_when_finished=["scenario"]
    )
    outcome = await asyncio.wait_for(c.run(), 5)
    assert outcome.ok and outcome.stop_reason == "finished:scenario"


@pytest.mark.asyncio
async def test_hooks_run_in_order_and_failures_are_reported() -> None:
    rig = Rig()
    order: list[str] = []
    loop = FnLoop("execute", forever)
    c = rig.coord(loop)
    c.before_cancel("block_dispatch", lambda: order.append(f"block(cancelled={loop.cancelled})"))

    async def close_browser() -> None:
        order.append(f"close(cancelled={loop.cancelled})")

    def broken() -> None:
        raise OSError("flush failed")

    c.after_cancel("close_browser", close_browser)
    c.after_cancel("flush", broken)
    c.after_cancel("final", lambda: order.append("final"))
    run = asyncio.create_task(c.run())
    await c.started.wait()
    c.request_stop("x")
    outcome = await run
    assert order == ["block(cancelled=False)", "close(cancelled=True)", "final"]
    assert [n for n, _ in outcome.hook_errors] == ["flush"]
    assert not outcome.ok


@pytest.mark.asyncio
async def test_unresponsive_loop_is_reported_not_hung_on() -> None:
    rig = Rig()
    release = asyncio.Event()

    async def stubborn() -> None:
        while True:
            try:
                await release.wait()
                return
            except asyncio.CancelledError:
                continue  # buggy loop ignoring cancellation

    stub = FnLoop("stubborn", stubborn)
    c = rig.coord(stub, loop_cancel_timeout_s=2.0)
    run = asyncio.create_task(c.run())
    await c.started.wait()
    c.request_stop("x")
    await rig.clock.advance(2.0)  # type: ignore[union-attr]
    outcome = await asyncio.wait_for(run, 5)
    assert outcome.unresponsive == ["stubborn"]
    with pytest.raises(LoopFailedError, match="did not stop"):
        outcome.raise_for_failure()
    release.set()  # let the abandoned task end so the test leaks nothing
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert other_tasks() == set()


@pytest.mark.asyncio
async def test_sigint_requests_orderly_stop() -> None:
    rig = Rig(MonotonicClock())
    c = rig.coord(FnLoop("observe", forever), install_signal_handlers=True)
    run = asyncio.create_task(c.run())
    await c.started.wait()
    os.kill(os.getpid(), signal.SIGINT)
    outcome = await asyncio.wait_for(run, 5)
    assert outcome.ok and outcome.stop_reason == "signal:SIGINT"
    # handler removed again: default SIGINT behaviour restored for the test runner
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


@pytest.mark.asyncio
async def test_external_cancellation_cancels_all_loops() -> None:
    rig = Rig()
    loops = [FnLoop("a", forever), FnLoop("b", forever)]
    c = rig.coord(*loops)
    run = asyncio.create_task(c.run())
    await c.started.wait()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert all(lp.cancelled for lp in loops)
    assert other_tasks() == set()


@pytest.mark.asyncio
async def test_single_use_and_repeated_sessions() -> None:
    for i in range(5):
        rig = Rig()
        c = rig.coord(FnLoop("observe", forever))
        run = asyncio.create_task(c.run())
        await c.started.wait()
        c.request_stop(f"cycle {i}")
        assert (await run).ok
        with pytest.raises(RuntimeError, match="only be called once"):
            await c.run()
    assert other_tasks() == set()


def test_duplicate_loop_names_rejected() -> None:
    rig = Rig()
    with pytest.raises(ValueError, match="duplicate"):
        rig.coord(FnLoop("a", forever), FnLoop("a", forever))
