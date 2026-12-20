from __future__ import annotations

import asyncio
from typing import Any

import pytest

from livedesk.actions.schemas import MODEL_ACTION, ActionProposal
from livedesk.core.buffers import LatestFrameBuffer
from livedesk.core.clock import FakeClock
from livedesk.core.events import EventBus, EventKind
from livedesk.core.frames import SurfaceIdentity
from livedesk.core.intent import IntentManager
from livedesk.core.metrics import MetricsRegistry
from livedesk.core.state import AppState, OperatingMode, SessionState
from livedesk.pipelines.execute import ExecutionConfig, ExecutionLoop
from livedesk.pipelines.infer import make_proposal
from livedesk.pipelines.observe import Observation, ObserveConfig, ObserveLoop
from livedesk.safety.approvals import ApprovalBroker
from livedesk.safety.audit import AuditLog
from livedesk.safety.controller import SafetyController
from livedesk.sandbox import site


def proposal_for(request_id: str, *, version: int = 1) -> ActionProposal:
    """A minimal proposal (no frame); used where only identity/version matter."""
    return ActionProposal(
        action_id=f"{request_id}.0",
        action=MODEL_ACTION.validate_python({"kind": "scroll", "dy": 1}),
        intent_version=version, request_id=request_id, index=0, source_frame_id=1,
        source_captured_at_ns=0, surface=SurfaceIdentity("t", "t", "sandbox://x"),
        proposed_at_ns=0,
    )  # fmt: skip


class Rig:
    def __init__(
        self,
        mode: OperatingMode = OperatingMode.CONTROLLED_AUTONOMOUS,
        start: str = site.SEARCH,
        action_latency_s: float = 0.0,
    ) -> None:
        self.clock = FakeClock()
        self.bus = EventBus(self.clock)
        self.metrics = MetricsRegistry(self.clock)
        self.state = AppState(SessionState("s", 0), mode=mode)
        self.intent = IntentManager(self.state.intent.claim_writer("intent"), self.clock, self.bus)
        self.safety = SafetyController(self.state.safety.claim_writer("safety"), self.bus)
        self.surface = site.make_surface(self.clock, start, action_latency_s=action_latency_s)
        self.buffer: LatestFrameBuffer[Observation] = LatestFrameBuffer(self.metrics)
        self.observe = ObserveLoop(
            self.clock, self.surface, self.buffer, self.state.screen.claim_writer("observe"),
            self.bus, self.metrics,
            ObserveConfig(offload=False, min_interval_s=0.05, max_interval_s=0.2),
        )  # fmt: skip
        self.approvals = ApprovalBroker(self.clock, self.bus, timeout_s=10)
        self.audit = AuditLog(self.clock, session_id="s")
        self.loop = ExecutionLoop(
            self.clock, self.surface, self.buffer, self.state.execution.claim_writer("execute"),
            self.state.intent, self.state.safety, self.bus, self.metrics, self.approvals,
            self.audit, on_actuated=lambda: self.observe.poke(expect_change=True),
            request_view=self.observe.poke, config=ExecutionConfig(action_timeout_s=2.0),
        )  # fmt: skip
        self.safety.on_emergency_stop("execute", self.loop.emergency_stop)
        self.tasks: list[asyncio.Task[None]] = []
        self.n = 0

    async def __aenter__(self) -> Rig:
        self.intent.set_instruction("test task")
        self.tasks = [asyncio.create_task(self.observe.run()), asyncio.create_task(self.loop.run())]
        await self.clock.advance(0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def propose(self, action: dict[str, Any], *, version: int | None = None) -> ActionProposal:
        """Plan against the latest captured frame, exactly as inference does."""
        frame = self.buffer.peek_latest()
        assert frame is not None
        self.n += 1
        return make_proposal(
            MODEL_ACTION.validate_python(action), frame, request_id=f"r{self.n}", index=0,
            intent_version=version or self.state.intent.get().committed_version,
            now_ns=self.clock.now_ns(),
        )  # fmt: skip

    async def click_el(self, element_id: str, **kw: Any) -> ActionProposal:
        (info,) = await self.surface.query(f"#{element_id}")
        x, y = info.bbox.center
        p = self.propose({"kind": "click", "x": x, "y": y}, **kw)
        return p

    def reasons(self) -> list[object]:
        return [e.data["reason"] for e in self.bus.events(EventKind.ACTION_REJECTED)]

    def clicks(self) -> list[str | None]:
        return [h.target for h in self.surface.history if h.kind == "click"]


@pytest.mark.asyncio
async def test_search_plan_executes_in_order_and_is_audited() -> None:
    async with Rig() as r:
        for a in (await r.click_el("q"), r.propose({"kind": "type_text", "text": "ml"}),
                  r.propose({"kind": "press_key", "key": "Enter"})):  # fmt: skip
            r.loop.submit(a)
        await r.clock.advance(1.0)
        assert r.surface.url == site.RESULTS and r.reasons() == []
        assert [h.kind for h in r.surface.history] == ["click", "type", "key"]
        st = r.state.execution.get()
        assert st.executed == 3 and st.queued == 0 and st.in_actuation == ()
        assert [x["event"] for x in r.audit.records] == ["executed"] * 3


@pytest.mark.asyncio
async def test_stale_click_under_new_modal_is_rejected() -> None:
    """TEST 4: the button was visible when planned; a modal then covered it."""
    async with Rig() as r:
        p = await r.click_el("go")
        site.open_modal(r.surface)
        r.observe.poke()
        await r.clock.advance(0.0)
        r.loop.submit(p)
        await r.clock.advance(1.0)
        assert r.reasons() == ["TARGET_CHANGED"]
        assert r.clicks() == []  # nothing was clicked


@pytest.mark.asyncio
async def test_occlusion_caught_by_hit_test_even_without_a_new_frame() -> None:
    async with Rig() as r:
        p = await r.click_el("go")
        site.open_modal(r.surface)  # no capture yet: the latest frame still shows the button
        r.loop.submit(p)
        await r.clock.advance(1.0)
        assert r.reasons() == ["TARGET_OCCLUDED"]
        assert r.clicks() == []


@pytest.mark.asyncio
async def test_unrelated_change_elsewhere_does_not_invalidate() -> None:
    async with Rig() as r:
        p = await r.click_el("calendar-link")
        r.surface.get("title").label = "LiveDesk Sandbox Search (updated)"  # far away
        r.observe.poke()
        await r.clock.advance(0.0)
        r.loop.submit(p)
        await r.clock.advance(1.0)
        assert r.reasons() == [] and r.surface.url == site.CALENDAR


@pytest.mark.asyncio
async def test_navigation_between_planning_and_execution_is_rejected() -> None:
    async with Rig() as r:
        p = await r.click_el("news-link")
        await r.surface.navigate(site.CALENDAR)
        r.observe.poke()
        await r.clock.advance(0)
        r.loop.submit(p)
        await r.clock.advance(1.0)
        assert r.reasons() == ["SURFACE_CHANGED"]


@pytest.mark.parametrize("decision", ["approve", "deny", "timeout"])
@pytest.mark.asyncio
async def test_dangerous_click_requires_approval(decision: str) -> None:
    """TEST 9."""
    async with Rig(start=site.DANGER) as r:
        r.loop.submit(await r.click_el("delete"))
        await r.clock.advance(0.1)
        req = r.bus.first(EventKind.APPROVAL_REQUESTED)
        assert req is not None and "Delete all files" in str(req.data["reasons"])
        assert r.state.execution.get().awaiting_approval == (req.action_id,)
        assert r.clicks() == []  # nothing happens while waiting
        if decision == "approve":
            r.approvals.decide(str(req.action_id), True)
        elif decision == "deny":
            r.approvals.decide(str(req.action_id), False)
        await r.clock.advance(11.0)
        if decision == "approve":
            assert r.clicks() == ["delete"] and r.surface.vars.get("clicked:delete") == "1"
            ev = r.bus.first(EventKind.ACTION_ADMITTED)
            assert ev is not None and ev.data["approved_by"] == "user"
        else:
            assert r.clicks() == [] and r.reasons() == ["APPROVAL_DENIED"]
        assert r.state.execution.get().awaiting_approval == ()
        assert any(x["event"] == "approval" for x in r.audit.records)


@pytest.mark.asyncio
async def test_approval_mode_gates_every_action_and_observe_only_blocks_all() -> None:
    async with Rig(mode=OperatingMode.APPROVAL) as r:
        r.loop.submit(await r.click_el("news-link"))
        await r.clock.advance(0.1)
        assert r.bus.first(EventKind.APPROVAL_REQUESTED) is not None
    async with Rig(mode=OperatingMode.OBSERVE_ONLY) as r:
        r.loop.submit(await r.click_el("news-link"))
        await r.clock.advance(0.5)
        assert r.reasons() == ["OBSERVE_ONLY"] and r.clicks() == []


@pytest.mark.asyncio
async def test_forbidden_actions_never_run() -> None:
    async with Rig(start=site.LOGIN) as r:
        r.loop.submit(await r.click_el("password"))
        r.loop.submit(r.propose({"kind": "type_text", "text": "hunter2"}))
        r.loop.submit(r.propose({"kind": "navigate", "url": "https://evil.example/"}))
        await r.clock.advance(1.0)
        assert r.reasons() == ["FORBIDDEN", "FORBIDDEN"]
        assert r.surface.get("password").value == ""
        assert r.bus.first(EventKind.APPROVAL_REQUESTED) is None  # no way to approve


@pytest.mark.asyncio
async def test_emergency_stop_cancels_actuation_and_purges_queue() -> None:
    """TEST 10."""
    async with Rig(action_latency_s=1.0) as r:
        r.loop.submit(await r.click_el("q"))
        r.loop.submit(r.propose({"kind": "type_text", "text": "x"}))
        r.loop.submit(r.propose({"kind": "press_key", "key": "Enter"}))
        await r.clock.advance(0.5)  # first click is actuating
        assert r.state.execution.get().in_actuation != ()
        r.safety.emergency_stop("user pressed stop")
        await r.clock.advance(0.0)
        assert r.state.execution.get().in_actuation == () and r.state.execution.get().queued == 0
        cancelled = [e.data["reason"] for e in r.bus.events(EventKind.ACTION_CANCELLED)]
        assert len(cancelled) == 3  # two purged + the in-flight one
        await r.clock.advance(5.0)
        assert r.surface.history == []  # the click never completed
        r.loop.submit(r.propose({"kind": "scroll", "dy": 10}))
        await r.clock.advance(0.5)
        assert r.reasons() == ["EMERGENCY_STOP"]


@pytest.mark.asyncio
async def test_hold_waits_then_executes_and_spoken_stop_rejects() -> None:
    async with Rig() as r:
        r.intent.speech_started()
        r.loop.submit(await r.click_el("news-link"))
        await r.clock.advance(1.0)
        assert r.clicks() == [] and r.reasons() == []  # waiting, not rejected
        r.intent.speech_ended()
        await r.clock.advance(2.0)  # grace period passes, hold expires (no tick needed)
        assert r.clicks() == ["news-link"]
    async with Rig() as r:
        r.intent.speech_started()
        r.loop.submit(await r.click_el("news-link"))
        await r.clock.advance(0.5)
        r.intent.final("stop")
        await r.clock.advance(1.0)
        assert r.clicks() == []
        assert r.reasons() == ["STALE_INTENT"]  # the stop committed a new version


@pytest.mark.asyncio
async def test_new_intent_purges_old_proposals_and_rejects_late_ones() -> None:
    async with Rig() as r:
        r.intent.speech_started()  # hold so that proposals stay queued
        old = [await r.click_el("news-link"), r.propose({"kind": "scroll", "dy": 5})]
        for p in old:
            r.loop.submit(p)
        await r.clock.advance(0.2)
        r.intent.set_instruction("open my calendar")  # version 2
        await r.clock.advance(0.0)
        assert r.state.execution.get().queued == 0
        late = r.propose({"kind": "scroll", "dy": 5}, version=1)
        r.loop.submit(late)
        r.loop.submit(late)  # duplicate id
        await r.clock.advance(3.0)
        assert r.clicks() == []
        # the in-progress old click is rejected at its gate; the late one on submit
        assert r.reasons() == ["STALE_INTENT", "STALE_INTENT", "DUPLICATE"]
        assert r.loop.outstanding(1) == 0


@pytest.mark.asyncio
async def test_done_publishes_task_completed_and_failures_are_reported() -> None:
    async with Rig() as r:
        r.loop.submit(r.propose({"kind": "done", "summary": "ok"}))
        await r.clock.advance(0.1)
        assert r.bus.first(EventKind.TASK_COMPLETED, summary="ok") is not None

        async def broken(x: float, y: float) -> None:
            raise RuntimeError("element detached")

        r.surface.click = broken  # type: ignore[method-assign]
        r.loop.submit(await r.click_el("news-link"))
        await r.clock.advance(0.5)
        failed = r.bus.first(EventKind.ACTION_FAILED)
        assert failed is not None and failed.data["reason"] == "ADAPTER_ERROR"
        assert r.state.execution.get().failed == 1


@pytest.mark.asyncio
async def test_hung_actuation_times_out() -> None:
    async with Rig(action_latency_s=30.0) as r:
        r.loop.submit(r.propose({"kind": "scroll", "dy": 10}))
        await r.clock.advance(2.5)
        failed = r.bus.first(EventKind.ACTION_FAILED)
        assert failed is not None and failed.data["reason"] == "TIMEOUT"
        assert r.state.execution.get().in_actuation == ()


@pytest.mark.parametrize("race", ["speech", "new_intent"])
@pytest.mark.asyncio
async def test_intent_change_during_validation_is_caught_at_admission(race: str) -> None:
    """The gate passed, then the user spoke (or changed the task) while the action was
    being validated. The atomic admission step must re-check and must not dispatch."""
    async with Rig() as r:
        real = r.surface.element_at
        fired = False

        async def racing_hit_test(x: float, y: float):  # type: ignore[no-untyped-def]
            nonlocal fired
            if not fired:
                fired = True
                if race == "speech":
                    r.intent.speech_started()
                else:
                    r.intent.set_instruction("something else entirely")
            return await real(x, y)

        r.surface.element_at = racing_hit_test  # type: ignore[method-assign]
        r.loop.submit(await r.click_el("news-link"))
        await r.clock.advance(0.5)
        assert fired and r.clicks() == []  # never dispatched while held / after supersession
        if race == "speech":
            r.intent.speech_ended()
            await r.clock.advance(2.0)
            assert r.clicks() == ["news-link"]  # resumes once the hold is released
        else:
            assert r.reasons() == ["STALE_INTENT"]


@pytest.mark.asyncio
async def test_proposal_planned_on_a_too_old_frame_is_rejected() -> None:
    """Stale frame: a plan made from a screenshot older than ``max_source_age_s``
    never runs, even though the screen has not changed since."""
    async with Rig() as r:
        stale = await r.click_el("news-link")
        await r.clock.advance(21.0)  # limit is 20 s
        r.loop.submit(stale)
        await r.clock.advance(0.5)
        assert r.reasons() == ["STALE_FRAME"] and r.clicks() == []
        r.loop.submit(await r.click_el("news-link"))  # a fresh plan of the same click runs
        await r.clock.advance(0.5)
        assert r.clicks() == ["news-link"]


@pytest.mark.asyncio
async def test_an_approval_applies_only_to_its_own_action_id() -> None:
    async with Rig(start=site.DANGER) as r:
        r.loop.submit(await r.click_el("delete"))
        await r.clock.advance(0.1)
        req = r.bus.first(EventKind.APPROVAL_REQUESTED)
        assert req is not None
        assert r.approvals.decide("r999.0", True) is False  # some other id
        assert r.approvals.decide(f"{req.action_id}x", True) is False
        await r.clock.advance(11.0)  # times out: a timeout is a denial
        assert r.clicks() == [] and r.reasons() == ["APPROVAL_DENIED"]
        assert r.approvals.decide(str(req.action_id), True) is False  # too late


@pytest.mark.asyncio
async def test_forbidden_action_cannot_be_approved_even_in_approval_mode() -> None:
    """APPROVAL mode asks before every action, but FORBIDDEN is decided first: no
    request is ever raised, and approving its id does nothing."""
    async with Rig(mode=OperatingMode.APPROVAL, start=site.LOGIN) as r:
        p = r.propose({"kind": "navigate", "url": "https://evil.example/"})
        r.loop.submit(p)
        await r.clock.advance(0.1)
        assert r.bus.first(EventKind.APPROVAL_REQUESTED) is None
        assert r.approvals.decide(p.action_id, True) is False
        await r.clock.advance(1.0)
        assert r.reasons() == ["FORBIDDEN"] and r.surface.url == site.LOGIN
