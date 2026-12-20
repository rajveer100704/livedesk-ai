"""Typed session events, append-only recording and bounded fan-out.

Every pipeline stage reports what happened as an :class:`Event` on the session's
:class:`EventBus`. The timeline is the single source for benchmarks (named start and end
events), the UI and audits of what the agent did and why.

Design rules:

* **Ordered:** ``publish`` is synchronous. Within one event loop, events get a strictly
  increasing ``seq`` and a non-decreasing monotonic ``t_ns`` from the injected clock.
  Concurrent publishing tasks therefore cannot interleave half-written events.
* **Cancellation-safe:** ``publish`` never awaits, so a cancelled publisher either
  published the whole event or none of it.
* **Privacy:** event ``data`` may only contain scalars (``str``, ``int``, ``float``,
  ``bool``, ``None``). Bytes, arrays and images are rejected, and strings are capped
  at :data:`MAX_STRING_LEN`, so frames and audio can never be stored in the timeline
  by accident.
* **Bounded memory:** the recorder keeps the most recent ``max_events`` events and
  counts evictions. Each subscriber has a bounded queue that drops its oldest entry
  when full and counts the drop. A slow UI can therefore never block or grow the
  pipeline.
* **Isolated listeners:** synchronous listeners (e.g. a test invariant checker) that
  raise are detached, logged, recorded in ``listener_failures`` and counted. The
  failure is reported, not swallowed, and it never corrupts the publisher.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from livedesk.core.clock import Clock

log = logging.getLogger(__name__)

Scalar = str | int | float | bool | None
MAX_STRING_LEN: Final = 512


class EventKind(StrEnum):
    # lifecycle
    SESSION_STARTED = "session.started"
    SESSION_STOPPING = "session.stopping"
    SESSION_STOPPED = "session.stopped"
    LOOP_STARTED = "loop.started"
    LOOP_FINISHED = "loop.finished"
    LOOP_FAILED = "loop.failed"
    LOOP_RESTARTED = "loop.restarted"
    SHUTDOWN_STEP = "shutdown.step"
    # observe
    FRAME_CAPTURED = "frame.captured"
    SCREEN_CHANGED = "screen.changed"
    CAPTURE_FAULT = "capture.fault"
    # listen
    SPEECH_STARTED = "speech.started"
    SPEECH_ENDED = "speech.ended"
    AUDIO_OVERFLOW = "audio.overflow"
    TRANSCRIPT_PARTIAL = "transcript.partial"
    TRANSCRIPT_FINAL = "transcript.final"
    TRANSCRIPT_DISCARDED = "transcript.discarded"  # heard, but not the user (echo, D-035)
    # announce (the agent's own voice)
    TTS_STARTED = "tts.started"
    TTS_ENDED = "tts.ended"
    # intent
    DISPATCH_HELD = "intent.dispatch_held"
    DISPATCH_RELEASED = "intent.dispatch_released"
    INTENT_SUPERSEDING = "intent.superseding"
    INTENT_COMMITTED = "intent.committed"
    INTENT_UNCHANGED = "intent.unchanged"
    INTENT_ABANDONED = "intent.abandoned"
    # inference
    INFERENCE_STARTED = "inference.started"
    INFERENCE_FIRST_TOKEN = "inference.first_token"
    INFERENCE_COMPLETED = "inference.completed"
    INFERENCE_FAILED = "inference.failed"
    INFERENCE_CANCELLED = "inference.cancelled"
    INFERENCE_SUPPRESSED = "inference.suppressed"
    INFERENCE_RETRY = "inference.retry"
    PARSE_ERROR = "inference.parse_error"
    ACTION_PROPOSED = "action.proposed"
    # actions
    VALIDATION_STARTED = "action.validation_started"
    ACTION_VALIDATED = "action.validated"
    ACTION_REJECTED = "action.rejected"
    APPROVAL_REQUESTED = "action.approval_requested"
    APPROVAL_DECIDED = "action.approval_decided"
    ACTION_ADMITTED = "action.admitted"
    ACTION_EXECUTED = "action.executed"
    ACTION_FAILED = "action.failed"
    ACTION_CANCELLED = "action.cancelled"
    # task / safety
    TASK_STARTED = "task.started"
    TASK_COMPLETED = "task.completed"
    EMERGENCY_STOP = "safety.emergency_stop"
    EMERGENCY_RESET = "safety.emergency_reset"
    MODE_CHANGED = "safety.mode_changed"


@dataclass(frozen=True, slots=True)
class Event:
    """One immutable timeline entry. ``t_ns`` is monotonic ns from the session clock."""

    seq: int
    session_id: str
    t_ns: int
    kind: EventKind
    intent_version: int | None = None
    frame_id: int | None = None
    request_id: str | None = None
    action_id: str | None = None
    data: Mapping[str, Scalar] = field(default_factory=lambda: MappingProxyType({}))

    def as_dict(self) -> dict[str, Scalar | dict[str, Scalar]]:
        return {
            "seq": self.seq,
            "session_id": self.session_id,
            "t_ns": self.t_ns,
            "kind": self.kind.value,
            "intent_version": self.intent_version,
            "frame_id": self.frame_id,
            "request_id": self.request_id,
            "action_id": self.action_id,
            "data": dict(self.data),
        }


def _check_data(data: Mapping[str, object]) -> Mapping[str, Scalar]:
    clean: dict[str, Scalar] = {}
    for key, value in data.items():
        if value is not None and not isinstance(value, str | int | float | bool):
            raise TypeError(
                f"event data {key!r} must be a scalar, got {type(value).__name__} "
                "(payloads such as frames or audio must never enter the timeline)"
            )
        if isinstance(value, str) and len(value) > MAX_STRING_LEN:
            value = value[: MAX_STRING_LEN - 1] + "…"
        clean[key] = value
    return MappingProxyType(clean)


def new_session_id() -> str:
    return uuid.uuid4().hex[:12]


class Subscription:
    """Bounded, drop-oldest view of the event stream for one consumer (e.g. the UI)."""

    def __init__(self, bus: EventBus, maxsize: int, kinds: frozenset[EventKind] | None) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._bus = bus
        self._queue: asyncio.Queue[Event | None] = asyncio.Queue(maxsize=maxsize)
        self._kinds = kinds
        self.dropped = 0
        self.closed = False

    def _offer(self, event: Event) -> None:
        if self.closed or (self._kinds is not None and event.kind not in self._kinds):
            return
        if self._queue.full():
            self._queue.get_nowait()
            self.dropped += 1
        self._queue.put_nowait(event)

    async def get(self) -> Event | None:
        """Next event, or ``None`` once the subscription (or bus) is closed and drained."""
        if self.closed and self._queue.empty():
            return None
        return await self._queue.get()

    def close(self) -> None:
        """Detach from the bus and wake a waiting ``get`` with ``None``. Idempotent."""
        if self.closed:
            return
        self.closed = True
        self._bus._detach(self)
        if self._queue.full():
            self._queue.get_nowait()
            self.dropped += 1
        self._queue.put_nowait(None)

    async def __aiter__(self) -> AsyncIterator[Event]:
        while True:
            event = await self.get()
            if event is None:
                return
            yield event


Listener = Callable[[Event], None]


@dataclass(frozen=True, slots=True)
class ListenerFailure:
    listener: str
    event_seq: int
    error: str


class EventBus:
    """Append-only, bounded event recorder with listener and subscriber fan-out."""

    def __init__(
        self, clock: Clock, *, session_id: str | None = None, max_events: int = 100_000
    ) -> None:
        if max_events < 1:
            raise ValueError("max_events must be >= 1")
        self.clock = clock
        self.session_id = session_id or new_session_id()
        self._events: deque[Event] = deque(maxlen=max_events)
        self._seq = itertools.count(1)
        self._last_t_ns = -1
        self.published = 0
        self.evicted = 0
        self._listeners: list[Listener] = []
        self._subscriptions: list[Subscription] = []
        self.listener_failures: list[ListenerFailure] = []
        self.closed = False

    def publish(
        self,
        kind: EventKind,
        *,
        intent_version: int | None = None,
        frame_id: int | None = None,
        request_id: str | None = None,
        action_id: str | None = None,
        **data: object,
    ) -> Event:
        """Record an event and fan it out. Synchronous: never awaits."""
        if self.closed:
            raise RuntimeError("publish() on closed EventBus")
        t_ns = self.clock.now_ns()
        if t_ns < self._last_t_ns:  # defensive: the injected clock must be monotonic
            raise RuntimeError(f"clock went backwards: {t_ns} < {self._last_t_ns}")
        event = Event(
            seq=next(self._seq),
            session_id=self.session_id,
            t_ns=t_ns,
            kind=kind,
            intent_version=intent_version,
            frame_id=frame_id,
            request_id=request_id,
            action_id=action_id,
            data=_check_data(data),
        )
        self._last_t_ns = t_ns
        if len(self._events) == self._events.maxlen:
            self.evicted += 1
        self._events.append(event)
        self.published += 1
        for listener in tuple(self._listeners):
            try:
                listener(event)
            except Exception as exc:
                self._listeners.remove(listener)
                name = getattr(listener, "__qualname__", repr(listener))
                self.listener_failures.append(ListenerFailure(name, event.seq, repr(exc)))
                log.exception("event listener %s failed on event %d; detached", name, event.seq)
        for sub in tuple(self._subscriptions):
            sub._offer(event)
        return event

    def add_listener(self, listener: Listener) -> Callable[[], None]:
        """Register a synchronous listener. Returns a function that removes it."""
        self._listeners.append(listener)

        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    def subscribe(
        self, *, maxsize: int = 1024, kinds: Iterable[EventKind] | None = None
    ) -> Subscription:
        sub = Subscription(self, maxsize, frozenset(kinds) if kinds is not None else None)
        if self.closed:
            sub.close()
        else:
            self._subscriptions.append(sub)
        return sub

    def _detach(self, sub: Subscription) -> None:
        if sub in self._subscriptions:
            self._subscriptions.remove(sub)

    def events(self, *kinds: EventKind) -> list[Event]:
        """Retained events (oldest first), optionally filtered by kind."""
        if not kinds:
            return list(self._events)
        wanted = set(kinds)
        return [e for e in self._events if e.kind in wanted]

    def first(self, kind: EventKind, **match: object) -> Event | None:
        for e in self._events:
            if e.kind == kind and all(_field(e, k) == v for k, v in match.items()):
                return e
        return None

    @property
    def subscriber_count(self) -> int:
        return len(self._subscriptions)

    def close(self) -> None:
        """Close all subscriptions. Further publishes raise. Idempotent."""
        if self.closed:
            return
        self.closed = True
        for sub in tuple(self._subscriptions):
            sub.close()


def _field(event: Event, key: str) -> object:
    if key in ("intent_version", "frame_id", "request_id", "action_id", "seq"):
        return getattr(event, key)
    return event.data.get(key)
