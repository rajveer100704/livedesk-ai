from __future__ import annotations

import asyncio
import json
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from livedesk.core.clock import FakeClock
from livedesk.core.metrics import (
    Count,
    Counter,
    LatencyRecorder,
    LatencySummary,
    MetricsRegistry,
    Stage,
    nearest_rank_percentile,
)


def test_counter_increments_and_rejects_negative() -> None:
    c = Counter("x")
    c.inc()
    c.inc(4)
    assert c.value == 5
    with pytest.raises(ValueError, match="cannot decrease"):
        c.inc(-1)


def test_nearest_rank_known_values() -> None:
    s = list(range(1, 101))
    assert nearest_rank_percentile(s, 50) == 50
    assert nearest_rank_percentile(s, 90) == 90
    assert nearest_rank_percentile(s, 95) == 95
    assert nearest_rank_percentile(s, 100) == 100
    assert nearest_rank_percentile(s, 0) == 1
    assert nearest_rank_percentile([7], 95) == 7
    # n=10: p95 rank = ceil(9.5) = 10 -> max, no interpolation
    assert nearest_rank_percentile(list(range(10)), 95) == 9


def test_nearest_rank_rejects_bad_input() -> None:
    with pytest.raises(ValueError, match="empty"):
        nearest_rank_percentile([], 50)
    with pytest.raises(ValueError, match="range"):
        nearest_rank_percentile([1], 101)


@given(st.lists(st.integers(min_value=0, max_value=10**12), min_size=1, max_size=200))
def test_percentiles_are_observed_and_monotone(samples: list[int]) -> None:
    s = sorted(samples)
    p50, p90, p95 = (nearest_rank_percentile(s, p) for p in (50, 90, 95))
    assert {p50, p90, p95} <= set(samples)
    assert s[0] <= p50 <= p90 <= p95 <= s[-1]


def test_latency_recorder_rejects_negative_durations() -> None:
    r = LatencyRecorder("x")
    with pytest.raises(ValueError, match="negative duration"):
        r.record_interval(10, 5)
    assert r.count == 0


def test_latency_recorder_truncation_is_reported_not_hidden() -> None:
    r = LatencyRecorder("x", max_samples=3)
    for v in (1_000_000, 2_000_000, 3_000_000, 4_000_000, 5_000_000):
        r.record_ns(v)
    s = r.summary()
    assert (s.count, s.stored, s.truncated) == (5, 3, True)
    assert s.max_ms == 3.0
    assert r.samples_ns == (1_000_000, 2_000_000, 3_000_000)


def test_empty_summary_has_no_statistics() -> None:
    s = LatencyRecorder("x").summary()
    assert s == LatencySummary("x", 0, 0, False, None, None, None, None, None, None)


def test_summary_values_in_ms() -> None:
    r = LatencyRecorder("x")
    for ms in range(1, 21):
        r.record_ns(ms * 1_000_000)
    s = r.summary()
    assert (s.min_ms, s.p50_ms, s.p90_ms, s.p95_ms, s.max_ms) == (1.0, 10.0, 18.0, 19.0, 20.0)
    assert s.mean_ms == pytest.approx(10.5)


def test_registry_get_or_create_and_type_conflicts() -> None:
    reg = MetricsRegistry(FakeClock())
    assert reg.counter(Count.FRAMES_DROPPED) is reg.counter(Count.FRAMES_DROPPED)
    assert reg.latency(Stage.ACTION_EXECUTION) is reg.latency(Stage.ACTION_EXECUTION)
    with pytest.raises(ValueError, match="already a counter"):
        reg.latency(Count.FRAMES_DROPPED)
    with pytest.raises(ValueError, match="already a latency"):
        reg.counter(Stage.ACTION_EXECUTION)


@pytest.mark.asyncio
async def test_stage_timer_measures_across_awaits_with_injected_clock() -> None:
    clock = FakeClock()
    reg = MetricsRegistry(clock)

    async def work() -> None:
        with reg.stage(Stage.INFERENCE_COMPLETION):
            await clock.sleep(0.25)

    task = asyncio.create_task(work())
    await clock.advance(1.0)
    await task
    assert reg.latency(Stage.INFERENCE_COMPLETION).samples_ns == (250_000_000,)


@pytest.mark.asyncio
async def test_stage_timer_records_nothing_on_error_or_cancellation() -> None:
    clock = FakeClock()
    reg = MetricsRegistry(clock)

    with pytest.raises(RuntimeError), reg.stage(Stage.ACTION_VALIDATION):
        raise RuntimeError("boom")

    async def cancelled() -> None:
        with reg.stage(Stage.ACTION_EXECUTION):
            await clock.sleep(10)

    task = asyncio.create_task(cancelled())
    await clock.settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert reg.latency(Stage.ACTION_VALIDATION).count == 0
    assert reg.latency(Stage.ACTION_EXECUTION).count == 0


def test_snapshot_is_plain_and_sorted() -> None:
    reg = MetricsRegistry(FakeClock())
    reg.counter("b").inc(2)
    reg.counter("a").inc()
    reg.latency("lat").record_ns(1_000_000)
    snap = reg.snapshot()
    counters = snap["counters"]
    assert counters == {"a": 1, "b": 2}
    assert isinstance(counters, dict) and list(counters) == ["a", "b"]
    latencies = snap["latencies"]
    assert isinstance(latencies, dict)
    assert latencies["lat"]["p50_ms"] == 1.0
    json.dumps(snap)  # genuinely plain data


def test_metric_names_are_unique_across_kinds() -> None:
    names = [m.value for m in Stage] + [m.value for m in Count]
    assert len(names) == len(set(names))


# -- regressions found in the Phase 1 audit -----------------------------------------


def test_nearest_rank_is_exact_where_float_rounding_fails() -> None:
    # 0.07 * 100 == 7.000000000000001 in floats, so ceil() used to give rank 8.
    assert nearest_rank_percentile(list(range(1, 101)), 7) == 7


@given(
    st.integers(min_value=1, max_value=5_000),
    st.sampled_from([1, 7, 33.3, 50, 90, 95, 99, 99.9]),
)
def test_nearest_rank_matches_exact_rational_definition(n: int, pct: float) -> None:
    s = list(range(1, n + 1))
    exact_rank = max(1, -(-Fraction(str(pct)) * n // 100))  # ceil via floor division
    assert nearest_rank_percentile(s, pct) == s[min(int(exact_rank), n) - 1]


@pytest.mark.asyncio
async def test_failed_and_cancelled_stages_are_counted_separately() -> None:
    clock = FakeClock()
    reg = MetricsRegistry(clock)
    stage = Stage.ACTION_EXECUTION

    with reg.stage(stage):
        pass  # one success
    with pytest.raises(RuntimeError), reg.stage(stage):
        raise RuntimeError("adapter failed")

    async def long_action() -> None:
        with reg.stage(stage):
            await clock.sleep(10)

    task = asyncio.create_task(long_action())
    await clock.settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert reg.latency(stage).count == 1  # only the success is a latency sample
    assert reg.counter(f"{stage}.failed").value == 1
    assert reg.counter(f"{stage}.cancelled").value == 1
