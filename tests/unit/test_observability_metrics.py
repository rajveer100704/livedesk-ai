"""Gauges, p99 and true quantile merging across sessions (P11)."""

from __future__ import annotations

from livedesk.core.clock import FakeClock
from livedesk.core.metrics import MetricsRegistry


def test_p99_and_gauges_are_in_the_snapshot() -> None:
    reg = MetricsRegistry(FakeClock())
    rec = reg.latency("x")
    for ms in range(1, 101):
        rec.record_ns(ms * 1_000_000)
    s = rec.summary()
    assert s.p99_ms == 99.0 and s.p95_ms == 95.0
    g = reg.gauge("q")
    g.set(3)
    g.add(-1)
    snap = reg.snapshot()
    assert snap["gauges"] == {"q": 2}


def test_server_quantiles_merge_samples_not_per_session_quantiles() -> None:
    import pytest

    pytest.importorskip("fastapi", reason="optional 'server' extra not installed")
    from livedesk.server.observability import ServerMetrics, prometheus

    a, b = MetricsRegistry(FakeClock()), MetricsRegistry(FakeClock())
    for ms in range(1, 101):  # session a: 1..100 ms
        a.latency("stage").record_ns(ms * 1_000_000)
    for ms in range(1, 901):  # session b: 900 samples of 1000 ms
        b.latency("stage").record_ns(1_000_000_000 + 0 * ms)
    a.counter("n").inc(2)
    b.counter("n").inc(3)
    m = ServerMetrics(FakeClock())
    m.absorb(a, None, "mock")  # ended
    snap = m.snapshot([(b, {"requests": 2, "estimated_cost_usd": 0.01}, "claude-x")])  # live
    stage = snap["runtime"]["latencies"]["stage"]
    assert stage["count"] == 1000
    # true p50 over 1000 samples is 1000 ms; averaging per-session p50s would give ~525
    assert stage["p50_ms"] == 1000.0
    assert snap["runtime"]["counters"]["n"] == 5
    assert snap["model_usage"]["claude-x"]["requests"] == 2
    text = prometheus(snap)
    assert 'livedesk_runtime_stage_ms{quantile="0.99"} 1000.0' in text
    assert 'livedesk_model_estimated_cost_usd{model="claude-x"} 0.01' in text
