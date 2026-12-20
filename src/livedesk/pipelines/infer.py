"""INFERENCE loop: latest frame + committed intent → streamed, versioned action proposals.

**When a request starts.** The loop wakes on intent commits, screen changes, finished
actions and released holds, then requests only if all of these hold:

* the committed intent is actionable (has text, not stop, not already marked done);
* no hold or pending supersession is active, and the e-stop is not latched;
* no earlier proposal of this intent is still queued or actuating (the next plan
  needs the screen *after* those actions);
* the latest frame was captured after the last action finished;
* **something changed** since the last request: intent version, last screen change
  or action results. Otherwise the request is *suppressed* and counted (TEST 5).

**While streaming.** Each complete NDJSON line becomes an :class:`ActionProposal`
and goes to the sink **immediately** (early dispatch): the first action can
execute while the model is still generating the rest. A proposal records the intent
version, the source frame and the fingerprint of the target region, which the
executor uses for freshness (D-011).

**Cancellation (TEST 3, TEST 10).** :meth:`cancel_inflight` cancels the in-flight
request. The runtime calls it from the intent manager's supersede hook (a
diverging partial transcript), on a commit of a newer version, and on e-stop.

**Failures (TEST 6, TEST 7).** A first-token timeout, a total timeout and transient
provider errors are retried with exponential backoff, at most ``max_retries`` times.
A response with no valid action but with parse issues counts as transient. Fatal
errors are not retried. After the final failure the loop waits for the next real
trigger; it never spins.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from typing import Protocol

from livedesk.actions.schemas import ActionProposal, Click, ModelAction
from livedesk.adapters.computer import ElementInfo
from livedesk.core.buffers import LatestFrameBuffer
from livedesk.core.cells import StateCell, Writer
from livedesk.core.clock import Clock, seconds_to_ns
from livedesk.core.events import Event, EventBus, EventKind
from livedesk.core.frames import Frame
from livedesk.core.geometry import Rect
from livedesk.core.intent import IntentState
from livedesk.core.metrics import Count, MetricsRegistry, Stage
from livedesk.core.state import AgentState, InferenceStatus, SafetyState, ScreenState
from livedesk.core.timeouts import cancel_and_drain, with_timeout
from livedesk.inference.base import (
    FatalModelError,
    ModelAdapter,
    ModelEvent,
    ModelRequest,
    StreamDone,
    TextDelta,
    TransientModelError,
)
from livedesk.inference.parser import NdjsonActionParser, ParsedAction, ParseIssue
from livedesk.perception.encode import EncodedImage, encode_image
from livedesk.pipelines.observe import Observation

log = logging.getLogger(__name__)


class ProposalSink(Protocol):
    def submit(self, proposal: ActionProposal) -> None:
        """Non-blocking hand-off to the action queue."""
        ...

    def outstanding(self, intent_version: int) -> int:
        """Proposals of this intent that are queued, validating or actuating."""
        ...


@dataclass(frozen=True, slots=True)
class InferenceConfig:
    first_token_timeout_s: float = 4.0
    total_timeout_s: float = 15.0
    max_retries: int = 2
    retry_backoff_s: float = 0.25
    max_image_side: int = 1280
    history_len: int = 8
    target_radius_px: int = 24  # region checked for freshness when no element bbox
    offload: bool = True


class _Unusable(TransientModelError):
    """The response contained no valid action, only parse issues."""


class InferenceLoop:
    name = "inference"

    def __init__(
        self,
        clock: Clock,
        model: ModelAdapter,
        buffer: LatestFrameBuffer[Observation],
        sink: ProposalSink,
        agent: Writer[AgentState],
        intent: StateCell[IntentState],
        screen: StateCell[ScreenState],
        safety: StateCell[SafetyState],
        bus: EventBus,
        metrics: MetricsRegistry,
        *,
        viewport: Callable[[], tuple[int, int]],
        config: InferenceConfig | None = None,
    ) -> None:
        self._clock = clock
        self._model = model
        self._buffer = buffer
        self._sink = sink
        self._agent = agent
        self._intent = intent
        self._screen = screen
        self._safety = safety
        self._bus = bus
        self._metrics = metrics
        self._viewport = viewport
        self._cfg = config or InferenceConfig()
        self._wake = asyncio.Event()
        self._ids = itertools.count(1)
        self._current: asyncio.Task[None] | None = None
        self._current_version: int | None = None
        self._last_key: tuple[int, int | None, int] | None = None
        self._results_seq = 0
        self._last_action_done_ns = 0
        self._history: list[str] = []
        self._awaiting_frame = False  # woken by the next captured frame
        self._recheck_at_ns: int | None = None  # woken when a hold expires
        self._attempt_produced = 0
        self._remove_listener = bus.add_listener(self._on_event)

    # -- external triggers -------------------------------------------------------------

    def poke(self) -> None:
        self._wake.set()

    def cancel_inflight(self, reason: str) -> bool:
        task = self._current
        if task is None or task.done():
            return False
        task.cancel(reason)
        return True

    def _on_event(self, ev: Event) -> None:
        k = ev.kind
        if k is EventKind.INTENT_COMMITTED:
            if self._current_version is not None and (ev.intent_version or 0) > (
                self._current_version
            ):
                self.cancel_inflight("intent committed")
            if self._history and ev.intent_version != self._current_version:
                self._history.clear()
            self._wake.set()
        elif k in (EventKind.ACTION_EXECUTED, EventKind.ACTION_FAILED, EventKind.ACTION_REJECTED):
            self._results_seq += 1
            if k is not EventKind.ACTION_REJECTED:
                # Only an action that touched the screen (executed, or failed part-way)
                # makes earlier frames obsolete. A rejected action never actuated;
                # gating on it waited up to one observe interval for nothing (C20).
                self._last_action_done_ns = ev.t_ns
            what = ev.data.get("action", "?")
            outcome = {EventKind.ACTION_EXECUTED: "ok"}.get(k, f"{k.value.split('.')[1]}")
            why = ev.data.get("reason")
            self._history.append(f"{what} -> {outcome}{f' ({why})' if why else ''}")
            del self._history[: -self._cfg.history_len]
            self._wake.set()
        elif k is EventKind.TASK_COMPLETED:
            v = ev.intent_version
            self._agent.update(lambda s: replace(s, task_done_version=v))
        elif k is EventKind.FRAME_CAPTURED:
            if self._awaiting_frame:
                self._wake.set()
        elif k in (
            EventKind.SCREEN_CHANGED,
            EventKind.DISPATCH_RELEASED,
            EventKind.SPEECH_ENDED,  # shortens the hold deadline: re-arm the recheck
            EventKind.EMERGENCY_RESET,
            EventKind.ACTION_CANCELLED,
        ):
            self._wake.set()

    # -- main loop ---------------------------------------------------------------------

    async def run(self) -> None:
        try:
            while True:
                await self._sleep_until_woken()
                self._wake.clear()
                frame = self._ready()
                if frame is None:
                    continue
                self._current = asyncio.create_task(self._request(frame), name="inference:req")
                try:
                    await asyncio.wait({self._current})
                finally:
                    await cancel_and_drain(self._current)
                    self._current = None
                    self._current_version = None
                self._wake.set()  # re-evaluate: the world may have moved on meanwhile
        finally:
            self._remove_listener()
            await self._model.close()

    async def _sleep_until_woken(self) -> None:
        if self._recheck_at_ns is None:
            await self._wake.wait()
            return
        delay = max(0.0, (self._recheck_at_ns - self._clock.now_ns()) / 1e9)
        with contextlib.suppress(TimeoutError):
            await with_timeout(self._clock, self._wake.wait(), delay)

    def _ready(self) -> Frame[Observation] | None:
        now = self._clock.now_ns()
        self._awaiting_frame = False
        self._recheck_at_ns = None
        intent = self._intent.get()
        agent = self._agent.get()
        safety = self._safety.get()
        if safety.estop_latched or not intent.has_actionable_intent():
            return None
        if agent.task_done_version == intent.committed_version:
            return None
        if intent.superseding or intent.is_held(now):
            # Holds expire by deadline; do not depend on someone calling tick().
            live = [d for _, d in intent.holds if d > now]
            self._recheck_at_ns = min(live) if live else None
            return None
        if self._sink.outstanding(intent.committed_version):
            return None
        frame = self._buffer.peek_latest()
        # The frame must have *started* capturing after the last action finished: a
        # capture already in flight when the action landed can show the old screen even
        # though it completes later (defect C15).
        if frame is None or frame.meta.capture_started_ns < self._last_action_done_ns:
            self._awaiting_frame = True  # need the screen as it is *after* the actions
            return None
        key = (intent.committed_version, self._screen.get().last_change_frame_id, self._results_seq)
        if key == self._last_key:
            self._agent.update(lambda s: replace(s, suppressed=s.suppressed + 1))
            self._metrics.counter("inference.suppressed").inc()
            self._bus.publish(
                EventKind.INFERENCE_SUPPRESSED,
                intent_version=intent.committed_version,
                frame_id=frame.frame_id,
                reason="unchanged",
            )
            return None
        self._last_key = key
        return frame

    # -- one request with retries ------------------------------------------------------

    async def _request(self, frame: Frame[Observation]) -> None:
        intent = self._intent.get()
        version = intent.committed_version
        assert intent.committed_text is not None
        self._current_version = version
        rid = f"r{next(self._ids)}"
        obs = frame.image
        image: EncodedImage = (
            await asyncio.to_thread(encode_image, obs.image, max_side=self._cfg.max_image_side)
            if self._cfg.offload
            else encode_image(obs.image, max_side=self._cfg.max_image_side)
        )
        request = ModelRequest(
            request_id=rid,
            instruction=intent.committed_text,
            intent_version=version,
            frame_id=frame.frame_id,
            url=frame.meta.surface.locator,
            viewport=self._viewport(),
            image=image,
            elements=obs.elements,
            history=tuple(self._history),
        )
        self._agent.update(
            lambda s: replace(
                s,
                status=InferenceStatus.RUNNING,
                request_id=rid,
                intent_version=version,
                frame_id=frame.frame_id,
                requests=s.requests + 1,
            )
        )
        try:
            for attempt in range(self._cfg.max_retries + 1):
                try:
                    await self._attempt(replace(request, attempt=attempt), frame)
                    self._agent.update(lambda s: replace(s, status=InferenceStatus.IDLE))
                    return
                except (TimeoutError, TransientModelError) as exc:
                    reason = "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__
                    self._metrics.counter(f"inference.errors.{reason}").inc()
                    if self._attempt_produced:
                        # Never retry a partially delivered plan: its actions are already
                        # queued, and a retry would propose them again (double click).
                        # The next cycle re-plans from the screen after they ran.
                        self._fail(
                            request,
                            f"{reason} after {self._attempt_produced} action(s): {exc}",
                            attempts=attempt + 1,
                        )
                        return
                    if attempt == self._cfg.max_retries:
                        self._fail(request, f"{reason}: {exc}", attempts=attempt + 1)
                        return
                    delay = self._cfg.retry_backoff_s * (2**attempt)
                    self._bus.publish(
                        EventKind.INFERENCE_RETRY,
                        intent_version=version,
                        request_id=rid,
                        attempt=attempt + 1,
                        reason=reason,
                        backoff_s=delay,
                    )
                    self._agent.update(lambda s: replace(s, status=InferenceStatus.WAITING_RETRY))
                    await self._clock.sleep(delay)
                    self._agent.update(lambda s: replace(s, status=InferenceStatus.RUNNING))
                except FatalModelError as exc:
                    self._fail(request, f"fatal: {exc}", attempts=attempt + 1)
                    return
                except Exception as exc:  # an adapter bug must fail loudly, not kill the loop
                    log.exception("model adapter raised %s", type(exc).__name__)
                    self._fail(
                        request, f"unexpected {type(exc).__name__}: {exc}", attempts=attempt + 1
                    )
                    return
        except asyncio.CancelledError:
            self._agent.update(
                lambda s: replace(s, status=InferenceStatus.IDLE, cancelled=s.cancelled + 1)
            )
            self._metrics.counter("inference.cancelled").inc()
            self._bus.publish(EventKind.INFERENCE_CANCELLED, intent_version=version, request_id=rid)
            raise

    def _count(self, produced: int, n: int) -> int:
        self._attempt_produced = produced + n
        return produced + n

    def _set_ttft(self, ms: float) -> None:
        self._agent.update(lambda s: replace(s, last_ttft_ms=ms))

    def _fail(self, req: ModelRequest, error: str, *, attempts: int) -> None:
        log.warning("inference %s failed after %d attempt(s): %s", req.request_id, attempts, error)
        self._agent.update(
            lambda s: replace(
                s, status=InferenceStatus.FAILED, failures=s.failures + 1, last_error=error
            )
        )
        self._bus.publish(
            EventKind.INFERENCE_FAILED,
            intent_version=req.intent_version,
            request_id=req.request_id,
            error=error[:300],
            attempts=attempts,
        )

    async def _attempt(self, req: ModelRequest, frame: Frame[Observation]) -> None:
        cfg = self._cfg
        parser = NdjsonActionParser()
        sent = self._clock.now_ns()
        deadline = sent + seconds_to_ns(cfg.total_timeout_s)
        self._metrics.counter(Count.INFERENCE_REQUESTS).inc()
        self._bus.publish(
            EventKind.INFERENCE_STARTED,
            intent_version=req.intent_version,
            frame_id=req.frame_id,
            request_id=req.request_id,
            attempt=req.attempt,
            model=self._model.name,
        )
        stream: AsyncIterator[ModelEvent] = self._model.stream(req)
        first = True
        produced = 0
        self._attempt_produced = 0
        try:
            while True:
                limit = cfg.first_token_timeout_s if first else 0.0
                remaining = (deadline - self._clock.now_ns()) / 1e9
                timeout = min(limit, remaining) if first else remaining
                if timeout <= 0:
                    raise TimeoutError("total inference timeout")
                try:
                    ev = await with_timeout(self._clock, anext(stream), timeout)
                except StopAsyncIteration:
                    break
                if first:
                    first = False
                    ttft = self._clock.now_ns() - sent
                    self._metrics.latency(Stage.INFERENCE_TTFT).record_ns(ttft)
                    self._set_ttft(ttft / 1e6)
                    self._bus.publish(
                        EventKind.INFERENCE_FIRST_TOKEN,
                        intent_version=req.intent_version,
                        request_id=req.request_id,
                        ttft_ms=round(ttft / 1e6, 3),
                    )
                if isinstance(ev, TextDelta):
                    for pe in parser.feed(ev.text):
                        produced = self._count(produced, self._handle(pe, req, frame, sent))
                elif isinstance(ev, StreamDone):
                    for pe in parser.finish():
                        produced = self._count(produced, self._handle(pe, req, frame, sent))
                    self._metrics.latency(Stage.INFERENCE_COMPLETION).record_interval(
                        sent, self._clock.now_ns()
                    )
                    self._bus.publish(
                        EventKind.INFERENCE_COMPLETED,
                        intent_version=req.intent_version,
                        request_id=req.request_id,
                        actions=produced,
                        issues=parser.issues,
                        stop_reason=ev.stop_reason,
                        input_tokens=ev.input_tokens,
                        output_tokens=ev.output_tokens,
                    )
                    break
        finally:
            aclose = getattr(stream, "aclose", None)
            if aclose is not None:
                await aclose()
        if produced == 0 and parser.issues:
            raise _Unusable(f"{parser.issues} unusable line(s), no valid action")

    def _handle(
        self,
        pe: ParsedAction | ParseIssue,
        req: ModelRequest,
        frame: Frame[Observation],
        sent_ns: int,
    ) -> int:
        if isinstance(pe, ParseIssue):
            self._metrics.counter("inference.parse_issues").inc()
            self._bus.publish(
                EventKind.PARSE_ERROR,
                intent_version=req.intent_version,
                request_id=req.request_id,
                line=pe.line_no,
                reason=pe.reason,
                detail=pe.detail,
            )
            return 0
        now = self._clock.now_ns()
        proposal = make_proposal(
            pe.action,
            frame,
            request_id=req.request_id,
            index=pe.index,
            intent_version=req.intent_version,
            now_ns=now,
            target_radius_px=self._cfg.target_radius_px,
        )
        if pe.index == 0:
            self._metrics.latency(Stage.INFERENCE_FIRST_ACTION).record_interval(sent_ns, now)
        self._agent.update(lambda s: replace(s, last_proposal=proposal.describe()))
        self._bus.publish(
            EventKind.ACTION_PROPOSED,
            intent_version=req.intent_version,
            frame_id=frame.frame_id,
            request_id=req.request_id,
            action_id=proposal.action_id,
            action=proposal.describe(),
            index=pe.index,
        )
        self._sink.submit(proposal)
        return 1


def make_proposal(
    action: ModelAction,
    frame: Frame[Observation],
    *,
    request_id: str,
    index: int,
    intent_version: int,
    now_ns: int,
    target_radius_px: int = 24,
) -> ActionProposal:
    """Attach runtime freshness metadata to a model action (the model never supplies it).

    For a click, the region whose fingerprint is checked later is the bbox of the
    element the *source frame* showed at the point (or a square around the point if
    the surface reports no elements). Its label becomes the expected hit-test target.
    """
    region, expected = None, None
    if isinstance(action, Click):
        target = _element_at(frame.image.elements, action.x, action.y)
        box = target.bbox if target else Rect.around(action.x, action.y, target_radius_px)
        region = frame.image.fingerprint.region(box.scaled(frame.image.device_scale))
        expected = target.label if target else None
    return ActionProposal(
        action_id=f"{request_id}.{index}",
        action=action,
        intent_version=intent_version,
        request_id=request_id,
        index=index,
        source_frame_id=frame.frame_id,
        source_captured_at_ns=frame.meta.captured_at_ns,
        surface=frame.meta.surface,
        proposed_at_ns=now_ns,
        region=region,
        expected_label=expected,
    )


def _element_at(elements: tuple[ElementInfo, ...] | None, x: float, y: float) -> ElementInfo | None:
    """Topmost element of the frame's snapshot (paint order: topmost last)."""
    for e in reversed(elements or ()):
        if e.bbox.contains(x, y):
            return e
    return None
