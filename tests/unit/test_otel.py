"""OpenTelemetry bridge: spans built from the event timeline of a real runtime run."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("opentelemetry.sdk", reason="optional 'otel' extra not installed")

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace import StatusCode

from livedesk.core.clock import FakeClock
from livedesk.core.events import EventBus, EventKind
from livedesk.inference.mock import LatencyProfile
from livedesk.observability.otel import OtelBridge
from livedesk.runtime import Runtime, RuntimeConfig

SECRET_TEXT = "delete all files"


async def traced_run(instruction: str) -> tuple[Runtime, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    clock = FakeClock()
    rt = Runtime(
        RuntimeConfig(instruction=instruction, offload=False, approval_timeout_s=1.0,
                      mock_profile=LatencyProfile(ttft_s=0.3, per_action_s=0.1)),
        clock=clock,
    )  # fmt: skip
    await rt.build()
    bridge = OtelBridge(rt.bus, provider.get_tracer("livedesk-test"), clock)
    task = asyncio.create_task(rt.run(max_duration_s=4.0))
    while not task.done():
        await clock.advance(0.05)
    bridge.close()
    return rt, exporter


@pytest.mark.asyncio
async def test_spans_for_intent_inference_and_actions() -> None:
    rt, exporter = await traced_run("search for machine learning courses")
    spans = exporter.get_finished_spans()
    intents = [s for s in spans if s.name == "intent"]
    assert len(intents) == 1
    intent = intents[0]
    assert intent.context is not None
    inference = [s for s in spans if s.name == "inference"]
    actions = [s for s in spans if s.name == "action"]
    assert len(inference) == len(list(rt.bus.events(EventKind.INFERENCE_STARTED)))
    assert all("ttft_ms" in (s.attributes or {}) for s in inference)
    executed = [s for s in actions if (s.attributes or {}).get("action.outcome") == "executed"]
    assert len(executed) == len(list(rt.bus.events(EventKind.ACTION_EXECUTED)))
    # parent/child: every inference and action span belongs to the intent's trace
    assert all(s.parent is not None and s.parent.span_id == intent.context.span_id
               for s in inference + actions)  # fmt: skip
    # explicit timestamps from the event timeline, in order
    assert all(s.start_time is not None and s.end_time is not None
               and s.start_time <= s.end_time for s in spans)  # fmt: skip


@pytest.mark.asyncio
async def test_rejection_is_not_an_error_and_user_text_is_not_exported() -> None:
    _rt, exporter = await traced_run(SECRET_TEXT)  # SENSITIVE: approval times out → denied
    spans = exporter.get_finished_spans()
    rejected = [s for s in spans if (s.attributes or {}).get("action.outcome") == "rejected"]
    assert rejected and all(s.status.status_code is not StatusCode.ERROR for s in rejected)
    assert (rejected[0].attributes or {}).get("action.reason") == "APPROVAL_DENIED"
    for s in spans:
        for v in (s.attributes or {}).values():
            assert SECRET_TEXT not in str(v)
    intent = next(s for s in spans if s.name == "intent")
    assert (intent.attributes or {}).get("intent.text_length") == len(SECRET_TEXT)


def test_close_ends_open_spans_and_detaches() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    clock = FakeClock()
    bus = EventBus(clock)
    bridge = OtelBridge(bus, provider.get_tracer("t"), clock)
    bus.publish(EventKind.INTENT_COMMITTED, intent_version=1, text="x")
    bus.publish(EventKind.INFERENCE_STARTED, intent_version=1, request_id="r1", model="m")
    bridge.close()
    names = sorted(s.name for s in exporter.get_finished_spans())
    assert names == ["inference", "intent"]
    bus.publish(EventKind.INFERENCE_STARTED, intent_version=1, request_id="r2")
    assert len(exporter.get_finished_spans()) == 2  # listener removed
    bridge.close()  # idempotent
