"""Clock abstraction.

All latency arithmetic in LiveDesk uses **monotonic nanoseconds** (``now_ns``).
Wall-clock time (``wall_time_ns``) exists only for labelling reports and must never be
subtracted to compute a duration.

Two implementations:

* :class:`MonotonicClock`: production. Wraps ``time.monotonic_ns`` and ``asyncio.sleep``.
* :class:`FakeClock`: deterministic tests. Time moves only when the test calls
  :meth:`FakeClock.advance`, and sleepers wake in ``(deadline, registration order)`` order.

Every component takes a ``Clock`` by injection. Nothing reads ``time`` directly.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import time
from typing import Final, Protocol, runtime_checkable

NS_PER_SECOND: Final = 1_000_000_000
NS_PER_MS: Final = 1_000_000


def seconds_to_ns(seconds: float) -> int:
    """Convert seconds to integer nanoseconds (rounded to nearest)."""
    return round(seconds * NS_PER_SECOND)


def ns_to_ms(ns: int) -> float:
    """Convert nanoseconds to float milliseconds (for display only)."""
    return ns / NS_PER_MS


@runtime_checkable
class Clock(Protocol):
    """Time source injected into every timing-sensitive component."""

    def now_ns(self) -> int:
        """Monotonic time in nanoseconds. Only differences are meaningful."""
        ...

    def wall_time_ns(self) -> int:
        """Wall-clock time (Unix epoch, ns). For labels only, never for durations."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Suspend the calling task for ``seconds`` of this clock's time."""
        ...


class MonotonicClock:
    """Production clock backed by the OS monotonic clock."""

    __slots__ = ()

    def now_ns(self) -> int:
        return time.monotonic_ns()

    def wall_time_ns(self) -> int:
        return time.time_ns()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(max(0.0, seconds))


class FakeClock:
    """Manually advanced clock for deterministic async tests.

    Semantics:

    * ``now_ns()`` changes only through :meth:`advance` / :meth:`advance_ns` /
      :meth:`advance_to_next`.
    * ``sleep(s)`` that rounds to ``<= 0`` ns yields once to the event loop, like
      ``asyncio.sleep(0)``.
    * ``sleep(s)`` of at least 1 ns parks the task until fake time reaches ``now + s``.
    * ``advance`` steps through every pending deadline up to the target in
      ``(deadline, registration order)`` order. At each step it sets ``now`` to that
      deadline, wakes the sleepers due then, and yields ``settle_iterations`` times so
      woken tasks run (and can register new sleeps) before time moves on.

    Determinism: asyncio runs ready callbacks in FIFO order and nothing here does real
    I/O, so a given test produces the same interleaving every run.
    ``settle_iterations`` must cover the longest chain of ready-callback hops a woken
    task needs before it blocks again. The default is generous for the primitives in
    this package. If a test needs more, raise it explicitly.

    Only one ``advance*`` call may run at a time. Overlapping calls raise
    ``RuntimeError``, because a slower, shorter advance would otherwise move time
    backwards when it finishes.

    Limitations (D-020):

    * If a woken task needs more ready-callback hops than ``settle_iterations`` before it
      sleeps again, time moves on first. The result is still deterministic, but that
      task sees later timestamps than a real loop would give it. Raise
      ``settle_iterations`` for such tests.
    * It only virtualises time that flows through this object. ``asyncio.timeout``,
      ``asyncio.wait_for(timeout=...)`` and ``loop.call_later`` still use the real
      loop clock. Components that need fakeable timeouts must build them on the
      injected ``Clock``.

    Not thread-safe. Use from one event loop only.
    """

    def __init__(
        self,
        start_ns: int = 0,
        *,
        wall_start_ns: int = 1_700_000_000 * NS_PER_SECOND,
        settle_iterations: int = 32,
    ) -> None:
        if settle_iterations < 1:
            raise ValueError("settle_iterations must be >= 1")
        self._now_ns = start_ns
        self._start_ns = start_ns
        self._wall_start_ns = wall_start_ns
        self._settle_iterations = settle_iterations
        self._seq = itertools.count()
        self._sleepers: list[tuple[int, int, asyncio.Future[None]]] = []
        self._advancing = False

    # -- Clock protocol -------------------------------------------------------------

    def now_ns(self) -> int:
        return self._now_ns

    def wall_time_ns(self) -> int:
        return self._wall_start_ns + (self._now_ns - self._start_ns)

    async def sleep(self, seconds: float) -> None:
        delta_ns = seconds_to_ns(seconds)
        if delta_ns <= 0:
            await asyncio.sleep(0)
            return
        deadline = self._now_ns + delta_ns
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        heapq.heappush(self._sleepers, (deadline, next(self._seq), fut))
        # If the task is cancelled, the future is cancelled too. advance() skips it.
        await fut

    # -- Test control ---------------------------------------------------------------

    @property
    def pending_sleepers(self) -> int:
        """Number of tasks currently parked in :meth:`sleep` (cancelled ones excluded)."""
        return sum(1 for _, _, fut in self._sleepers if not fut.done())

    def next_deadline_ns(self) -> int | None:
        """Earliest pending deadline, or ``None`` if nobody is sleeping."""
        self._discard_done_head()
        return self._sleepers[0][0] if self._sleepers else None

    async def settle(self) -> None:
        """Yield to the event loop so ready tasks can run without moving time."""
        for _ in range(self._settle_iterations):
            await asyncio.sleep(0)

    async def advance(self, seconds: float) -> None:
        """Advance fake time by ``seconds``, waking sleepers in deadline order."""
        await self.advance_ns(seconds_to_ns(seconds))

    async def advance_ns(self, delta_ns: int) -> None:
        if delta_ns < 0:
            raise ValueError("cannot move a monotonic clock backwards")
        if self._advancing:
            raise RuntimeError("FakeClock.advance is already running; calls must not overlap")
        self._advancing = True
        try:
            target = self._now_ns + delta_ns
            await self.settle()
            while True:
                deadline = self.next_deadline_ns()
                if deadline is None or deadline > target:
                    break
                self._now_ns = deadline
                self._wake_due()
                await self.settle()
            self._now_ns = target
            await self.settle()
        finally:
            self._advancing = False

    async def advance_to_next(self) -> bool:
        """Jump to the next pending deadline and wake its sleepers.

        Returns ``False`` (and leaves time unchanged) if nobody is sleeping.
        """
        await self.settle()
        deadline = self.next_deadline_ns()
        if deadline is None:
            return False
        await self.advance_ns(deadline - self._now_ns)
        return True

    # -- internals ------------------------------------------------------------------

    def _discard_done_head(self) -> None:
        while self._sleepers and self._sleepers[0][2].done():
            heapq.heappop(self._sleepers)

    def _wake_due(self) -> None:
        while self._sleepers and self._sleepers[0][0] <= self._now_ns:
            _, _, fut = heapq.heappop(self._sleepers)
            if not fut.done():
                fut.set_result(None)
