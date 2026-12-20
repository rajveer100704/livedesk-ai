from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import replace

import pytest

from livedesk.actions.schemas import ActionProposal, Click
from livedesk.core.buffers import LatestFrameBuffer
from livedesk.core.clock import FakeClock
from livedesk.core.events import EventBus, EventKind
from livedesk.core.intent import IntentManager
from livedesk.core.metrics import Count, MetricsRegistry, Stage
from livedesk.core.state import AppState, OperatingMode, SessionState
from livedesk.inference.mock import DeterministicMockModel, Fault, LatencyProfile
from livedesk.pipelines.infer import InferenceConfig, InferenceLoop
from livedesk.pipelines.observe import Observation, ObserveConfig, ObserveLoop
from livedesk.safety.controller import SafetyController
from livedesk.sandbox import site

SEARCH = "search for machine learning courses"


class FakeSink:
    def __init__(self) -> None:
        self.proposals: list[ActionProposal] = []
        self.open: set[str] = set()

    def submit(self, proposal: ActionProposal) -> None:
        self.proposals.append(proposal)
        self.open.add(proposal.action_id)

    def outstanding(self, intent_version: int) -> int:
        # like the real queue: proposals of other intent versions are dropped
        return sum(
            1
            for p in self.proposals
            if p.action_id in self.open and p.intent_version == intent_version
        )


class Rig:
    def __init__(self, faults: Sequence[Fault] = ()) -> None:
        self.clock = FakeClock()
        self.bus = EventBus(self.clock)
        self.metrics = MetricsRegistry(self.clock)
        self.state = AppState(SessionState("s1", 0), mode=OperatingMode.APPROVAL)
        self.intent = IntentManager(self.state.intent.claim_writer("intent"), self.clock, self.bus)
        self.safety = SafetyController(self.state.safety.claim_writer("safety"), self.bus)
        self.surface = site.make_surface(self.clock)
        self.buffer: LatestFrameBuffer[Observation] = LatestFrameBuffer(self.metrics)
        self.observe = ObserveLoop(
            self.clock, self.surface, self.buffer, self.state.screen.claim_writer("observe"),
            self.bus, self.metrics, ObserveConfig(offload=False, min_interval_s=0.05,
                                                  max_interval_s=0.2),
        )  # fmt: skip
        self.model = DeterministicMockModel(
            self.clock, profile=LatencyProfile(ttft_s=0.3, per_action_s=0.1), faults=faults
        )
        self.sink = FakeSink()
        self.loop = InferenceLoop(
            self.clock, self.model, self.buffer, self.sink,
            self.state.agent.claim_writer("inference"), self.state.intent, self.state.screen,
            self.state.safety, self.bus, self.metrics, viewport=self.surface.viewport,
            config=InferenceConfig(offload=False, first_token_timeout_s=1.0,
                                   total_timeout_s=3.0, retry_backoff_s=0.2),
        )  # fmt: skip
        self.intent.on_supersede(lambda state, reason: self._supersede())
        self.tasks: list[asyncio.Task[None]] = []

    def _supersede(self) -> None:
        self.loop.cancel_inflight("superseded")

    async def __aenter__(self) -> Rig:
        self.tasks = [asyncio.create_task(self.observe.run()), asyncio.create_task(self.loop.run())]
        await self.clock.advance(0.0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def finish_all(self) -> None:
        """Pretend the executor ran every open proposal."""
        for p in self.sink.proposals:
            if p.action_id in self.sink.open:
                self.sink.open.discard(p.action_id)
                self.bus.publish(
                    EventKind.ACTION_EXECUTED, intent_version=p.intent_version,
                    action_id=p.action_id, action=p.describe(),
                )  # fmt: skip


@pytest.mark.asyncio
async def test_streams_proposals_early_with_freshness_metadata() -> None:
    async with Rig() as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(0.3)  # TTFT: the first action is already submitted
        assert [p.kind for p in r.sink.proposals] == ["click"]
        assert r.bus.first(EventKind.INFERENCE_COMPLETED) is None  # still streaming
        await r.clock.advance(0.2)
        assert [p.kind for p in r.sink.proposals] == ["click", "type_text", "press_key"]
        first = r.sink.proposals[0]
        assert isinstance(first.action, Click) and first.expected_label == "Search"
        assert first.intent_version == 1 and first.region is not None
        assert first.surface.locator == site.SEARCH and first.source_frame_id >= 1
        assert r.metrics.latency(Stage.INFERENCE_FIRST_ACTION).count == 1
        assert r.state.agent.get().last_ttft_ms == pytest.approx(300.0)


@pytest.mark.asyncio
async def test_unchanged_screen_suppresses_inference() -> None:
    async with Rig() as r:
        r.intent.set_instruction("open my calendar")
        await r.clock.advance(1.0)
        assert len(r.model.calls) == 1
        r.finish_all()  # a new action result is a reason to look again...
        await r.clock.advance(1.0)
        assert len(r.model.calls) == 2
        calls = len(r.model.calls)
        r.sink.open.clear()  # nothing outstanding, and no new results from here on
        for _ in range(5):
            r.loop.poke()
            await r.clock.advance(0.5)
        assert len(r.model.calls) == calls  # ...but an unchanged screen is not
        assert r.metrics.counter(Count.INFERENCE_REQUESTS).value == calls
        assert r.state.agent.get().suppressed >= 5
        assert r.bus.first(EventKind.INFERENCE_SUPPRESSED, reason="unchanged") is not None


@pytest.mark.asyncio
async def test_waits_for_outstanding_actions_then_a_post_action_frame() -> None:
    async with Rig() as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(1.0)
        await r.surface.click(100, 140)  # actually change the surface
        await r.clock.advance(1.0)
        assert len(r.model.calls) == 1  # actions still outstanding: no new plan
        r.finish_all()
        await r.clock.advance(1.0)
        assert len(r.model.calls) == 2
        second = r.model.calls[1]
        assert second.history and second.history[0].startswith("click(")
        frame_at_request = second.frame_id
        done = r.bus.first(EventKind.ACTION_EXECUTED)
        assert done is not None
        fe = r.bus.first(EventKind.FRAME_CAPTURED, frame_id=frame_at_request)
        assert fe is not None and fe.t_ns >= done.t_ns


@pytest.mark.asyncio
async def test_new_intent_cancels_inflight_request() -> None:
    async with Rig() as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(0.1)  # request in flight, no token yet
        r.intent.set_instruction("open my calendar")
        await r.clock.advance(0.0)
        assert r.model.cancelled == 1
        assert r.bus.first(EventKind.INFERENCE_CANCELLED, intent_version=1) is not None
        await r.clock.advance(0.5)
        assert [p.intent_version for p in r.sink.proposals] == [2]
        assert r.sink.proposals[0].expected_label == "Calendar"


@pytest.mark.asyncio
async def test_diverging_partial_cancels_inflight_request() -> None:
    async with Rig() as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(0.35)  # first action already proposed
        r.intent.speech_started()
        r.intent.partial("actually no open my calendar")
        await r.clock.advance(0.0)
        assert r.model.cancelled == 1
        assert len(r.sink.proposals) == 1  # nothing more from the obsolete stream


@pytest.mark.asyncio
async def test_first_token_timeout_retries_then_succeeds() -> None:
    async with Rig(faults=["hang"]) as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(1.0)  # TTFT timeout
        assert r.bus.first(EventKind.INFERENCE_RETRY, reason="timeout") is not None
        await r.clock.advance(0.2 + 0.6)
        assert len(r.model.calls) == 2 and r.model.calls[1].attempt == 1
        assert len(r.sink.proposals) == 3


@pytest.mark.asyncio
async def test_retries_are_bounded_and_loop_does_not_spin() -> None:
    async with Rig(faults=["hang", "transient", "hang"]) as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(10.0)
        assert len(r.model.calls) == 3
        failed = r.bus.first(EventKind.INFERENCE_FAILED)
        assert failed is not None and failed.data["attempts"] == 3
        assert r.state.agent.get().failures == 1
        await r.clock.advance(10.0)
        assert len(r.model.calls) == 3  # waits for a real trigger, no hot retry loop
        r.intent.set_instruction("open my calendar")
        await r.clock.advance(1.0)
        assert len(r.model.calls) == 4  # a new trigger works


@pytest.mark.asyncio
async def test_fatal_error_is_not_retried() -> None:
    async with Rig(faults=["fatal"]) as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(2.0)
        assert len(r.model.calls) == 1
        failed = r.bus.first(EventKind.INFERENCE_FAILED)
        assert failed is not None and "fatal" in str(failed.data["error"])


@pytest.mark.asyncio
async def test_malformed_lines_reported_valid_actions_kept() -> None:
    async with Rig(faults=["malformed"]) as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(1.0)
        reasons = [e.data["reason"] for e in r.bus.events(EventKind.PARSE_ERROR)]
        assert reasons == ["invalid_json", "invalid_action"]
        assert len(r.sink.proposals) == 3 and len(r.model.calls) == 1


@pytest.mark.asyncio
async def test_truncated_stream_keeps_complete_actions_only() -> None:
    async with Rig(faults=["truncate"]) as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(1.0)
        assert [p.kind for p in r.sink.proposals] == ["click"]
        assert r.bus.first(EventKind.PARSE_ERROR, reason="truncated") is not None


@pytest.mark.asyncio
async def test_no_inference_while_estop_latched_or_held() -> None:
    async with Rig() as r:
        r.safety.emergency_stop("test")
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(2.0)
        assert r.model.calls == []
        r.safety.reset()
        r.intent.speech_started()
        await r.clock.advance(1.0)
        assert r.model.calls == []  # dispatch held while the user talks
        r.intent.speech_ended()
        await r.clock.advance(3.0)
        assert len(r.model.calls) == 1


@pytest.mark.asyncio
async def test_done_action_marks_task_complete() -> None:
    async with Rig() as r:
        await r.surface.navigate(site.CALENDAR)
        r.observe.poke()
        await r.clock.advance(0.0)  # a frame of the calendar page exists
        r.intent.set_instruction("open my calendar")
        await r.clock.advance(1.0)
        assert [p.kind for p in r.sink.proposals][-1] == "done"
        r.bus.publish(EventKind.TASK_COMPLETED, intent_version=1)
        r.finish_all()
        await r.clock.advance(2.0)
        calls = len(r.model.calls)
        site.open_modal(r.surface)  # screen changes, but the task is done
        await r.clock.advance(2.0)
        assert len(r.model.calls) == calls
        assert replace(r.state.agent.get()).task_done_version == 1


@pytest.mark.asyncio
async def test_partially_delivered_plan_is_never_retried() -> None:
    """Regression: retrying after a stall re-proposed already queued actions."""
    async with Rig(faults=["stall"]) as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(5.0)
        assert len(r.model.calls) == 1
        assert [p.kind for p in r.sink.proposals] == ["click"]  # no duplicate click
        failed = r.bus.first(EventKind.INFERENCE_FAILED)
        assert failed is not None and "after 1 action" in str(failed.data["error"])
        r.finish_all()
        await r.clock.advance(1.0)
        assert len(r.model.calls) == 2  # re-plans from the post-action screen


@pytest.mark.asyncio
async def test_frame_whose_capture_straddles_an_action_is_not_used() -> None:
    """Regression (C15): a capture that *started* before the last action finished can
    show the old screen even though it completes after the action. The next plan must
    be made from a frame that started capturing after the action."""
    from livedesk.adapters.screen.base import Capture

    async with Rig() as r:
        surface = r.surface

        in_flight: list[int] = []

        async def sampled_at_start() -> Capture:  # content fixed when the grab starts
            cap = Capture(surface.render(), surface.identity(), 1.0, surface.snapshot_elements())
            in_flight.append(1)
            try:
                await r.clock.sleep(0.1)
            finally:
                in_flight.pop()
            return cap

        surface.capture = sampled_at_start  # type: ignore[method-assign]
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(1.0)
        assert len(r.model.calls) == 1 and len(r.sink.proposals) == 3
        r.observe.poke()
        while not in_flight:  # a grab is in flight...
            await r.clock.advance(0.01)
        q = surface.get("q").bbox.center  # ...when the plan's actions land
        await surface.click(*q)
        await surface.type_text("machine learning courses")
        await surface.press_key("Enter")
        assert surface.url == site.RESULTS
        r.finish_all()
        await r.clock.advance(1.5)
        assert len(r.model.calls) == 2
        assert r.model.calls[1].url == site.RESULTS  # not the pre-action search page
        assert r.sink.proposals[-1].kind == "done"


@pytest.mark.asyncio
async def test_rejected_actions_do_not_make_inference_wait_for_a_new_frame() -> None:
    """Regression (C20): when a correction superseded a plan, the executor rejected the
    old plan's queued actions (STALE_INTENT), and inference treated each rejection like
    an action that had changed the screen. It then waited for a frame captured after the
    rejection, up to one observe interval (~300 ms measured in the interruption
    benchmark). A rejected action never touched the screen; the latest frame is valid."""
    async with Rig() as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(1.0)
        assert len(r.model.calls) == 1 and len(r.sink.proposals) == 3
        observe = r.tasks[0]
        observe.cancel()  # from here on no new frame will ever arrive
        await asyncio.gather(observe, return_exceptions=True)
        r.intent.set_instruction("open my calendar")  # the correction commits...
        for p in r.sink.proposals:  # ...and the executor drops the superseded plan
            r.sink.open.discard(p.action_id)
            r.bus.publish(
                EventKind.ACTION_REJECTED, intent_version=p.intent_version,
                action_id=p.action_id, action=p.describe(), reason="STALE_INTENT",
            )  # fmt: skip
        await r.clock.advance(0.05)
        assert len(r.model.calls) == 2, "inference waited for a frame after a rejection"
        assert r.model.calls[1].intent_version == 2


@pytest.mark.asyncio
async def test_failed_action_still_requires_a_post_action_frame() -> None:
    """A failed action may have partly actuated (a timeout mid-typing), so it still
    gates the next plan on a frame captured after it, like an executed one."""
    async with Rig() as r:
        r.intent.set_instruction(SEARCH)
        await r.clock.advance(1.0)
        observe = r.tasks[0]
        observe.cancel()
        await asyncio.gather(observe, return_exceptions=True)
        p = r.sink.proposals[0]
        r.sink.open.clear()
        r.bus.publish(
            EventKind.ACTION_FAILED, intent_version=p.intent_version,
            action_id=p.action_id, action=p.describe(), reason="TimeoutError",
        )  # fmt: skip
        await r.clock.advance(1.0)
        assert len(r.model.calls) == 1  # no post-failure frame: no new plan
