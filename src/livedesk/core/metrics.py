"""Lightweight, dependency-free stage timing and counters.

Every stage of the pipeline reports through these primitives from Phase 1 on, so
benchmarks, the UI and a later OpenTelemetry exporter all read the same numbers
(see D-014).

* :class:`Counter`: monotonically increasing integer (frames received, dropped, ...).
* :class:`LatencyRecorder`: stores raw duration samples in nanoseconds, up to a bounded
  capacity, and computes exact nearest-rank percentiles over them. Once the cap is
  reached, further samples are counted but not stored, so the statistics describe
  **only the first** ``max_samples`` samples. The summary then reports
  ``truncated=True``. It never down-samples silently.
* :class:`MetricsRegistry`: get-or-create by name, plus a plain-dict ``snapshot()``.
* :meth:`MetricsRegistry.stage`: context manager that times a block with the injected
  clock.

Metric names are dotted strings. The canonical names for every pipeline stage are
in :class:`Stage` and :class:`Count`, so producers and consumers cannot drift apart.

Threading: the registry runs on the asyncio event-loop thread and is not
thread-safe. Producers in threads hand data to the loop before recording.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from enum import StrEnum
from fractions import Fraction
from typing import Final

from livedesk.core.clock import Clock, ns_to_ms

DEFAULT_MAX_SAMPLES: Final = 100_000


class Stage(StrEnum):
    """Canonical latency metric names (durations, ns).

    Names for stages built in later phases are defined here so that the interface is
    fixed now. Each name says which two instants it spans.
    """

    # Observe (Phase 1-2)
    OBSERVE_CAPTURE = "observe.capture"  # capture start -> frame available
    OBSERVE_FRAME_AGE_AT_CONSUME = "observe.frame_age_at_consume"  # captured_at -> taken
    # Inference (Phase 3)
    INFERENCE_TTFT = "inference.ttft"  # request sent -> first token/event
    INFERENCE_COMPLETION = "inference.completion"  # request sent -> stream done
    INFERENCE_FIRST_ACTION = "inference.first_action"  # request sent -> first complete action
    # Actions (Phase 4)
    ACTION_VALIDATION = "action.validation"  # validation start -> verdict
    ACTION_ADMISSION_WAIT = "action.admission_wait"  # queued -> admitted for dispatch
    ACTION_EXECUTION = "action.execution"  # dispatch -> adapter result
    # End-to-end (Phase 5-6)
    E2E_SPEECH_END_TO_FIRST_ACTION = "e2e.speech_end_to_first_action"
    E2E_FRAME_TO_FIRST_ACTION = "e2e.frame_to_first_action"
    E2E_INTERRUPTION_RECOVERY = "e2e.interruption_recovery"


class Count(StrEnum):
    """Canonical counter names."""

    FRAMES_RECEIVED = "observe.frames.received"
    FRAMES_CONSUMED = "observe.frames.consumed"
    FRAMES_DROPPED = "observe.frames.dropped"
    INFERENCE_REQUESTS = "inference.requests"
    INFERENCE_CANCELLED = "inference.cancelled"
    INFERENCE_SUPPRESSED = "inference.suppressed"
    ACTIONS_PROPOSED = "action.proposed"
    ACTIONS_REJECTED = "action.rejected"
    ACTIONS_EXECUTED = "action.executed"


class Counter:
    """Monotonically increasing integer counter."""

    __slots__ = ("_value", "name")

    def __init__(self, name: str) -> None:
        self.name = name
        self._value = 0

    @property
    def value(self) -> int:
        return self._value

    def inc(self, n: int = 1) -> None:
        if n < 0:
            raise ValueError(f"counter {self.name!r} cannot decrease (n={n})")
        self._value += n


@dataclass(frozen=True, slots=True)
class LatencySummary:
    """Summary of one latency metric. Durations in ms, rounded only for display."""

    name: str
    count: int  # samples recorded (including any beyond the storage cap)
    stored: int  # samples actually stored and used for the statistics
    truncated: bool
    min_ms: float | None
    mean_ms: float | None
    p50_ms: float | None
    p90_ms: float | None
    p95_ms: float | None
    max_ms: float | None
    p99_ms: float | None = None  # v0.2; last so positional v0.1 construction still works


def nearest_rank_percentile(sorted_samples: list[int], pct: float) -> int:
    """Nearest-rank percentile (no interpolation) over an ascending list.

    rank = ceil(pct/100 * n), clamped to [1, n]. Every value returned is an
    observed sample, which keeps reported latencies honest. The rank is computed with
    exact rational arithmetic, because float rounding picks the wrong rank in some
    cases (e.g. ``0.07 * 100 == 7.000000000000001``).
    """
    if not sorted_samples:
        raise ValueError("percentile of empty sample set")
    if not 0.0 <= pct <= 100.0:
        raise ValueError(f"percentile out of range: {pct}")
    n = len(sorted_samples)
    rank = max(1, math.ceil(Fraction(str(pct)) * n / 100))
    return sorted_samples[min(rank, n) - 1]


class LatencyRecorder:
    """Stores duration samples (ns) up to ``max_samples`` and computes statistics."""

    __slots__ = ("_count", "_max_samples", "_samples", "name")

    def __init__(self, name: str, *, max_samples: int = DEFAULT_MAX_SAMPLES) -> None:
        if max_samples < 1:
            raise ValueError("max_samples must be >= 1")
        self.name = name
        self._max_samples = max_samples
        self._samples: list[int] = []
        self._count = 0

    @property
    def count(self) -> int:
        return self._count

    @property
    def samples_ns(self) -> tuple[int, ...]:
        return tuple(self._samples)

    def record_ns(self, duration_ns: int) -> None:
        if duration_ns < 0:
            raise ValueError(
                f"negative duration for {self.name!r}: {duration_ns} ns "
                "(were non-monotonic timestamps mixed?)"
            )
        self._count += 1
        if len(self._samples) < self._max_samples:
            self._samples.append(duration_ns)

    def record_interval(self, start_ns: int, end_ns: int) -> None:
        """Record ``end - start`` for two timestamps from the same monotonic clock."""
        self.record_ns(end_ns - start_ns)

    def summary(self) -> LatencySummary:
        s = sorted(self._samples)
        if not s:
            return LatencySummary(
                self.name, self._count, 0, False, None, None, None, None, None, None
            )
        return LatencySummary(
            name=self.name,
            count=self._count,
            stored=len(s),
            truncated=self._count > len(s),
            min_ms=ns_to_ms(s[0]),
            mean_ms=ns_to_ms(sum(s)) / len(s),
            p50_ms=ns_to_ms(nearest_rank_percentile(s, 50)),
            p90_ms=ns_to_ms(nearest_rank_percentile(s, 90)),
            p95_ms=ns_to_ms(nearest_rank_percentile(s, 95)),
            max_ms=ns_to_ms(s[-1]),
            p99_ms=ns_to_ms(nearest_rank_percentile(s, 99)),
        )


class Gauge:
    """A value that goes up and down (queue depth, active connections)."""

    __slots__ = ("name", "value")

    def __init__(self, name: str) -> None:
        self.name = name
        self.value: float = 0

    def set(self, value: float) -> None:
        self.value = value

    def add(self, n: float) -> None:
        self.value += n


class MetricsRegistry:
    """Named counters, gauges and latency recorders for one session."""

    def __init__(self, clock: Clock, *, max_samples: int = DEFAULT_MAX_SAMPLES) -> None:
        self.clock = clock
        self._max_samples = max_samples
        self._counters: dict[str, Counter] = {}
        self._latencies: dict[str, LatencyRecorder] = {}
        self._gauges: dict[str, Gauge] = {}

    def counter(self, name: str) -> Counter:
        if name in self._latencies:
            raise ValueError(f"metric {name!r} is already a latency recorder")
        c = self._counters.get(name)
        if c is None:
            c = self._counters[name] = Counter(name)
        return c

    def gauge(self, name: str) -> Gauge:
        if name in self._counters or name in self._latencies:
            raise ValueError(f"metric {name!r} already exists with another type")
        g = self._gauges.get(name)
        if g is None:
            g = self._gauges[name] = Gauge(name)
        return g

    def latency(self, name: str) -> LatencyRecorder:
        if name in self._counters:
            raise ValueError(f"metric {name!r} is already a counter")
        r = self._latencies.get(name)
        if r is None:
            r = self._latencies[name] = LatencyRecorder(name, max_samples=self._max_samples)
        return r

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        """Time the enclosed block with the injected clock.

        It works across ``await`` points: it measures elapsed clock time, not CPU time.
        Only blocks that complete normally produce a latency sample. Failed and
        cancelled stages are never mixed into the latency statistics, so they cannot
        make latencies look better. They are counted instead, in
        ``<name>.failed`` and ``<name>.cancelled``. The exception always propagates.
        """
        start = self.clock.now_ns()
        try:
            yield
        except asyncio.CancelledError:
            self.counter(f"{name}.cancelled").inc()
            raise
        except BaseException:
            self.counter(f"{name}.failed").inc()
            raise
        self.latency(name).record_interval(start, self.clock.now_ns())

    def snapshot(self) -> dict[str, object]:
        """Plain-data view (dicts, ints, floats, None) for UI/JSON serialisation."""
        return {
            "counters": {n: c.value for n, c in sorted(self._counters.items())},
            "gauges": {n: g.value for n, g in sorted(self._gauges.items())},
            "latencies": {n: asdict(r.summary()) for n, r in sorted(self._latencies.items())},
        }

    def recorders(self) -> dict[str, LatencyRecorder]:
        return dict(self._latencies)

    def counters(self) -> dict[str, int]:
        return {n: c.value for n, c in self._counters.items()}
