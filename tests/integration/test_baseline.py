"""The sequential baseline agent (benchmark arm) on the shared runtime, FakeClock."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

import pytest

from livedesk.adapters.screen.base import Capture, CaptureError
from livedesk.core.clock import FakeClock
from livedesk.core.events import EventKind
from livedesk.evaluation.baseline import BaselineConfig
from livedesk.inference.mock import Fault, LatencyProfile
from livedesk.runtime import Runtime, RuntimeConfig
from livedesk.sandbox import site

SEARCH = "search for machine learning courses"


async def run(
    *,
    faults: Sequence[Fault] = (),
    fail_first_capture: bool = False,
    hang_capture_no: int | None = None,
    seconds: float = 30.0,
) -> Runtime:
    clock = FakeClock()
    rt = Runtime(
        RuntimeConfig(
            architecture="sequential", instruction=SEARCH, mock_faults=faults,
            mock_profile=LatencyProfile(ttft_s=0.4, per_action_s=0.15),
        ),
        clock=clock,
    )  # fmt: skip
    await rt.build()
    if fail_first_capture:
        rt.surface.fail_next_capture = CaptureError("page navigated during capture")
    if hang_capture_no is not None:
        real_capture: Callable[[], Awaitable[Capture]] = rt.surface.capture
        calls = 0

        async def capture() -> Capture:
            nonlocal calls
            calls += 1
            if calls == hang_capture_no:
                await asyncio.Event().wait()  # never returns, like a stalled screenshot
            return await real_capture()

        rt.surface.capture = capture
    rt.stop_when(lambda: "done" if rt.bus.first(EventKind.TASK_COMPLETED) else None)
    task = asyncio.create_task(rt.run(max_duration_s=seconds))
    while not task.done():
        await clock.advance(0.05)
    assert task.result().ok, task.result()
    return rt


def executed(rt: Runtime) -> list[object]:
    return [e.data["action"] for e in rt.bus.events(EventKind.ACTION_EXECUTED)]


@pytest.mark.asyncio
async def test_sequential_agent_completes_the_task_in_cycles() -> None:
    rt = await run()
    assert rt.surface.url == site.RESULTS
    assert [str(a).split("(")[0] for a in executed(rt)] == ["click", "type", "key", "done"]
    # one full plan per cycle: the whole plan was parsed before the first action ran
    first_exec = rt.bus.first(EventKind.ACTION_EXECUTED)
    completed = rt.bus.first(EventKind.INFERENCE_COMPLETED)
    assert first_exec is not None and completed is not None and completed.seq < first_exec.seq
    assert len(list(rt.bus.events(EventKind.INFERENCE_STARTED))) == 2


@pytest.mark.asyncio
async def test_capture_failure_fails_one_cycle_not_the_agent() -> None:
    """Regression: a CaptureError ('page navigated during capture' on Chromium) used to
    kill the sequential agent loop and fail the trial."""
    rt = await run(fail_first_capture=True)
    assert rt.surface.url == site.RESULTS
    assert rt.bus.first(EventKind.CAPTURE_FAULT) is not None
    assert rt.state.lifecycle.get().failures == ()


@pytest.mark.asyncio
async def test_capture_hang_times_out_and_the_next_cycle_recovers() -> None:
    """Regression: a screenshot that never returned (seen on Chromium after the Enter
    that loads the results page) stalled the sequential agent until the trial deadline,
    failing 28 of 90 browser baseline trials. The second capture is the one after Enter."""
    rt = await run(hang_capture_no=2)
    assert rt.surface.url == site.RESULTS
    fault = rt.bus.first(EventKind.CAPTURE_FAULT)
    assert fault is not None and "timed out" in str(fault.data["error"])
    assert rt.state.lifecycle.get().failures == ()


@pytest.mark.asyncio
async def test_model_hang_times_out_and_the_next_cycle_recovers() -> None:
    rt = await run(faults=["hang"])
    assert rt.surface.url == site.RESULTS
    assert rt.bus.first(EventKind.INFERENCE_FAILED) is not None


def test_baseline_defaults_are_bounded() -> None:
    cfg = BaselineConfig()
    assert cfg.max_cycles_per_instruction > 0 and cfg.model_timeout_s > 0
