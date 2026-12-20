"""The real Claude adapter inside the real runtime, over a mocked HTTP transport.

No network and no credentials: the SDK's HTTP layer is replaced by a transport that
replays recorded-shape SSE responses. What this proves is wiring (request → stream →
parser → admission → execution, usage audit, budget refusal), not model quality.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

anthropic = pytest.importorskip("anthropic", reason="optional 'anthropic' extra not installed")
httpx2 = pytest.importorskip("httpx2")

from livedesk.core.clock import FakeClock  # noqa: E402
from livedesk.core.events import EventKind  # noqa: E402
from livedesk.inference.anthropic_adapter import AnthropicModel  # noqa: E402
from livedesk.inference.usage import BudgetConfig  # noqa: E402
from livedesk.runtime import Runtime, RuntimeConfig, task_done  # noqa: E402
from tests.unit.test_anthropic_adapter import sse  # noqa: E402


def claude(budget: BudgetConfig, calls: list[Any]) -> AnthropicModel:
    def handler(request: Any) -> Any:
        calls.append(request)
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"},
            content=sse(['{"kind":"done","summary":"nothing to do"}\n']),
        )  # fmt: skip

    client = anthropic.AsyncAnthropic(
        api_key="test-key-not-real", max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )  # fmt: skip
    return AnthropicModel(client=client, budget=budget)


async def drive(rt: Runtime, clock: FakeClock, seconds: float) -> None:
    await rt.build()
    rt.stop_when(task_done(rt))
    task = asyncio.create_task(rt.run(max_duration_s=seconds))
    while not task.done():
        await clock.advance(0.02)
        await asyncio.sleep(0)
    assert task.result().ok


@pytest.mark.asyncio
async def test_claude_plan_runs_and_usage_is_audited() -> None:
    clock, calls = FakeClock(), list[Any]()
    model = claude(BudgetConfig(max_usd=1.0), calls)
    rt = Runtime(
        RuntimeConfig(instruction="check the page", offload=False), clock=clock, model=model
    )
    await drive(rt, clock, 10)
    assert len(calls) == 1
    assert [e.data["action"] for e in rt.bus.events(EventKind.ACTION_EXECUTED)] == ["done"]
    usage = [r for r in rt.audit.records if r["event"] == "model_usage"]
    assert usage and usage[0]["requests"] == 1 and usage[0]["model"] == "claude-opus-5-5"
    assert usage[0]["estimated_cost_usd"] > 0


@pytest.mark.asyncio
async def test_exhausted_budget_fails_loudly_and_never_falls_back() -> None:
    clock, calls = FakeClock(), list[Any]()
    model = claude(BudgetConfig(max_usd=1e-6), calls)  # cannot afford one request
    rt = Runtime(
        RuntimeConfig(instruction="search for cats", offload=False), clock=clock, model=model
    )
    await drive(rt, clock, 3)
    assert calls == []  # nothing was sent
    failed = list(rt.bus.events(EventKind.INFERENCE_FAILED))
    assert failed and "budget" in str(failed[0].data["error"])
    assert list(rt.bus.events(EventKind.ACTION_EXECUTED)) == []  # no mock plan executed
    assert rt.model is model  # still the real adapter: no substitution
