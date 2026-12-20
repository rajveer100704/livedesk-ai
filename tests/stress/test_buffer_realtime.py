"""Real-time stress test (opt-in: ``make test-stress``).

Real monotonic clock and real ``asyncio.sleep``: checks that a 30 FPS producer is never
slowed by a ~2 FPS consumer and that memory stays bounded with realistic frame sizes.
Rate bounds are loose because WSL/CI timers jitter. The deterministic version of this
scenario, with exact expected numbers, lives in tests/unit/test_buffers.py.
"""

from __future__ import annotations

import asyncio
import gc
import tracemalloc

import pytest

from livedesk.core.buffers import LatestFrameBuffer
from livedesk.core.clock import MonotonicClock, seconds_to_ns
from livedesk.core.frames import FrameSequencer
from livedesk.core.metrics import MetricsRegistry, Stage
from tests.support import SURFACE

FRAME_BYTES = 1280 * 720 * 3  # one uncompressed 720p RGB frame (~2.6 MiB)
DURATION_S = 3.0


@pytest.mark.stress
@pytest.mark.asyncio
async def test_realtime_30fps_vs_2fps_bounded_memory_and_unblocked_producer() -> None:
    clock = MonotonicClock()
    metrics = MetricsRegistry(clock)
    buf: LatestFrameBuffer[bytearray] = LatestFrameBuffer(metrics)
    seq = FrameSequencer(clock)
    stop = asyncio.Event()
    consumed: list[int] = []

    async def producer() -> None:
        interval_ns = seconds_to_ns(1 / 30)
        next_at = clock.now_ns()
        while not stop.is_set():
            started = seq.begin()
            img = bytearray(FRAME_BYTES)
            buf.put(
                seq.make(img, capture_started_ns=started, width=1280, height=720, surface=SURFACE)
            )
            del img
            next_at += interval_ns
            await clock.sleep((next_at - clock.now_ns()) / 1e9)

    async def consumer() -> None:
        while not stop.is_set():
            frame = await buf.get()
            consumed.append(frame.frame_id)
            del frame
            await clock.sleep(0.5)

    gc.collect()
    tracemalloc.start()
    try:
        base, _ = tracemalloc.get_traced_memory()
        t0 = clock.now_ns()
        tasks = [asyncio.create_task(producer()), asyncio.create_task(consumer())]
        await asyncio.sleep(DURATION_S)
        stop.set()
        buf.close()
        await asyncio.gather(*tasks, return_exceptions=True)
        elapsed_s = (clock.now_ns() - t0) / 1e9
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    s = buf.stats
    produced_fps = s.received / elapsed_s
    print(
        f"\nreal-time: elapsed={elapsed_s:.2f}s received={s.received} consumed={s.consumed} "
        f"dropped={s.dropped} producer_fps={produced_fps:.1f} "
        f"peak_mem={(peak - base) / 2**20:.1f}MiB "
        f"frame_age_p95={metrics.latency(Stage.OBSERVE_FRAME_AGE_AT_CONSUME).summary().p95_ms}ms"
    )
    assert s.balanced and s.pending == 0
    assert produced_fps >= 25, "producer was slowed down: put() must never block"
    assert 5 <= s.consumed <= 8  # ~2 FPS for ~3 s
    assert consumed == sorted(set(consumed))
    # ~90 frames x 2.6 MiB = ~237 MiB produced; at most ~3 frames may be live at once.
    assert peak - base < 3.5 * FRAME_BYTES
