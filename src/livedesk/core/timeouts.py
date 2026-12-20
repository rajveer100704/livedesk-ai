"""Clock-driven timeouts (resolves Q4).

``asyncio.timeout`` and ``asyncio.wait_for`` use the event loop's real clock, so
``FakeClock`` cannot drive them. :func:`with_timeout` races the awaitable against
``clock.sleep``: with ``MonotonicClock`` it behaves like ``asyncio.wait_for``, and with
``FakeClock`` the timeout fires exactly when the test advances past it.

Semantics:

* Returns the awaitable's result, or re-raises its exception.
* On timeout, cancels the work, **waits for it to finish cancelling** (no leaked
  task), then raises ``TimeoutError``.
* If the caller is cancelled, both the work and the timer are cancelled and awaited
  before ``CancelledError`` propagates.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any

from livedesk.core.clock import Clock


async def cancel_and_drain(fut: asyncio.Future[Any]) -> None:
    """Cancel ``fut`` and wait until it has finished.

    ``asyncio.wait`` never raises the future's own outcome, so a ``CancelledError``
    out of this function always means the **caller** was cancelled, and it
    propagates. Suppressing ``CancelledError`` around ``await fut`` instead would
    swallow a caller cancellation that arrives during the drain (defect found in
    Phase 2, regression tests in ``tests/unit/test_timeouts.py``). If the caller is
    cancelled mid-drain, ``fut`` is already cancelled and finishes on its own.
    """
    if fut.done():
        return
    fut.cancel()
    await asyncio.wait({fut})


async def with_timeout[T](clock: Clock, aw: Awaitable[T], seconds: float) -> T:
    work: asyncio.Future[T] = asyncio.ensure_future(aw)
    timer = asyncio.ensure_future(clock.sleep(seconds))
    try:
        pending: set[asyncio.Future[Any]] = {work, timer}
        await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        work.cancel()
        timer.cancel()
        await asyncio.wait(pending)  # a second cancellation propagates too
        raise
    if work.done():
        await cancel_and_drain(timer)
        return work.result()
    await cancel_and_drain(work)
    if work.cancelled():
        raise TimeoutError(f"operation exceeded {seconds:.3f}s")
    return work.result()  # finished in the same tick as the timer, or raised
