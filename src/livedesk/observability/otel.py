"""OpenTelemetry bridge: bus events → spans (optional extra ``otel``, D-032).

The bridge is a synchronous bus listener. It never awaits, adds nothing to the hot
path beyond a dict lookup per event, and holds no reference to frames or audio.

Spans and their attributes:

* ``intent`` (one per committed version): ``intent.version``,
  ``intent.text_length``. The instruction text itself is **not** exported, because
  it is the user's speech.
* ``inference`` (child of the intent span): request id, frame id, model,
  ``ttft_ms``, tokens, actions produced. Status ERROR on failure; ``cancelled=true``
  when superseded.
* ``action`` (child of the intent span): from ``action.proposed`` to its outcome.
  Attributes: ``action.description``, ``action.outcome`` (executed, rejected, failed
  or cancelled), ``action.reason``, and ``latency_ms`` when executed. Status ERROR
  only for failures; a rejection is a correct safety outcome, not an error.

Event times are monotonic. They are converted to epoch ns with one offset measured
when the bridge is created.
"""

from __future__ import annotations

from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode, Tracer

from livedesk.core.clock import Clock
from livedesk.core.events import Event, EventBus, EventKind

_OUTCOME = {
    EventKind.ACTION_EXECUTED: "executed",
    EventKind.ACTION_REJECTED: "rejected",
    EventKind.ACTION_FAILED: "failed",
    EventKind.ACTION_CANCELLED: "cancelled",
}


def _attr(value: object) -> Any:
    return value if isinstance(value, str | bool | int | float) else str(value)


class OtelBridge:
    def __init__(self, bus: EventBus, tracer: Tracer, clock: Clock) -> None:
        self._tracer = tracer
        self._clock = clock
        self._offset = clock.wall_time_ns() - clock.now_ns()
        self._intent: Span | None = None
        self._inference: dict[str, Span] = {}
        self._actions: dict[str, Span] = {}
        self._remove = bus.add_listener(self._on_event)

    def _epoch(self, t_ns: int) -> int:
        return t_ns + self._offset

    def _start(self, name: str, ev: Event, **attrs: object) -> Span:
        ctx = trace.set_span_in_context(self._intent) if self._intent is not None else None
        return self._tracer.start_span(
            name,
            context=ctx,
            start_time=self._epoch(ev.t_ns),
            attributes={k: _attr(v) for k, v in attrs.items() if v is not None},
        )

    def _on_event(self, ev: Event) -> None:
        k = ev.kind
        if k is EventKind.INTENT_COMMITTED:
            if self._intent is not None:
                self._intent.end(end_time=self._epoch(ev.t_ns))
            self._intent = None
            text = ev.data.get("text")
            self._intent = self._start(
                "intent",
                ev,
                **{
                    "intent.version": ev.intent_version,
                    "intent.text_length": len(text) if isinstance(text, str) else 0,
                    "intent.is_stop": ev.data.get("is_stop"),
                },
            )
        elif k is EventKind.INFERENCE_STARTED and ev.request_id:
            old = self._inference.pop(ev.request_id, None)
            if old is not None:  # a retry of the same request
                old.set_attribute("retried", True)
                old.set_status(Status(StatusCode.ERROR, "retried"))
                old.end(end_time=self._epoch(ev.t_ns))
            self._inference[ev.request_id] = self._start(
                "inference",
                ev,
                request_id=ev.request_id,
                frame_id=ev.frame_id,
                model=ev.data.get("model"),
                attempt=ev.data.get("attempt"),
                **{"intent.version": ev.intent_version},
            )
        elif k is EventKind.INFERENCE_FIRST_TOKEN and ev.request_id in self._inference:
            self._inference[ev.request_id].set_attribute("ttft_ms", _attr(ev.data["ttft_ms"]))
        elif k in (EventKind.INFERENCE_COMPLETED, EventKind.INFERENCE_FAILED,
                   EventKind.INFERENCE_CANCELLED):  # fmt: skip
            span = self._inference.pop(ev.request_id or "", None)
            if span is None:
                return
            if k is EventKind.INFERENCE_COMPLETED:
                for key in ("input_tokens", "output_tokens", "actions", "stop_reason"):
                    if key in ev.data:
                        span.set_attribute(key, _attr(ev.data[key]))
            elif k is EventKind.INFERENCE_FAILED:
                span.set_status(Status(StatusCode.ERROR, str(ev.data.get("error", ""))[:200]))
            else:
                span.set_attribute("cancelled", True)
            span.end(end_time=self._epoch(ev.t_ns))
        elif k is EventKind.ACTION_PROPOSED and ev.action_id:
            self._actions[ev.action_id] = self._start(
                "action",
                ev,
                **{
                    "action.id": ev.action_id,
                    "action.description": ev.data.get("action"),
                    "intent.version": ev.intent_version,
                    "frame_id": ev.frame_id,
                },
            )
        elif k in _OUTCOME and ev.action_id:
            span = self._actions.pop(ev.action_id, None)
            if span is None:  # an outcome without a proposal (e.g. a duplicate)
                span = self._start("action", ev, **{"action.id": ev.action_id})
            span.set_attribute("action.outcome", _OUTCOME[k])
            if "reason" in ev.data:
                span.set_attribute("action.reason", _attr(ev.data["reason"]))
            if "latency_ms" in ev.data:
                span.set_attribute("latency_ms", _attr(ev.data["latency_ms"]))
            if k is EventKind.ACTION_FAILED:
                span.set_status(Status(StatusCode.ERROR, str(ev.data.get("reason", ""))))
            span.end(end_time=self._epoch(ev.t_ns))

    def close(self) -> None:
        """End every open span now and stop listening. Idempotent."""
        end = self._epoch(self._clock.now_ns())
        for span in [*self._inference.values(), *self._actions.values()]:
            span.set_attribute("unfinished", True)
            span.end(end_time=end)
        self._inference.clear()
        self._actions.clear()
        if self._intent is not None:
            self._intent.end(end_time=end)
            self._intent = None
        self._remove()
