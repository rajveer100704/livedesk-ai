"""The traditional sequential agent: the benchmark baseline (spec section 10).

    repeat:
        wait for an instruction (the latest committed transcript)
        capture a screenshot
        call the model and wait for the complete response
        validate each action (schema, permissions, risk on the live target)
        execute it
    until the model says done

It shares everything that is not architecture with the concurrent runtime:

* the surface, model and model configuration;
* the request format (`ModelRequest`, the same image encoding, the same history
  strings);
* the audio → VAD → STT → intent front end;
* the URL allowlist, risk classifier and approval broker;
* the event vocabulary, so both architectures are measured by the same code.

What it lacks is what the architecture adds:

* no continuous observation (one capture per cycle);
* no streaming dispatch (it waits for the whole plan);
* no freshness re-validation against a newer frame;
* no barge-in hold and no cancellation of an obsolete plan: a new instruction is
  read only at the top of the next cycle.

It still runs the safety policy (forbidden actions are rejected, sensitive ones
need approval), because the spec requires the same action permissions in both.
"""

from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass
from typing import Protocol

from livedesk.actions.schemas import (
    ACTUATING,
    ActionProposal,
    Click,
    Done,
    Navigate,
    PressKey,
    Scroll,
    TypeText,
    Wait,
    describe,
)
from livedesk.adapters.computer import ActionFailedError, ComputerActionAdapter, ElementInfo
from livedesk.adapters.screen.base import CaptureError, ScreenCaptureAdapter
from livedesk.core.cells import StateCell
from livedesk.core.clock import Clock
from livedesk.core.events import EventBus, EventKind
from livedesk.core.intent import IntentState
from livedesk.core.metrics import Count, MetricsRegistry, Stage
from livedesk.core.timeouts import with_timeout
from livedesk.inference.base import (
    ModelAdapter,
    ModelError,
    ModelRequest,
    StreamDone,
    TextDelta,
)
from livedesk.inference.parser import NdjsonActionParser, ParsedAction
from livedesk.perception.encode import encode_image
from livedesk.pipelines.infer import _element_at
from livedesk.safety.approvals import ApprovalBroker
from livedesk.safety.audit import AuditLog
from livedesk.safety.risk import PermissionManager, RiskClass, assess


class SurfaceAdapter(ScreenCaptureAdapter, ComputerActionAdapter, Protocol):
    """Both contracts on one object (the synthetic and the browser surfaces)."""


@dataclass(frozen=True, slots=True)
class BaselineConfig:
    max_image_side: int = 1280
    history_len: int = 8
    model_timeout_s: float = 15.0
    action_timeout_s: float = 5.0
    capture_timeout_s: float = 2.0  # same bound as the concurrent observer (ObserveConfig)
    max_cycles_per_instruction: int = 12
    offload: bool = True
    error_backoff_s: float = 0.05


class SequentialAgent:
    name = "sequential"

    def __init__(
        self,
        clock: Clock,
        surface: SurfaceAdapter,
        model: ModelAdapter,
        intent: StateCell[IntentState],
        bus: EventBus,
        metrics: MetricsRegistry,
        approvals: ApprovalBroker,
        audit: AuditLog,
        *,
        perms: PermissionManager,
        config: BaselineConfig | None = None,
    ) -> None:
        self._clock = clock
        self._surface = surface
        self._model = model
        self._intent = intent
        self._bus = bus
        self._metrics = metrics
        self._approvals = approvals
        self._audit = audit
        self._perms = perms
        self._cfg = config or BaselineConfig()
        self._ids = itertools.count(1)
        self._frames = itertools.count(1)
        self._history: list[str] = []
        self._changed = asyncio.Event()
        bus.add_listener(self._on_event)

    def _on_event(self, ev: object) -> None:
        if getattr(ev, "kind", None) is EventKind.INTENT_COMMITTED:
            self._changed.set()

    async def run(self) -> None:
        done_version = 0
        history_version = 0
        cycles = 0
        while True:
            st = self._intent.get()
            v = st.committed_version
            if v == 0 or v == done_version or st.is_stop or st.committed_text is None:
                self._changed.clear()
                await self._changed.wait()
                continue
            if v != history_version:
                self._history.clear()
                history_version, cycles = v, 0
            cycles += 1
            if cycles > self._cfg.max_cycles_per_instruction:
                done_version = v  # give up on this instruction
                continue
            try:
                if await self._cycle(v, st.committed_text):
                    done_version = v
            except (CaptureError, TimeoutError, ModelError) as exc:
                # A failed screenshot or model call fails this cycle only; the next cycle
                # starts over from a new screenshot. The concurrent loops tolerate the
                # same faults, and a baseline that died on them would be a strawman.
                self._metrics.counter(f"sequential.cycle_errors.{type(exc).__name__}").inc()
                kind = (
                    EventKind.CAPTURE_FAULT
                    if isinstance(exc, CaptureError)
                    else EventKind.INFERENCE_FAILED
                )
                self._bus.publish(kind, intent_version=v, error=repr(exc)[:300])
                await self._clock.sleep(self._cfg.error_backoff_s)

    async def _cycle(self, version: int, instruction: str) -> bool:
        """One capture → model → validate → execute cycle. True when the model said done."""
        clock = self._clock
        # 1. capture
        t_cap = clock.now_ns()
        try:
            cap = await with_timeout(clock, self._surface.capture(), self._cfg.capture_timeout_s)
        except TimeoutError as exc:
            # Chromium can stall a screenshot across a page load. The concurrent observer
            # bounds every capture the same way; without it this loop waited forever.
            raise CaptureError(f"capture timed out after {self._cfg.capture_timeout_s} s") from exc
        captured_at = clock.now_ns()
        frame_id = next(self._frames)
        self._metrics.latency(Stage.OBSERVE_CAPTURE).record_interval(t_cap, captured_at)
        self._metrics.counter(Count.FRAMES_RECEIVED).inc()
        self._metrics.counter(Count.FRAMES_CONSUMED).inc()
        self._bus.publish(EventKind.FRAME_CAPTURED, frame_id=frame_id)
        # 2. model call, waiting for the complete response
        image = (
            await asyncio.to_thread(encode_image, cap.image, max_side=self._cfg.max_image_side)
            if self._cfg.offload
            else encode_image(cap.image, max_side=self._cfg.max_image_side)
        )
        rid = f"s{next(self._ids)}"
        req = ModelRequest(
            request_id=rid,
            instruction=instruction,
            intent_version=version,
            frame_id=frame_id,
            url=cap.surface.locator,
            viewport=self._surface.viewport(),
            image=image,
            elements=cap.elements,
            history=tuple(self._history),
        )
        actions = await with_timeout(clock, self._call_model(req), self._cfg.model_timeout_s)
        # 3-4. validate and execute each action, in order
        for parsed in actions:
            act = parsed.action
            proposal = ActionProposal(
                action_id=f"{rid}.{parsed.index}",
                action=act,
                intent_version=version,
                request_id=rid,
                index=parsed.index,
                source_frame_id=frame_id,
                source_captured_at_ns=captured_at,
                surface=cap.surface,
                proposed_at_ns=clock.now_ns(),
                region=None,
                expected_label=_expected_label(cap.elements, act),
            )
            if isinstance(act, Done):
                self._executed(proposal, "done", clock.now_ns())
                self._bus.publish(
                    EventKind.TASK_COMPLETED, intent_version=version, summary=act.summary
                )
                return True
            if isinstance(act, Wait):
                await clock.sleep(act.seconds)
                self._executed(proposal, "waited", clock.now_ns())
                continue
            await self._validate_and_execute(proposal)
        return False

    async def _call_model(self, req: ModelRequest) -> list[ParsedAction]:
        clock = self._clock
        parser = NdjsonActionParser()
        sent = clock.now_ns()
        self._metrics.counter(Count.INFERENCE_REQUESTS).inc()
        self._bus.publish(
            EventKind.INFERENCE_STARTED,
            intent_version=req.intent_version,
            request_id=req.request_id,
            frame_id=req.frame_id,
            attempt=0,
            model=self._model.name,
        )
        text: list[str] = []
        first = True
        done: StreamDone | None = None
        async for ev in self._model.stream(req):
            if first:
                first = False
                ttft = clock.now_ns() - sent
                self._metrics.latency(Stage.INFERENCE_TTFT).record_ns(ttft)
                self._bus.publish(
                    EventKind.INFERENCE_FIRST_TOKEN,
                    intent_version=req.intent_version,
                    request_id=req.request_id,
                    ttft_ms=round(ttft / 1e6, 3),
                )
            if isinstance(ev, TextDelta):
                text.append(ev.text)
            elif isinstance(ev, StreamDone):
                done = ev
        self._metrics.latency(Stage.INFERENCE_COMPLETION).record_interval(sent, clock.now_ns())
        # parse only once the complete response is in (the baseline's defining property)
        parsed = [p for p in parser.feed("".join(text)) if isinstance(p, ParsedAction)]
        parsed += [p for p in parser.finish() if isinstance(p, ParsedAction)]
        self._bus.publish(
            EventKind.INFERENCE_COMPLETED,
            intent_version=req.intent_version,
            request_id=req.request_id,
            actions=len(parsed),
            issues=parser.issues,
            stop_reason=done.stop_reason if done else "eof",
            input_tokens=done.input_tokens if done else 0,
            output_tokens=done.output_tokens if done else 0,
        )
        for p in parsed:
            self._bus.publish(
                EventKind.ACTION_PROPOSED,
                intent_version=req.intent_version,
                request_id=req.request_id,
                action_id=f"{req.request_id}.{p.index}",
                action=describe(p.action),
                index=p.index,
            )
        return parsed

    async def _validate_and_execute(self, p: ActionProposal) -> None:
        clock = self._clock
        act = p.action
        t0 = clock.now_ns()
        surface = self._surface
        target: ElementInfo | None = None
        if isinstance(act, Click):
            target = await surface.element_at(act.x, act.y)
        focused = await surface.focused() if isinstance(act, TypeText | PressKey) else None
        risk = assess(
            act,
            target=target,
            focused=focused,
            current_url=surface.identity().locator,
            perms=self._perms,
        )
        self._metrics.latency(Stage.ACTION_VALIDATION).record_interval(t0, clock.now_ns())
        if risk.risk is RiskClass.FORBIDDEN:
            self._rejected(p, "FORBIDDEN", "; ".join(risk.reasons))
            return
        if risk.risk is RiskClass.SENSITIVE:
            outcome = await self._approvals.request(p, risk.reasons)
            if not outcome.approved:
                self._rejected(p, "APPROVAL_DENIED", outcome.by)
                return
        assert act.kind in ACTUATING
        started = clock.now_ns()
        try:
            await with_timeout(clock, self._actuate(act), self._cfg.action_timeout_s)
        except (ActionFailedError, TimeoutError) as exc:
            self._history_add(p, f"failed ({type(exc).__name__})")
            self._bus.publish(
                EventKind.ACTION_FAILED,
                intent_version=p.intent_version,
                request_id=p.request_id,
                action_id=p.action_id,
                action=p.describe(),
                reason=type(exc).__name__,
            )
            return
        self._metrics.latency(Stage.ACTION_EXECUTION).record_interval(started, clock.now_ns())
        self._executed(p, "executed", started)

    async def _actuate(self, act: object) -> None:
        s = self._surface
        match act:
            case Click(x=x, y=y):
                await s.click(x, y)
            case TypeText(text=text):
                await s.type_text(text)
            case PressKey(key=key):
                await s.press_key(key)
            case Scroll(dy=dy):
                await s.scroll(0, dy)
            case Navigate(url=url):
                if not self._perms.url_allowed(url):
                    raise ActionFailedError(f"navigation outside the allowlist: {url}")
                await s.navigate(url)
            case _:
                raise AssertionError(act)

    def _history_add(self, p: ActionProposal, outcome: str) -> None:
        self._history.append(f"{p.describe()} -> {outcome}")
        del self._history[: -self._cfg.history_len]

    def _executed(self, p: ActionProposal, result: str, started_ns: int) -> None:
        ms = (self._clock.now_ns() - started_ns) / 1e6
        self._history_add(p, "ok")
        self._bus.publish(
            EventKind.ACTION_EXECUTED,
            intent_version=p.intent_version,
            frame_id=p.source_frame_id,
            request_id=p.request_id,
            action_id=p.action_id,
            action=p.describe(),
            result=result,
            latency_ms=round(ms, 3),
            action_kind=p.action.kind,
            expected_label=p.expected_label,
            source_captured_at_ns=p.source_captured_at_ns,
        )
        self._audit.append(
            "executed", action_id=p.action_id, action=p.describe(), result=result,
            intent_version=p.intent_version,
        )  # fmt: skip

    def _rejected(self, p: ActionProposal, reason: str, detail: str) -> None:
        self._history_add(p, f"rejected ({reason})")
        self._bus.publish(
            EventKind.ACTION_REJECTED,
            intent_version=p.intent_version,
            request_id=p.request_id,
            action_id=p.action_id,
            action=p.describe(),
            reason=reason,
            detail=detail,
        )
        self._audit.append("rejected", action_id=p.action_id, reason=reason)


def _expected_label(elements: tuple[ElementInfo, ...] | None, act: object) -> str | None:
    """Same rule as the concurrent runtime's ``make_proposal``."""
    if not isinstance(act, Click):
        return None
    hit = _element_at(elements, act.x, act.y)
    return hit.label if hit else None
