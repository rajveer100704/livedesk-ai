"""Control-plane observability: correlation ids in logs, server metrics, exposition (P11).

**Correlation.** Three context variables are attached to every log record while set:

* ``request_id``: per HTTP request. A safe incoming ``X-Request-ID`` is kept,
  otherwise one is generated, and it is echoed in the response.
* ``session_id``: the agent session. Set for the WebSocket handler and for the
  session's whole runtime task tree.
* ``user_id``: the signed-in user's opaque id, never the username.

Tasks are correlated through ``intent_version``, which every runtime event and
audit record already carries.

**Metrics.** :class:`ServerMetrics` combines:

* server-level counters, gauges and latencies (HTTP, auth, WebSocket, sessions);
* the runtime metrics of every agent session, live and ended. Counters are summed;
  latency samples are merged, so the quantiles are true quantiles over all
  samples, not averages of per-session quantiles;
* browser worker health (launches, crashes, expiries, isolation, sandbox);
* model usage (requests, tokens, estimated cost), labelled with the model, so mock
  sessions never look like billed inference.

They are served as JSON or Prometheus text at ``/metrics``, only with
``LIVEDESK_METRICS_TOKEN``.
"""

from __future__ import annotations

import logging
import re
import secrets
import time
from contextvars import ContextVar
from dataclasses import asdict
from typing import Any

from livedesk.core.clock import Clock
from livedesk.core.metrics import LatencyRecorder, MetricsRegistry

REQUEST_ID: ContextVar[str | None] = ContextVar("request_id", default=None)
SESSION_ID: ContextVar[str | None] = ContextVar("session_id", default=None)
USER_ID: ContextVar[str | None] = ContextVar("user_id", default=None)

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def request_id_from(header: str | None) -> str:
    """Keep a well-formed incoming id (from an edge proxy); otherwise make one."""
    if header and _SAFE_ID.match(header):
        return header
    return secrets.token_hex(8)


class LogContextFilter(logging.Filter):
    """Adds the current correlation ids to each record (only those that are set)."""

    def filter(self, record: logging.LogRecord) -> bool:
        for name, var in (("request_id", REQUEST_ID), ("session_id", SESSION_ID),
                          ("user_id", USER_ID)):  # fmt: skip
            value = var.get()
            if value is not None and not hasattr(record, name):
                setattr(record, name, value)
        return True


def install_log_context() -> None:
    """Attach the filter to every root handler (idempotent)."""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, LogContextFilter) for f in handler.filters):
            handler.addFilter(LogContextFilter())


_USAGE_SUMS = ("requests", "refused", "input_tokens", "output_tokens", "cache_read_tokens",
               "cache_write_tokens", "estimated_cost_usd")  # fmt: skip


class ServerMetrics:
    def __init__(self, clock: Clock) -> None:
        self.registry = MetricsRegistry(clock)
        self.started = time.time()
        self._ended_counters: dict[str, int] = {}
        self._ended_latency: dict[str, LatencyRecorder] = {}
        self._ended_usage: dict[str, dict[str, float]] = {}  # by model

    # -- recording ------------------------------------------------------------------------

    def http(self, status: int, duration_ns: int) -> None:
        self.registry.counter(f"http.responses.{status // 100}xx").inc()
        self.registry.latency("http.request").record_ns(duration_ns)

    def absorb(self, runtime_metrics: MetricsRegistry, usage: dict[str, Any] | None,
               model: str) -> None:  # fmt: skip
        """Fold an ended session's runtime metrics into the server totals."""
        for name, value in runtime_metrics.counters().items():
            self._ended_counters[name] = self._ended_counters.get(name, 0) + value
        for name, rec in runtime_metrics.recorders().items():
            into = self._ended_latency.setdefault(name, LatencyRecorder(name))
            for sample in rec.samples_ns:
                into.record_ns(sample)
        self._add_usage(self._ended_usage, model, usage)

    @staticmethod
    def _add_usage(into: dict[str, dict[str, float]], model: str,
                   usage: dict[str, Any] | None) -> None:  # fmt: skip
        if usage is None:
            return
        row = into.setdefault(model, dict.fromkeys(_USAGE_SUMS, 0.0))
        for key in _USAGE_SUMS:
            row[key] += float(usage.get(key) or 0)

    # -- exposition --------------------------------------------------------------------------

    def snapshot(self, live: list[tuple[MetricsRegistry, dict[str, Any] | None, str]],
                 browsers: Any = None) -> dict[str, Any]:  # fmt: skip
        """``live``: (runtime metrics, model usage or None, model name) per live session."""
        counters = dict(self._ended_counters)
        latency: dict[str, LatencyRecorder] = {}
        for name, rec in self._ended_latency.items():
            latency[name] = _copy(rec)
        usage = {m: dict(row) for m, row in self._ended_usage.items()}
        for reg, use, model in live:
            for name, value in reg.counters().items():
                counters[name] = counters.get(name, 0) + value
            for name, rec in reg.recorders().items():
                into = latency.setdefault(name, LatencyRecorder(name))
                for sample in rec.samples_ns:
                    into.record_ns(sample)
            self._add_usage(usage, model, use)
        server = self.registry.snapshot()
        out: dict[str, Any] = {
            "uptime_s": round(time.time() - self.started, 1),
            "server": server,
            "runtime": {
                "counters": dict(sorted(counters.items())),
                "latencies": {n: asdict(r.summary()) for n, r in sorted(latency.items())},
            },
            "model_usage": usage,
        }
        if browsers is not None:
            out["browser"] = {
                "isolation": browsers.isolation, "sessions": browsers.count(),
                "launches": browsers.launches, "crashes": browsers.crashes,
                "expired": browsers.expired, "created": browsers.created,
            }  # fmt: skip
        return out


def _copy(rec: LatencyRecorder) -> LatencyRecorder:
    c = LatencyRecorder(rec.name)
    for s in rec.samples_ns:
        c.record_ns(s)
    return c


def _metric_name(*parts: str) -> str:
    return "livedesk_" + re.sub(r"[^a-zA-Z0-9_]", "_", "_".join(parts))


def prometheus(snapshot: dict[str, Any]) -> str:
    """Prometheus text exposition (0.0.4) of :meth:`ServerMetrics.snapshot`."""
    lines: list[str] = [f"livedesk_uptime_seconds {snapshot['uptime_s']}"]

    def emit(prefix: str, section: dict[str, Any]) -> None:
        for name, value in section.get("counters", {}).items():
            lines.append(f"{_metric_name(prefix, name)}_total {value}")
        for name, value in section.get("gauges", {}).items():
            lines.append(f"{_metric_name(prefix, name)} {value}")
        for name, s in section.get("latencies", {}).items():
            base = _metric_name(prefix, name, "ms")
            for q in ("p50", "p90", "p95", "p99"):
                v = s.get(f"{q}_ms")
                if v is not None:
                    lines.append(f'{base}{{quantile="0.{q[1:]}"}} {v}')
            lines.append(f"{base}_count {s['count']}")

    emit("server", snapshot["server"])
    emit("runtime", snapshot["runtime"])
    for model, row in snapshot.get("model_usage", {}).items():
        label = re.sub(r'["\\\n]', "_", model)
        for key, value in row.items():
            lines.append(f'{_metric_name("model", key)}{{model="{label}"}} {value}')
    for key, value in snapshot.get("browser", {}).items():
        if isinstance(value, int | float):
            lines.append(f"{_metric_name('browser', key)} {value}")
    return "\n".join(lines) + "\n"
