from __future__ import annotations

import asyncio

import pytest

from livedesk.core.clock import FakeClock, MonotonicClock
from livedesk.core.timeouts import cancel_and_drain, with_timeout


@pytest.mark.asyncio
async def test_returns_result_and_cleans_up_timer() -> None:
    clock = FakeClock()

    async def work() -> int:
        await clock.sleep(1)
        return 42

    task = asyncio.create_task(with_timeout(clock, work(), 5))
    await clock.advance(1)
    assert await task == 42
    assert clock.pending_sleepers == 0


@pytest.mark.asyncio
async def test_propagates_work_exception() -> None:
    async def boom() -> None:
        raise ValueError("x")

    with pytest.raises(ValueError, match="x"):
        await with_timeout(FakeClock(), boom(), 5)


@pytest.mark.asyncio
async def test_times_out_exactly_at_deadline_and_awaits_cancellation() -> None:
    clock = FakeClock()
    cleaned_up = False

    async def slow() -> None:
        nonlocal cleaned_up
        try:
            await clock.sleep(100)
        finally:
            cleaned_up = True

    task = asyncio.create_task(with_timeout(clock, slow(), 2))
    await clock.advance(1.999)
    assert not task.done()
    await clock.advance(0.001)
    with pytest.raises(TimeoutError):
        await task
    assert cleaned_up  # the work finished cancelling before TimeoutError was raised


@pytest.mark.asyncio
async def test_caller_cancellation_cancels_work_and_timer() -> None:
    clock = FakeClock()
    started = asyncio.Event()
    work_cancelled = False

    async def slow() -> None:
        nonlocal work_cancelled
        started.set()
        try:
            await clock.sleep(100)
        except asyncio.CancelledError:
            work_cancelled = True
            raise

    task = asyncio.create_task(with_timeout(clock, slow(), 50))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert work_cancelled
    assert clock.pending_sleepers == 0


@pytest.mark.asyncio
async def test_works_with_real_clock() -> None:
    with pytest.raises(TimeoutError):
        await with_timeout(MonotonicClock(), asyncio.sleep(10), 0.01)


class SlowCancelClock(FakeClock):
    """A clock whose sleeps take extra steps to finish cancelling."""

    def __init__(self, release: asyncio.Event) -> None:
        super().__init__()
        self.release = release

    async def sleep(self, seconds: float) -> None:
        try:
            await super().sleep(seconds)
        except asyncio.CancelledError:
            await self.release.wait()
            raise


@pytest.mark.asyncio
async def test_caller_cancellation_during_timer_drain_is_not_swallowed() -> None:
    """Regression: with_timeout swallowed a caller cancel that arrived while it was
    draining the timer, so a cancelled loop kept running forever."""
    release = asyncio.Event()
    clock = SlowCancelClock(release)
    done: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    caller = asyncio.create_task(with_timeout(clock, done, 10))
    await asyncio.sleep(0)
    done.set_result(1)
    for _ in range(5):
        await asyncio.sleep(0)  # caller is now draining the cancelled timer
    caller.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await caller


@pytest.mark.asyncio
async def test_caller_cancellation_during_work_drain_is_not_swallowed() -> None:
    release = asyncio.Event()
    clock = FakeClock()

    async def stubborn() -> int:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            raise
        return 0

    caller = asyncio.create_task(with_timeout(clock, stubborn(), 1))
    await clock.advance(1)  # timeout fires; caller starts draining the work
    caller.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await caller


@pytest.mark.asyncio
async def test_cancel_and_drain() -> None:
    task = asyncio.create_task(asyncio.Event().wait())
    await cancel_and_drain(task)
    assert task.cancelled()
    await cancel_and_drain(task)  # already done: no-op
