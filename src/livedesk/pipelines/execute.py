"""EXECUTION loop: validate → approve → revalidate → admit atomically → actuate (D-008).

Per proposal, in order (ARCHITECTURE §5.4, §6, §7):

1. **Intent gate.** If dispatch is held (the user is talking) or a supersession is
   pending, *wait*: do not reject, because the intent may resume. A stale version,
   stop or abandoned intent is rejected.
2. **Live targets.** The surface hit-tests the click point and reports the focused
   element. Risk is classified from these, never from the model's claims.
   ``FORBIDDEN`` is rejected.
3. **Approval.** ``SENSITIVE`` always needs it, and in ``APPROVAL`` mode every
   actuating action does. The wait holds no lock. A timeout or cancellation is a
   denial.
4. **Freshness** (async, after any approval wait): a fresh view of the screen (poke
   the observer if the latest frame is older than ``max_view_age_s``), source age,
   surface identity, bounds, target-region fingerprint in the fresh view (a newer
   frame alone does not invalidate), and a second hit test, which must still show
   the element the source frame showed at that point (occlusion).
5. **Atomic admission** (synchronous, **no await** until the actuation task exists):
   e-stop or mode, intent admission, the latest frame still matching the validated
   region, the per-surface actuation slot free, not a duplicate. Under asyncio this
   run of statements cannot interleave with any other task.
6. **Actuation** in its own task, under a timeout, holding only the surface slot.
   An e-stop cancels it immediately. A command already sent to the surface may
   still take effect (residual risk R-a).
7. **Feedback**: result event, ``ExecutionState``, audit record, and the observer is
   poked to look for the expected change.

The loop is also the inference loop's :class:`~livedesk.pipelines.infer.ProposalSink`:
a bounded FIFO. Entries of older intent versions are purged when a newer version
commits. Stop, abandonment and e-stop purge everything.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace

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
)
from livedesk.adapters.computer import ComputerActionAdapter, ElementInfo
from livedesk.core.buffers import LatestFrameBuffer
from livedesk.core.cells import StateCell, Writer
from livedesk.core.clock import Clock, seconds_to_ns
from livedesk.core.events import Event, EventBus, EventKind
from livedesk.core.frames import Frame
from livedesk.core.intent import AdmissionVerdict, IntentState
from livedesk.core.metrics import Count, MetricsRegistry, Stage
from livedesk.core.state import ExecutionState, OperatingMode, SafetyState
from livedesk.core.timeouts import cancel_and_drain, with_timeout
from livedesk.perception.fingerprint import region_changed
from livedesk.pipelines.observe import Observation
from livedesk.safety.approvals import ApprovalBroker
from livedesk.safety.audit import AuditLog
from livedesk.safety.risk import PermissionManager, RiskClass, assess

log = logging.getLogger(__name__)

_WAITABLE = (AdmissionVerdict.DISPATCH_HELD, AdmissionVerdict.INTENT_SUPERSEDING)


@dataclass(frozen=True, slots=True)
class ExecutionConfig:
    max_queue: int = 32
    max_source_age_s: float = 20.0  # planning frame age limit (approval waits included)
    max_view_age_s: float = 0.6  # the view used for freshness must be at least this recent
    view_wait_s: float = 1.5
    action_timeout_s: float = 5.0
    max_gate_wait_s: float = 10.0
    max_attempts: int = 3  # admission retries when the view moves during validation


class Rejected(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class ExecutionLoop:
    name = "execute"

    def __init__(
        self,
        clock: Clock,
        adapter: ComputerActionAdapter,
        buffer: LatestFrameBuffer[Observation],
        state: Writer[ExecutionState],
        intent: StateCell[IntentState],
        safety: StateCell[SafetyState],
        bus: EventBus,
        metrics: MetricsRegistry,
        approvals: ApprovalBroker,
        audit: AuditLog,
        *,
        perms: PermissionManager | None = None,
        on_actuated: Callable[[], None] = lambda: None,
        request_view: Callable[[], None] = lambda: None,
        config: ExecutionConfig | None = None,
    ) -> None:
        self._clock = clock
        self._adapter = adapter
        self._buffer = buffer
        self._state = state
        self._intent = intent
        self._safety = safety
        self._bus = bus
        self._metrics = metrics
        self._approvals = approvals
        self._audit = audit
        self._perms = perms or PermissionManager()
        self._on_actuated = on_actuated
        self._request_view = request_view
        self._cfg = config or ExecutionConfig()
        self._queue: deque[ActionProposal] = deque()
        self._available = asyncio.Event()
        self._gate_changed = asyncio.Event()
        self._frame_arrived = asyncio.Event()
        self._seen: set[str] = set()
        self._current: ActionProposal | None = None
        self._actuation: asyncio.Task[None] | None = None
        self._slots: dict[str, str] = {}  # surface id -> action id
        self._remove_listener = bus.add_listener(self._on_event)

    # -- ProposalSink ------------------------------------------------------------------

    def submit(self, proposal: ActionProposal) -> None:
        if proposal.action_id in self._seen:
            self._reject(proposal, "DUPLICATE")
            return
        self._seen.add(proposal.action_id)
        if proposal.intent_version < self._intent.get().committed_version:
            self._reject(proposal, "STALE_INTENT", "superseded before queueing")
            return
        if len(self._queue) >= self._cfg.max_queue:
            self._reject(proposal, "QUEUE_FULL")
            return
        self._queue.append(proposal)
        self._sync_queue()
        self._available.set()

    def outstanding(self, intent_version: int) -> int:
        n = sum(1 for p in self._queue if p.intent_version == intent_version)
        cur = self._current
        return n + (1 if cur is not None and cur.intent_version == intent_version else 0)

    # -- control -----------------------------------------------------------------------

    def emergency_stop(self, reason: str) -> None:
        """Synchronous: purge, deny approvals, cancel the actuation in flight."""
        self.purge(f"estop:{reason}")
        task = self._actuation
        if task is not None and not task.done():
            task.cancel(f"emergency stop: {reason}")

    def purge(self, reason: str, *, below_version: int | None = None) -> int:
        keep: deque[ActionProposal] = deque()
        dropped = 0
        while self._queue:
            p = self._queue.popleft()
            if below_version is None or p.intent_version < below_version:
                dropped += 1
                self._bus.publish(
                    EventKind.ACTION_CANCELLED,
                    intent_version=p.intent_version,
                    action_id=p.action_id,
                    action=p.describe(),
                    reason=reason,
                )
                self._audit.append("cancelled", action_id=p.action_id, reason=reason)
            else:
                keep.append(p)
        self._queue = keep
        self._approvals.cancel_all(reason, below_version=below_version)
        self._sync_queue()
        return dropped

    def _on_event(self, ev: Event) -> None:
        k = ev.kind
        if k is EventKind.FRAME_CAPTURED:
            self._frame_arrived.set()
            return
        if k is EventKind.INTENT_COMMITTED:
            v = ev.intent_version or 0
            st = self._intent.get()
            if st.is_stop or st.committed_text is None:
                self.purge("intent stopped")
                task = self._actuation
                if st.is_stop and task is not None and not task.done():
                    task.cancel("spoken stop")
            else:
                self.purge("intent superseded", below_version=v)
        if k in (
            EventKind.INTENT_COMMITTED,
            EventKind.INTENT_UNCHANGED,
            EventKind.DISPATCH_RELEASED,
            EventKind.DISPATCH_HELD,
            EventKind.SPEECH_ENDED,  # shortens the hold deadline
            EventKind.INTENT_SUPERSEDING,
            EventKind.EMERGENCY_RESET,
            EventKind.EMERGENCY_STOP,
            EventKind.MODE_CHANGED,
        ):
            self._gate_changed.set()

    # -- main loop ---------------------------------------------------------------------

    async def run(self) -> None:
        try:
            while True:
                while not self._queue:
                    self._available.clear()
                    await self._available.wait()
                p = self._queue.popleft()
                self._current = p
                self._sync_queue()
                try:
                    await self._process(p)
                except Rejected as r:
                    self._reject(p, r.reason, r.detail)
                except Exception as exc:  # adapter or validation crash: report, keep running
                    log.exception("execution of %s crashed", p.action_id)
                    self._failed(p, "INTERNAL_ERROR", repr(exc))
                finally:
                    self._current = None
                    self._sync_queue()
        finally:
            self._remove_listener()
            if self._actuation is not None:
                await cancel_and_drain(self._actuation)

    async def _process(self, p: ActionProposal) -> None:
        t0 = self._clock.now_ns()
        self._bus.publish(
            EventKind.VALIDATION_STARTED, intent_version=p.intent_version, action_id=p.action_id
        )
        act = p.action
        if isinstance(act, Wait):
            await self._await_gate(p)
            await self._clock.sleep(act.seconds)
            self._finish(p, "waited", t0)
            return
        if isinstance(act, Done):
            await self._await_gate(p)
            self._bus.publish(
                EventKind.TASK_COMPLETED,
                intent_version=p.intent_version,
                action_id=p.action_id,
                summary=act.summary,
            )
            self._audit.append("task_completed", action_id=p.action_id, summary=act.summary)
            self._finish(p, "done", t0)
            return
        assert act.kind in ACTUATING
        approved_by: str | None = None
        for _attempt in range(self._cfg.max_attempts):
            await self._await_gate(p)
            target, focused = await self._live_targets(p)
            assessment = assess(
                act,
                target=target,
                focused=focused,
                current_url=self._adapter.identity().locator,
                perms=self._perms,
            )
            if assessment.forbidden:
                raise Rejected("FORBIDDEN", "; ".join(assessment.reasons))
            mode = self._safety.get().mode
            needs = assessment.risk is RiskClass.SENSITIVE or mode is OperatingMode.APPROVAL
            if needs and approved_by is None:
                self._state.update(
                    lambda s: replace(s, awaiting_approval=(*s.awaiting_approval, p.action_id))
                )
                try:
                    outcome = await self._approvals.request(p, assessment.reasons)
                finally:
                    self._state.update(
                        lambda s: replace(
                            s,
                            awaiting_approval=tuple(
                                a for a in s.awaiting_approval if a != p.action_id
                            ),
                        )
                    )
                self._audit.append(
                    "approval",
                    action_id=p.action_id,
                    action=p.describe(),
                    risk=assessment.risk.value,
                    reasons=list(assessment.reasons),
                    approved=outcome.approved,
                    by=outcome.by,
                )
                if not outcome.approved:
                    raise Rejected("APPROVAL_DENIED", outcome.by)
                approved_by = outcome.by
                continue  # re-gate and re-assess after the (possibly long) wait
            view = await self._fresh_view()
            self._check_freshness(p, view, target, focused)
            validated_ns = self._clock.now_ns()
            self._metrics.latency(Stage.ACTION_VALIDATION).record_interval(t0, validated_ns)
            # ---- atomic admission: no await from here until the task exists ----
            verdict = self._admission(p, view)
            if verdict in ("VIEW_MOVED", *(v.name for v in _WAITABLE)):
                continue  # the world moved during validation: validate again
            if verdict is not None:
                raise Rejected(verdict)
            surface_id = self._adapter.identity().id
            self._slots[surface_id] = p.action_id
            self._actuation = asyncio.create_task(self._actuate(p), name=f"actuate:{p.action_id}")
            # ---- end of atomic section ----
            self._state.update(lambda s: replace(s, in_actuation=(p.action_id,)))
            self._metrics.latency(Stage.ACTION_ADMISSION_WAIT).record_interval(
                p.proposed_at_ns, validated_ns
            )
            self._bus.publish(
                EventKind.ACTION_ADMITTED,
                intent_version=p.intent_version,
                frame_id=view.frame_id,
                action_id=p.action_id,
                action=p.describe(),
                risk=assessment.risk.value,
                approved_by=approved_by,
            )
            try:
                await self._run_actuation(p, t0)
            finally:
                self._slots.pop(surface_id, None)
                self._actuation = None
                self._state.update(lambda s: replace(s, in_actuation=()))
            return
        raise Rejected("UNSTABLE_VIEW", f"view kept changing over {self._cfg.max_attempts} tries")

    # -- steps -------------------------------------------------------------------------

    async def _await_gate(self, p: ActionProposal) -> None:
        deadline = self._clock.now_ns() + seconds_to_ns(self._cfg.max_gate_wait_s)
        while True:
            now = self._clock.now_ns()
            st = self._intent.get()
            safety = self._safety.get()
            if safety.estop_latched:
                raise Rejected("EMERGENCY_STOP")
            if safety.mode is OperatingMode.OBSERVE_ONLY and p.action.kind in ACTUATING:
                raise Rejected("OBSERVE_ONLY")
            verdict = st.admission_rejection(p.intent_version, now)
            if verdict is None:
                return
            if verdict not in _WAITABLE:
                raise Rejected(verdict.name)
            if now >= deadline:
                raise Rejected(verdict.name, "gate wait exceeded")
            live = [d for _, d in st.holds if d > now]
            wait_ns = min([deadline, *live]) - now
            self._gate_changed.clear()
            with contextlib.suppress(TimeoutError):
                await with_timeout(self._clock, self._gate_changed.wait(), max(wait_ns, 1) / 1e9)

    async def _live_targets(
        self, p: ActionProposal
    ) -> tuple[ElementInfo | None, ElementInfo | None]:
        act = p.action
        if isinstance(act, Click):
            return await self._adapter.element_at(act.x, act.y), None
        if isinstance(act, TypeText | PressKey):
            return None, await self._adapter.focused()
        return None, None

    async def _fresh_view(self) -> Frame[Observation]:
        deadline = self._clock.now_ns() + seconds_to_ns(self._cfg.view_wait_s)
        max_age = seconds_to_ns(self._cfg.max_view_age_s)
        requested = False
        while True:
            frame = self._buffer.peek_latest()
            now = self._clock.now_ns()
            # age from when the content was sampled (capture start), not capture end
            if frame is not None and now - frame.meta.capture_started_ns <= max_age:
                return frame
            if now >= deadline:
                raise Rejected("STALE_VIEW", "no recent screen frame to validate against")
            if not requested:
                self._request_view()
                requested = True
            self._frame_arrived.clear()
            with contextlib.suppress(TimeoutError):
                await with_timeout(self._clock, self._frame_arrived.wait(), (deadline - now) / 1e9)

    def _check_freshness(
        self,
        p: ActionProposal,
        view: Frame[Observation],
        target: ElementInfo | None,
        focused: ElementInfo | None,
    ) -> None:
        now = self._clock.now_ns()
        if now - p.source_captured_at_ns > seconds_to_ns(self._cfg.max_source_age_s):
            raise Rejected("STALE_FRAME", f"planned on frame {p.source_frame_id}")
        if view.meta.surface != p.surface:
            raise Rejected("SURFACE_CHANGED", f"{p.surface.locator} -> {view.meta.surface.locator}")
        act = p.action
        if isinstance(act, Click):
            w, h = self._adapter.viewport()
            if not (0 <= act.x < w and 0 <= act.y < h):
                raise Rejected("OUT_OF_BOUNDS", f"({act.x:.0f},{act.y:.0f}) outside {w}x{h}")
            if p.region is not None and region_changed(p.region, view.image.fingerprint):
                raise Rejected("TARGET_CHANGED", f"target region changed by frame {view.frame_id}")
            expected = p.expected_label or (act.target or None)
            if expected is not None:
                if target is None:
                    raise Rejected(
                        "TARGET_NOT_FOUND", f"nothing at the point, expected {expected!r}"
                    )
                if not _same_target(expected, target.label, exact=p.expected_label is not None):
                    raise Rejected(
                        "TARGET_OCCLUDED", f"point now hits {target.label!r}, expected {expected!r}"
                    )
            if target is not None and not target.enabled:
                raise Rejected("TARGET_DISABLED", target.label)
        elif isinstance(act, TypeText) and (focused is None or not focused.editable):
            raise Rejected("NO_FOCUS", "typing needs a focused editable field")

    def _admission(self, p: ActionProposal, view: Frame[Observation]) -> str | None:
        """Synchronous admission decision. Must not await."""
        safety = self._safety.get()
        if safety.estop_latched:
            return "EMERGENCY_STOP"
        if safety.dispatch_blocked:
            return "DISPATCH_BLOCKED"
        if safety.mode is OperatingMode.OBSERVE_ONLY:
            return "OBSERVE_ONLY"
        verdict = self._intent.get().admission_rejection(p.intent_version, self._clock.now_ns())
        if verdict is not None:
            return verdict.name
        latest = self._buffer.peek_latest()
        if latest is not None and latest.frame_id != view.frame_id:
            if latest.meta.surface != p.surface:
                return "SURFACE_CHANGED"
            if p.region is not None and region_changed(p.region, latest.image.fingerprint):
                return "VIEW_MOVED"
        surface_id = self._adapter.identity().id
        if surface_id in self._slots:
            return "SURFACE_BUSY"
        return None

    async def _run_actuation(self, p: ActionProposal, t0: int) -> None:
        task = self._actuation
        assert task is not None
        started = self._clock.now_ns()
        try:
            # asyncio.wait never raises the task's own outcome: a cancelled or failed
            # actuation must not propagate into (and kill) the execution loop.
            await with_timeout(self._clock, asyncio.wait({task}), self._cfg.action_timeout_s)
        except TimeoutError:
            await cancel_and_drain(task)
            self._failed(p, "TIMEOUT", f"no result within {self._cfg.action_timeout_s}s")
            return
        except asyncio.CancelledError:
            # The loop itself is being cancelled (shutdown): stop the actuation too.
            await cancel_and_drain(task)
            raise
        if task.cancelled():
            self._bus.publish(
                EventKind.ACTION_CANCELLED,
                intent_version=p.intent_version,
                action_id=p.action_id,
                action=p.describe(),
                reason="cancelled during actuation (stop)",
            )
            self._audit.append("actuation_cancelled", action_id=p.action_id, action=p.describe())
            self._on_actuated()
            return
        exc = task.exception()
        if exc is not None:
            self._failed(p, "ADAPTER_ERROR", repr(exc))
            return
        self._metrics.latency(Stage.ACTION_EXECUTION).record_interval(started, self._clock.now_ns())
        self._on_actuated()
        self._finish(p, "executed", t0)

    async def _actuate(self, p: ActionProposal) -> None:
        act = p.action
        a = self._adapter
        match act:
            case Click(x=x, y=y):
                await a.click(x, y)
            case TypeText(text=t):
                await a.type_text(t)
            case PressKey(key=k):
                await a.press_key(k)
            case Scroll(dy=dy):
                await a.scroll(0, dy)
            case Navigate(url=u):
                await a.navigate(u)
            case _:
                raise AssertionError(act)

    # -- bookkeeping ---------------------------------------------------------------------

    def _finish(self, p: ActionProposal, result: str, t0: int) -> None:
        self._metrics.counter(Count.ACTIONS_EXECUTED).inc()
        ms = (self._clock.now_ns() - t0) / 1e6
        self._state.update(
            lambda s: replace(
                s,
                executed=s.executed + 1,
                last_action=p.describe(),
                last_result=result,
                last_latency_ms=ms,
                results_seq=s.results_seq + 1,
            )
        )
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
            intent_version=p.intent_version, frame_id=p.source_frame_id,
        )  # fmt: skip

    def _failed(self, p: ActionProposal, reason: str, detail: str) -> None:
        log.warning("action %s failed: %s %s", p.action_id, reason, detail)
        self._state.update(
            lambda s: replace(
                s,
                failed=s.failed + 1,
                last_result=f"failed:{reason}",
                results_seq=s.results_seq + 1,
            )
        )
        self._bus.publish(
            EventKind.ACTION_FAILED,
            intent_version=p.intent_version,
            action_id=p.action_id,
            action=p.describe(),
            reason=reason,
            detail=detail[:300],
        )
        self._audit.append("failed", action_id=p.action_id, action=p.describe(), reason=reason)

    def _reject(self, p: ActionProposal, reason: str, detail: str = "") -> None:
        self._metrics.counter(f"action.rejected.{reason}").inc()
        self._metrics.counter(Count.ACTIONS_REJECTED).inc()
        self._state.update(
            lambda s: replace(
                s,
                rejected=s.rejected + 1,
                last_rejection=f"{p.describe()}: {reason}",
                results_seq=s.results_seq + 1,
            )
        )
        self._bus.publish(
            EventKind.ACTION_REJECTED,
            intent_version=p.intent_version,
            frame_id=p.source_frame_id,
            action_id=p.action_id,
            action=p.describe(),
            reason=reason,
            detail=detail[:300],
        )
        self._audit.append(
            "rejected", action_id=p.action_id, action=p.describe(), reason=reason, detail=detail
        )

    def _sync_queue(self) -> None:
        n = len(self._queue)
        self._state.update(lambda s: replace(s, queued=n))


def _same_target(expected: str, live: str, *, exact: bool) -> bool:
    if exact:
        return expected == live
    e, li = expected.strip().lower(), live.strip().lower()
    return bool(e) and (e == li or e in li or li in e)
