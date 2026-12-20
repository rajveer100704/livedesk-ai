"""LatestFrameBuffer: a capacity-one mailbox with replacement semantics.

Spec sections 2-3: capture may run at ~30 FPS while inference consumes ~2 FPS. Queuing
every frame would grow memory without bound and feed the model stale screens. This
buffer instead:

* ``put`` **never blocks**. A new frame replaces the held one. If the replaced frame
  was never consumed, it is counted as *dropped* and its reference is released at once.
* ``get`` waits for an unconsumed frame and returns the **newest** one. Each frame is
  delivered to at most one ``get`` caller.
* ``peek_latest`` returns the newest frame without consuming it (for freshness checks
  and the UI). It does not affect accounting.

Accounting is exact. At every instant::

    received == consumed + dropped + pending        (pending in {0, 1})

Memory: the buffer holds a reference to at most one frame, the latest. That frame is
both the pending frame and the peek target. Memory use is therefore independent of
the capture rate.

Why not ``asyncio.Queue(maxsize=1)``: ``put`` on a full queue blocks the producer (or
raises with ``put_nowait``) instead of replacing the stale item (D-005).

Threading: event-loop thread only. Capture threads must hand frames over with
``loop.call_soon_threadsafe(buffer.put, frame)``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from livedesk.core.frames import Frame, FrameMeta
from livedesk.core.metrics import Count, Counter, MetricsRegistry, Stage


class BufferClosedError(Exception):
    """Raised by buffer operations after :meth:`LatestFrameBuffer.close`."""


class FrameOrderError(ValueError):
    """Raised when a frame id is not strictly greater than the previous one put."""


@dataclass(frozen=True, slots=True)
class FrameBufferStats:
    received: int
    consumed: int
    dropped: int
    pending: int
    last_put_id: int
    last_consumed_id: int
    closed: bool

    @property
    def balanced(self) -> bool:
        return self.received == self.consumed + self.dropped + self.pending


class LatestFrameBuffer[P]:
    """Capacity-one, replace-on-put frame mailbox. See module docstring."""

    def __init__(self, metrics: MetricsRegistry | None = None) -> None:
        self._metrics = metrics
        if metrics is not None:
            self._received = metrics.counter(Count.FRAMES_RECEIVED)
            self._consumed = metrics.counter(Count.FRAMES_CONSUMED)
            self._dropped = metrics.counter(Count.FRAMES_DROPPED)
        else:
            self._received = Counter(Count.FRAMES_RECEIVED)
            self._consumed = Counter(Count.FRAMES_CONSUMED)
            self._dropped = Counter(Count.FRAMES_DROPPED)
        self._latest: Frame[P] | None = None
        self._pending = False
        self._last_put_id = 0
        self._last_consumed_id = 0
        self._closed = False
        # Invariant: _available.is_set() == (self._pending or self._closed)
        self._available = asyncio.Event()

    # -- producer side --------------------------------------------------------------

    def put(self, frame: Frame[P]) -> FrameMeta | None:
        """Store ``frame`` as the latest. Never blocks.

        Returns the metadata of the frame it dropped (replaced while still
        unconsumed), or ``None``. Raises :class:`FrameOrderError` if ids are not
        strictly increasing, and :class:`BufferClosedError` after ``close()``. A
        rejected frame is not counted as received.
        """
        if self._closed:
            raise BufferClosedError("put() on closed LatestFrameBuffer")
        if frame.frame_id <= self._last_put_id:
            raise FrameOrderError(
                f"frame_id {frame.frame_id} not greater than last put {self._last_put_id}"
            )
        dropped: FrameMeta | None = None
        if self._pending:
            assert self._latest is not None
            dropped = self._latest.meta
            self._dropped.inc()
        self._latest = frame  # releases our reference to the replaced frame
        self._last_put_id = frame.frame_id
        self._pending = True
        self._received.inc()
        self._available.set()
        return dropped

    # -- consumer side --------------------------------------------------------------

    async def get(self) -> Frame[P]:
        """Wait for an unconsumed frame and take the newest one.

        Cancellation-safe: a cancelled ``get`` consumes nothing. Raises
        :class:`BufferClosedError` if the buffer is or becomes closed. Use
        ``asyncio.timeout`` for a deadline.
        """
        while True:
            if self._closed:
                raise BufferClosedError("get() on closed LatestFrameBuffer")
            if self._pending:
                return self._take()
            await self._available.wait()

    def get_nowait(self) -> Frame[P] | None:
        """Take the pending frame if there is one, else return ``None``."""
        if self._closed:
            raise BufferClosedError("get_nowait() on closed LatestFrameBuffer")
        return self._take() if self._pending else None

    def peek_latest(self) -> Frame[P] | None:
        """Newest frame ever put (consumed or not), without consuming it."""
        return self._latest

    # -- lifecycle ------------------------------------------------------------------

    def close(self) -> None:
        """Close the buffer: wake all waiters with ``BufferClosedError``.

        A frame still pending is counted as dropped (the ``dropped`` counter covers both
        frames replaced before consumption and the one discarded at close), so the final
        accounting balances with ``pending == 0``. The frame reference is released. Idempotent.
        """
        if self._closed:
            return
        self._closed = True
        if self._pending:
            self._pending = False
            self._dropped.inc()
        self._latest = None
        self._available.set()

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def stats(self) -> FrameBufferStats:
        return FrameBufferStats(
            received=self._received.value,
            consumed=self._consumed.value,
            dropped=self._dropped.value,
            pending=1 if self._pending else 0,
            last_put_id=self._last_put_id,
            last_consumed_id=self._last_consumed_id,
            closed=self._closed,
        )

    # -- internals ------------------------------------------------------------------

    def _take(self) -> Frame[P]:
        frame = self._latest
        assert frame is not None and self._pending
        # Compute and validate the metric *before* changing state. A failure (frame
        # stamped by a different clock than the registry's) must leave the frame
        # pending, not consume it and lose it.
        age_ns: int | None = None
        if self._metrics is not None:
            age_ns = frame.meta.age_ns(self._metrics.clock.now_ns())
            if age_ns < 0:
                raise ValueError(
                    f"frame {frame.frame_id} captured_at_ns is {-age_ns} ns in the future of "
                    "the metrics clock: frames and metrics must share one Clock"
                )
        self._pending = False
        self._available.clear()
        self._last_consumed_id = frame.frame_id
        self._consumed.inc()
        if self._metrics is not None and age_ns is not None:
            self._metrics.latency(Stage.OBSERVE_FRAME_AGE_AT_CONSUME).record_ns(age_ns)
        return frame
