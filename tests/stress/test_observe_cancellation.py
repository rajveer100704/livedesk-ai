"""Regression for the swallowed-cancellation defect in ``with_timeout`` (Phase 2).

Before the fix, about 1 in 3 full-suite runs hung: a real-time observe loop cancelled
while ``with_timeout`` drained its timer swallowed the cancellation and kept capturing.
Here the loop is cancelled at random moments, many times; every cancellation must
take effect promptly.
"""

from __future__ import annotations

import asyncio
import random

import pytest

from livedesk.core.buffers import LatestFrameBuffer
from livedesk.core.cells import StateCell
from livedesk.core.clock import MonotonicClock
from livedesk.core.events import EventBus
from livedesk.core.metrics import MetricsRegistry
from livedesk.core.state import ScreenState
from livedesk.pipelines.observe import Observation, ObserveConfig, ObserveLoop
from livedesk.sandbox import site


@pytest.mark.stress
@pytest.mark.asyncio
async def test_observe_loop_always_honours_cancellation() -> None:
    clock = MonotonicClock()
    rng = random.Random(1234)
    for _ in range(40):
        metrics = MetricsRegistry(clock)
        buf: LatestFrameBuffer[Observation] = LatestFrameBuffer(metrics)
        loop = ObserveLoop(
            clock, site.make_surface(clock), buf,
            StateCell("screen", ScreenState()).claim_writer("observe"), EventBus(clock), metrics,
            ObserveConfig(min_interval_s=0.002, max_interval_s=0.004, offload=True),
        )  # fmt: skip
        task = asyncio.create_task(loop.run())
        await asyncio.sleep(rng.uniform(0.0, 0.03))
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=2.0)
        assert task in done, "observe loop ignored cancellation"
        assert task.cancelled()
