from __future__ import annotations

import asyncio
import gc
import tracemalloc
import weakref

import pytest

from livedesk.core.buffers import (
    BufferClosedError,
    FrameBufferStats,
    FrameOrderError,
    LatestFrameBuffer,
)
from livedesk.core.clock import FakeClock, seconds_to_ns
from livedesk.core.frames import Frame, FrameSequencer
from livedesk.core.metrics import Count, MetricsRegistry, Stage
from tests.support import SURFACE, Payload, PayloadTracker, make_frame

# -- basic semantics -------------------------------------------------------------------


def test_empty_buffer() -> None:
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    assert buf.get_nowait() is None
    assert buf.peek_latest() is None
    assert buf.stats == FrameBufferStats(0, 0, 0, 0, 0, 0, False)


def test_put_then_get_consumes() -> None:
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    f = make_frame(1, "a")
    assert buf.put(f) is None
    assert buf.get_nowait() is f
    assert buf.get_nowait() is None  # each frame is delivered once
    s = buf.stats
    assert (s.received, s.consumed, s.dropped, s.pending) == (1, 1, 0, 0)
    assert s.last_consumed_id == 1 and s.balanced


def test_replacement_drops_unconsumed_and_keeps_newest() -> None:
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    buf.put(make_frame(1, "a"))
    dropped = buf.put(make_frame(2, "b"))
    assert dropped is not None and dropped.frame_id == 1
    got = buf.get_nowait()
    assert got is not None and got.image == "b"
    s = buf.stats
    assert (s.received, s.consumed, s.dropped, s.pending) == (2, 1, 1, 0)


def test_replacing_a_consumed_frame_is_not_a_drop() -> None:
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    buf.put(make_frame(1, "a"))
    buf.get_nowait()
    assert buf.put(make_frame(2, "b")) is None
    assert buf.stats.dropped == 0


def test_peek_does_not_consume() -> None:
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    f = make_frame(1, "a")
    buf.put(f)
    assert buf.peek_latest() is f
    assert buf.stats.pending == 1
    buf.get_nowait()
    assert buf.peek_latest() is f  # still the newest frame for freshness checks
    assert buf.stats.pending == 0


@pytest.mark.parametrize("bad_id", [1, 3])
def test_non_increasing_ids_rejected_and_not_counted(bad_id: int) -> None:
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    buf.put(make_frame(3, "a"))
    with pytest.raises(FrameOrderError):
        buf.put(make_frame(bad_id, "stale"))
    assert buf.stats.received == 1
    got = buf.get_nowait()
    assert got is not None and got.frame_id == 3


# -- async consumer semantics ----------------------------------------------------------


@pytest.mark.asyncio
async def test_get_waits_for_put() -> None:
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    task = asyncio.create_task(buf.get())
    await asyncio.sleep(0)
    assert not task.done()
    f = make_frame(1, "a")
    buf.put(f)
    assert await task is f


@pytest.mark.asyncio
async def test_waiting_consumer_gets_newest_of_burst() -> None:
    """Frames put in one loop tick, before the woken consumer runs: it gets the newest."""
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    task = asyncio.create_task(buf.get())
    await asyncio.sleep(0)
    for i in range(1, 6):
        buf.put(make_frame(i, str(i)))
    got = await task
    assert got.frame_id == 5
    assert buf.stats.dropped == 4


@pytest.mark.asyncio
async def test_each_frame_goes_to_exactly_one_of_several_consumers() -> None:
    buf: LatestFrameBuffer[int] = LatestFrameBuffer()
    t1 = asyncio.create_task(buf.get())
    t2 = asyncio.create_task(buf.get())
    await asyncio.sleep(0)
    buf.put(make_frame(1, 1))
    for _ in range(5):  # let both waiters run; no wall-clock waiting
        await asyncio.sleep(0)
    done = {t for t in (t1, t2) if t.done()}
    pending = {t1, t2} - done
    assert len(done) == 1 and len(pending) == 1
    buf.put(make_frame(2, 2))
    (other,) = pending
    assert (await other).frame_id == 2
    assert {t.result().frame_id for t in (t1, t2)} == {1, 2}


@pytest.mark.asyncio
async def test_cancelled_waiter_consumes_nothing() -> None:
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    task = asyncio.create_task(buf.get())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    buf.put(make_frame(1, "a"))
    assert buf.stats.pending == 1 and buf.stats.consumed == 0


@pytest.mark.asyncio
async def test_cancellation_after_wakeup_does_not_lose_frame() -> None:
    """Race: put() wakes the waiter, then the waiter is cancelled before it runs.
    The frame must remain pending, not be counted consumed and then lost."""
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    task = asyncio.create_task(buf.get())
    await asyncio.sleep(0)
    f = make_frame(1, "a")
    buf.put(f)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert buf.stats.pending == 1 and buf.stats.consumed == 0
    assert buf.get_nowait() is f


# -- close / shutdown ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_close_wakes_all_waiters_with_error() -> None:
    buf: LatestFrameBuffer[str] = LatestFrameBuffer()
    waiters = [asyncio.create_task(buf.get()) for _ in range(3)]
    await asyncio.sleep(0)
    buf.close()
    results = await asyncio.gather(*waiters, return_exceptions=True)
    assert all(isinstance(r, BufferClosedError) for r in results)


def test_close_accounts_pending_as_dropped_and_releases_frame() -> None:
    buf: LatestFrameBuffer[Payload] = LatestFrameBuffer()
    buf.put(make_frame(1, Payload(1)))
    ref = weakref.ref(buf.peek_latest().image)  # type: ignore[union-attr]
    buf.close()
    buf.close()  # idempotent
    s = buf.stats
    assert (s.received, s.consumed, s.dropped, s.pending, s.closed) == (1, 0, 1, 0, True)
    assert s.balanced
    assert buf.peek_latest() is None
    gc.collect()
    assert ref() is None
    with pytest.raises(BufferClosedError):
        buf.put(make_frame(2, Payload(2)))
    with pytest.raises(BufferClosedError):
        buf.get_nowait()


# -- bounded memory --------------------------------------------------------------------


def test_replaced_frame_is_released_immediately() -> None:
    buf: LatestFrameBuffer[Payload] = LatestFrameBuffer()
    p1 = Payload(1)
    ref = weakref.ref(p1)
    buf.put(make_frame(1, p1))
    del p1
    dropped_meta = buf.put(make_frame(2, Payload(2)))
    assert ref() is None  # CPython refcounting: freed on replacement, without gc
    assert dropped_meta is not None and dropped_meta.frame_id == 1  # meta has no image ref


def test_memory_is_bounded_regardless_of_frames_put() -> None:
    """2,000 frames of 256 KiB (~500 MiB total) through a slow consumer must never
    hold more than a few frames' worth of memory at once."""
    frame_bytes = 256 * 1024
    buf: LatestFrameBuffer[bytearray] = LatestFrameBuffer()
    gc.collect()
    tracemalloc.start()
    try:
        base, _ = tracemalloc.get_traced_memory()
        for i in range(1, 2001):
            buf.put(make_frame(i, bytearray(frame_bytes)))
            if i % 15 == 0:  # consumer at 1/15 of the producer rate
                taken = buf.get_nowait()
                assert taken is not None
                del taken
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak - base < 3 * frame_bytes, f"peak {peak - base} bytes"
    s = buf.stats
    assert (s.received, s.consumed, s.dropped, s.pending) == (2000, 133, 1866, 1)
    assert s.balanced


# -- spec TEST 2 at unit level: 30 FPS producer vs ~2 FPS consumer -------------------


@pytest.mark.asyncio
async def test_30fps_producer_vs_2fps_consumer_deterministic() -> None:
    clock = FakeClock()
    metrics = MetricsRegistry(clock)
    buf: LatestFrameBuffer[Payload] = LatestFrameBuffer(metrics)
    seq = FrameSequencer(clock)
    consumed_ids: list[int] = []
    take_times: list[int] = []
    payloads = PayloadTracker()

    async def producer() -> None:
        for _ in range(300):  # 10 s at 30 FPS
            started = seq.begin()
            buf.put(
                seq.make(
                    payloads.new(seq.last_id + 1),
                    capture_started_ns=started,
                    width=1280,
                    height=720,
                    surface=SURFACE,
                )
            )
            payloads.observe()
            await clock.sleep(1 / 30)

    async def consumer() -> None:
        while True:
            frame = await buf.get()
            # Latest-frame preference: nothing newer existed at take time.
            assert frame.frame_id == buf.stats.last_put_id
            consumed_ids.append(frame.frame_id)
            take_times.append(clock.now_ns())
            payloads.observe()
            del frame
            await clock.sleep(0.5)  # ~2 FPS inference

    prod = asyncio.create_task(producer())
    cons = asyncio.create_task(consumer())
    await clock.advance(10.25)
    assert prod.done()
    cons.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cons

    # Frame k (1-based) is put at (k-1) * 33_333_333 ns; takes happen at m * 0.5 s.
    # At t = m*0.5 s (m = 1..19) the newest frame is 15m + 1; at t = 10.0 s it is 300.
    assert consumed_ids == [1] + [15 * m + 1 for m in range(1, 20)] + [300]
    assert take_times == [seconds_to_ns(0.5) * m for m in range(21)]
    s = buf.stats
    assert (s.received, s.consumed, s.dropped, s.pending) == (300, 21, 279, 0)
    snap = metrics.snapshot()["counters"]
    assert snap == {
        Count.FRAMES_RECEIVED: 300,
        Count.FRAMES_CONSUMED: 21,
        Count.FRAMES_DROPPED: 279,
    }
    ages = metrics.latency(Stage.OBSERVE_FRAME_AGE_AT_CONSUME).samples_ns
    assert len(ages) == 21
    assert max(ages[:-1]) < seconds_to_ns(1 / 30)  # never older than one capture interval
    # Bounded memory: the latest frame plus at most one other (the frame the consumer
    # holds, or the one being created). Never a backlog.
    assert 1 <= payloads.max_alive <= 2


@pytest.mark.asyncio
async def test_metrics_registry_counts_match_stats() -> None:
    clock = FakeClock()
    metrics = MetricsRegistry(clock)
    buf: LatestFrameBuffer[int] = LatestFrameBuffer(metrics)
    buf.put(make_frame(1, 1, captured_at_ns=0))
    await clock.advance(0.040)
    buf.put(make_frame(2, 2, captured_at_ns=clock.now_ns()))
    await clock.advance(0.010)
    got: Frame[int] | None = buf.get_nowait()
    assert got is not None and got.frame_id == 2
    assert metrics.latency(Stage.OBSERVE_FRAME_AGE_AT_CONSUME).samples_ns == (10_000_000,)
    assert metrics.counter(Count.FRAMES_DROPPED).value == buf.stats.dropped == 1


# -- regressions found in the Phase 1 audit -----------------------------------------


def test_metrics_clock_mismatch_raises_without_losing_the_frame() -> None:
    """A frame stamped in the future of the metrics clock (two different clocks) must
    raise a clear error *and* stay pending. Before the fix it was counted consumed and
    lost."""
    metrics = MetricsRegistry(FakeClock(start_ns=0))
    buf: LatestFrameBuffer[str] = LatestFrameBuffer(metrics)
    f = make_frame(1, "img", captured_at_ns=5)
    buf.put(f)
    with pytest.raises(ValueError, match="share one Clock"):
        buf.get_nowait()
    s = buf.stats
    assert (s.received, s.consumed, s.pending) == (1, 0, 1)
    assert s.balanced
    assert metrics.latency(Stage.OBSERVE_FRAME_AGE_AT_CONSUME).count == 0
    assert buf.peek_latest() is f
