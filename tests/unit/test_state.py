from __future__ import annotations

import asyncio
import dataclasses
import json
from dataclasses import replace

import pytest

from livedesk.core.cells import StateCell, WriterAlreadyClaimedError
from livedesk.core.clock import FakeClock
from livedesk.core.events import EventBus, EventKind
from livedesk.core.state import (
    AppState,
    ExecutionState,
    OperatingMode,
    ScreenState,
    SessionState,
)
from livedesk.safety.controller import SafetyController, SafetyVerdict


def app(session_id: str = "s") -> AppState:
    return AppState(SessionState(session_id, 0), mode=OperatingMode.APPROVAL)


def test_single_writer_is_enforced() -> None:
    cell = StateCell("x", 1)
    w = cell.claim_writer("owner")
    with pytest.raises(WriterAlreadyClaimedError, match="owner"):
        cell.claim_writer("intruder")
    assert (cell.get(), cell.version) == (1, 0)
    w.set(2)
    w.update(lambda v: v + 1)
    assert (cell.get(), cell.version, cell.owner) == (3, 2, "owner")


def test_snapshots_are_immutable_and_detached_from_later_writes() -> None:
    a = app()
    w = a.screen.claim_writer("observe")
    snap = a.snapshot()
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.screen.last_frame_id = 5  # type: ignore[misc]
    w.update(lambda s: replace(s, last_frame_id=7))
    assert snap.screen.last_frame_id == 0
    assert a.snapshot().screen.last_frame_id == 7
    json.dumps(a.snapshot().as_dict())


@pytest.mark.asyncio
async def test_concurrent_readers_always_see_consistent_snapshots() -> None:
    """The writer updates two slices in one synchronous step. Readers running in between
    must never observe one updated without the other."""
    a = app()
    ws = a.screen.claim_writer("observe")
    we = a.execution.claim_writer("execute")
    stop = False
    inconsistent: list[tuple[int, int]] = []

    async def writer() -> None:
        nonlocal stop
        for i in range(1, 500):
            ws.set(ScreenState(last_frame_id=i))
            we.set(ExecutionState(executed=i))
            await asyncio.sleep(0)
        stop = True

    async def reader() -> None:
        while not stop:
            snap = a.snapshot()
            if snap.screen.last_frame_id != snap.execution.executed:
                inconsistent.append((snap.screen.last_frame_id, snap.execution.executed))
            await asyncio.sleep(0)

    await asyncio.gather(writer(), *(reader() for _ in range(10)))
    assert inconsistent == []


def test_sessions_are_isolated() -> None:
    a, b = app("a"), app("b")
    a.screen.claim_writer("observe").set(ScreenState(last_frame_id=9))
    assert b.snapshot().screen.last_frame_id == 0
    assert (a.snapshot().session.session_id, b.snapshot().session.session_id) == ("a", "b")
    b.screen.claim_writer("observe")  # independent ownership per session


# -- safety controller -------------------------------------------------------------------


def make_safety(mode: OperatingMode = OperatingMode.APPROVAL) -> tuple[SafetyController, EventBus]:
    bus = EventBus(FakeClock())
    a = AppState(SessionState("s", 0), mode=mode)
    return SafetyController(a.safety.claim_writer("safety"), bus), bus


def test_estop_latches_runs_handlers_in_order_and_requires_reset() -> None:
    sc, bus = make_safety()
    calls: list[str] = []
    sc.on_emergency_stop("cancel", lambda r: calls.append(f"cancel:{r}"))
    sc.on_emergency_stop("purge", lambda r: calls.append(f"purge:{r}"))
    assert sc.admission_rejection() is None
    sc.emergency_stop("button")
    assert sc.admission_rejection() is SafetyVerdict.EMERGENCY_STOP
    assert calls == ["cancel:button", "purge:button"]
    sc.emergency_stop("again")  # idempotent while latched
    assert len(calls) == 2
    sc.reset()
    assert sc.admission_rejection() is None
    kinds = [e.kind for e in bus.events()]
    assert kinds == [EventKind.EMERGENCY_STOP, EventKind.EMERGENCY_RESET]


def test_failing_estop_handler_never_unlatches_and_others_still_run() -> None:
    sc, _ = make_safety()
    ran: list[str] = []

    def bad(reason: str) -> None:
        raise RuntimeError("handler bug")

    sc.on_emergency_stop("bad", bad)
    sc.on_emergency_stop("good", lambda r: ran.append(r))
    with pytest.raises(ExceptionGroup):
        sc.emergency_stop("x")
    assert ran == ["x"]
    assert sc.state.estop_latched
    assert sc.admission_rejection() is SafetyVerdict.EMERGENCY_STOP


def test_modes_and_dispatch_block() -> None:
    sc, bus = make_safety(OperatingMode.OBSERVE_ONLY)
    assert sc.admission_rejection() is SafetyVerdict.OBSERVE_ONLY
    sc.set_mode(OperatingMode.CONTROLLED_AUTONOMOUS)
    assert sc.admission_rejection() is None
    assert bus.first(EventKind.MODE_CHANGED, mode="controlled_autonomous") is not None
    sc.block_dispatch()
    assert sc.admission_rejection() is SafetyVerdict.DISPATCH_BLOCKED
