"""A model adapter that fails in an unexpected way must fail loudly, not silently."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from livedesk.core.clock import FakeClock
from livedesk.core.events import EventKind
from livedesk.inference.base import ModelEvent, ModelRequest
from livedesk.runtime import Runtime, RuntimeConfig


class Broken:
    """Raises a non-ModelError, like the SDK's TypeError when no credentials resolve."""

    name = "broken"

    def __init__(self) -> None:
        self.calls = 0

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        self.calls += 1
        raise TypeError("Could not resolve authentication method")
        yield  # pragma: no cover

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_unexpected_adapter_error_is_reported_and_the_loop_survives() -> None:
    clock, model = FakeClock(), Broken()
    rt = Runtime(
        RuntimeConfig(instruction="search for cats", offload=False), clock=clock, model=model
    )
    await rt.build()
    task = asyncio.create_task(rt.run(max_duration_s=4))
    for _ in range(50):
        await clock.advance(0.02)
    rt.instruct("open my calendar")  # the loop must still be alive to take a new request
    while not task.done():
        await clock.advance(0.02)
    assert task.result().ok
    failed = list(rt.bus.events(EventKind.INFERENCE_FAILED))
    assert len(failed) == 2 and "unexpected TypeError" in str(failed[0].data["error"])
    assert model.calls == 2
    assert rt.state.agent.get().last_error is not None
