from __future__ import annotations

import asyncio

import pytest
from hypothesis import given
from hypothesis import strategies as st

from livedesk.core.clock import (
    NS_PER_SECOND,
    Clock,
    FakeClock,
    MonotonicClock,
    ns_to_ms,
    seconds_to_ns,
)


def test_unit_conversions() -> None:
    assert seconds_to_ns(1.5) == 1_500_000_000
    assert seconds_to_ns(1 / 30) == 33_333_333
    assert ns_to_ms(2_500_000) == 2.5


def test_both_clocks_satisfy_protocol() -> None:
    assert isinstance(MonotonicClock(), Clock)
    assert isinstance(FakeClock(), Clock)


@pytest.mark.asyncio
async def test_monotonic_clock_is_non_decreasing_and_sleeps() -> None:
    clock = MonotonicClock()
    readings = [clock.now_ns() for _ in range(1000)]
    assert readings == sorted(readings)
    before = clock.now_ns()
    await clock.sleep(0.01)
    assert clock.now_ns() - before >= 9_000_000  # allow 1 ms timer slack
    await clock.sleep(-1)  # negative sleep is clamped, does not raise


@pytest.mark.asyncio
async def test_fake_clock_time_moves_only_on_advance() -> None:
    clock = FakeClock(start_ns=5)
    assert clock.now_ns() == 5
    await asyncio.sleep(0)
    assert clock.now_ns() == 5
    await clock.advance(1.0)
    assert clock.now_ns() == 5 + NS_PER_SECOND
    assert clock.wall_time_ns() - FakeClock(start_ns=5).wall_time_ns() == NS_PER_SECOND


@pytest.mark.asyncio
async def test_fake_sleep_wakes_exactly_at_deadline_not_before() -> None:
    clock = FakeClock()
    woke_at: list[int] = []

    async def sleeper() -> None:
        await clock.sleep(1.0)
        woke_at.append(clock.now_ns())

    task = asyncio.create_task(sleeper())
    await clock.advance(0.999)
    assert not task.done()
    assert clock.pending_sleepers == 1
    await clock.advance(5.0)  # overshoot: the sleeper still observes its own deadline
    assert task.done()
    assert woke_at == [NS_PER_SECOND]
    assert clock.now_ns() == seconds_to_ns(5.999)


@pytest.mark.asyncio
async def test_fake_advance_steps_through_intermediate_deadlines() -> None:
    clock = FakeClock()
    ticks: list[int] = []

    async def ticker() -> None:
        for _ in range(10):
            await clock.sleep(0.1)
            ticks.append(clock.now_ns())

    task = asyncio.create_task(ticker())
    await clock.advance(1.0)
    assert task.done()
    assert ticks == [seconds_to_ns(0.1) * k for k in range(1, 11)]


@pytest.mark.asyncio
async def test_fake_sleep_zero_needs_no_advance() -> None:
    clock = FakeClock()
    await asyncio.wait_for(clock.sleep(0), timeout=1)
    assert clock.pending_sleepers == 0


@pytest.mark.asyncio
async def test_cancelled_sleeper_is_skipped() -> None:
    clock = FakeClock()
    task = asyncio.create_task(clock.sleep(1.0))
    await clock.settle()
    assert clock.pending_sleepers == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert clock.pending_sleepers == 0
    assert clock.next_deadline_ns() is None
    assert await clock.advance_to_next() is False
    assert clock.now_ns() == 0


@pytest.mark.asyncio
async def test_advance_to_next_jumps_to_earliest_deadline() -> None:
    clock = FakeClock()
    t1 = asyncio.create_task(clock.sleep(2.0))
    t2 = asyncio.create_task(clock.sleep(0.5))
    assert await clock.advance_to_next() is True
    assert clock.now_ns() == seconds_to_ns(0.5)
    assert t2.done() and not t1.done()
    t1.cancel()
    await asyncio.gather(t1, return_exceptions=True)


@pytest.mark.asyncio
async def test_fake_clock_rejects_backwards_time() -> None:
    clock = FakeClock()
    with pytest.raises(ValueError, match="backwards"):
        await clock.advance_ns(-1)


def test_fake_clock_rejects_invalid_settle_iterations() -> None:
    with pytest.raises(ValueError, match="settle_iterations"):
        FakeClock(settle_iterations=0)


@given(st.lists(st.integers(min_value=1, max_value=1_000), min_size=1, max_size=30))
def test_sleepers_wake_in_deadline_then_registration_order(durations_ms: list[int]) -> None:
    """Property: wake order is sorted by (deadline, registration index), and each
    sleeper observes ``now == its deadline``."""

    async def scenario() -> list[tuple[int, int]]:
        clock = FakeClock()
        wakes: list[tuple[int, int]] = []

        async def sleeper(idx: int, ms: int) -> None:
            await clock.sleep(ms / 1000)
            wakes.append((clock.now_ns(), idx))

        tasks = [asyncio.create_task(sleeper(i, ms)) for i, ms in enumerate(durations_ms)]
        await clock.advance(max(durations_ms) / 1000)
        await asyncio.gather(*tasks)
        return wakes

    wakes = asyncio.run(scenario())
    expected = sorted((seconds_to_ns(ms / 1000), i) for i, ms in enumerate(durations_ms))
    assert wakes == expected


# -- regressions found in the Phase 1 audit -----------------------------------------


@pytest.mark.asyncio
async def test_overlapping_advance_is_rejected_and_time_never_goes_backwards() -> None:
    """Before the fix, advance(5) and advance(1) running together left now == 1 s after
    it had already reached 5 s."""
    clock = FakeClock()
    first = asyncio.create_task(clock.advance(5.0))
    await asyncio.sleep(0)  # first advance is now settling
    with pytest.raises(RuntimeError, match="already running"):
        await clock.advance(1.0)
    await first
    assert clock.now_ns() == 5 * NS_PER_SECOND


@pytest.mark.asyncio
async def test_advance_guard_is_released_after_cancellation() -> None:
    clock = FakeClock()
    task = asyncio.create_task(clock.advance(1.0))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await clock.advance(1.0)  # must not raise "already running"
    assert clock.now_ns() == NS_PER_SECOND


@pytest.mark.asyncio
async def test_sub_nanosecond_sleep_yields_instead_of_parking() -> None:
    clock = FakeClock()
    await asyncio.wait_for(clock.sleep(1e-12), timeout=1)
    assert clock.pending_sleepers == 0
