from __future__ import annotations

import asyncio
import json
import logging

import pytest

from livedesk.core.clock import FakeClock
from livedesk.core.events import MAX_STRING_LEN, Event, EventBus, EventKind


def make_bus(**kw: int) -> tuple[FakeClock, EventBus]:
    clock = FakeClock()
    return clock, EventBus(clock, session_id="s1", **kw)


@pytest.mark.asyncio
async def test_sequence_and_monotonic_timestamps() -> None:
    clock, bus = make_bus()
    e1 = bus.publish(EventKind.FRAME_CAPTURED, frame_id=1)
    await clock.advance(0.010)
    e2 = bus.publish(EventKind.FRAME_CAPTURED, frame_id=2)
    e3 = bus.publish(EventKind.SCREEN_CHANGED, frame_id=2, score=0.5)
    assert [e.seq for e in (e1, e2, e3)] == [1, 2, 3]
    assert (e1.t_ns, e2.t_ns, e3.t_ns) == (0, 10_000_000, 10_000_000)
    assert all(e.session_id == "s1" for e in bus.events())
    assert bus.events(EventKind.SCREEN_CHANGED) == [e3]
    assert bus.first(EventKind.FRAME_CAPTURED, frame_id=2) is e2


@pytest.mark.asyncio
async def test_concurrent_publishers_are_totally_ordered() -> None:
    _, bus = make_bus()

    async def publisher(n: int) -> None:
        for i in range(20):
            bus.publish(EventKind.ACTION_PROPOSED, publisher=n, i=i)
            await asyncio.sleep(0)

    await asyncio.gather(*(publisher(n) for n in range(50)))
    events = bus.events()
    assert [e.seq for e in events] == list(range(1, 1001))
    for n in range(50):  # each publisher's own order is preserved
        mine = [e.data["i"] for e in events if e.data["publisher"] == n]
        assert mine == list(range(20))


def test_retention_is_bounded_and_evictions_counted() -> None:
    _, bus = make_bus(max_events=10)
    for i in range(25):
        bus.publish(EventKind.FRAME_CAPTURED, frame_id=i + 1)
    kept = bus.events()
    assert len(kept) == 10
    assert [e.seq for e in kept] == list(range(16, 26))
    assert (bus.published, bus.evicted) == (25, 15)


def test_payloads_cannot_enter_the_timeline() -> None:
    _, bus = make_bus()
    with pytest.raises(TypeError, match="scalar"):
        bus.publish(EventKind.FRAME_CAPTURED, image=b"\x89PNG")
    with pytest.raises(TypeError, match="scalar"):
        bus.publish(EventKind.FRAME_CAPTURED, pixels=[1, 2, 3])
    e = bus.publish(EventKind.TRANSCRIPT_FINAL, text="x" * 5000)
    assert isinstance(e.data["text"], str) and len(e.data["text"]) == MAX_STRING_LEN
    assert bus.published == 1  # rejected publishes leave no trace
    json.dumps([ev.as_dict() for ev in bus.events()])


def test_event_data_is_read_only() -> None:
    _, bus = make_bus()
    e = bus.publish(EventKind.FRAME_CAPTURED, a=1)
    with pytest.raises(TypeError):
        e.data["a"] = 2  # type: ignore[index]


@pytest.mark.asyncio
async def test_slow_subscriber_drops_oldest_and_never_blocks_publisher() -> None:
    _, bus = make_bus()
    sub = bus.subscribe(maxsize=3)
    for i in range(10):
        bus.publish(EventKind.FRAME_CAPTURED, frame_id=i + 1)  # synchronous, never blocks
    got = [await sub.get() for _ in range(3)]
    assert [e.frame_id for e in got if e is not None] == [8, 9, 10]
    assert sub.dropped == 7
    assert bus.published == 10 and len(bus.events()) == 10  # recorder unaffected


@pytest.mark.asyncio
async def test_subscription_kind_filter_and_iteration_end_on_close() -> None:
    _, bus = make_bus()
    sub = bus.subscribe(kinds=[EventKind.ACTION_EXECUTED])
    received: list[Event] = []

    async def consume() -> None:
        async for e in sub:
            received.append(e)

    task = asyncio.create_task(consume())
    bus.publish(EventKind.FRAME_CAPTURED)
    bus.publish(EventKind.ACTION_EXECUTED, action_id="a1")
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(task, 1)
    assert [e.action_id for e in received] == ["a1"]
    assert bus.subscriber_count == 0
    with pytest.raises(RuntimeError, match="closed"):
        bus.publish(EventKind.FRAME_CAPTURED)
    late = bus.subscribe()
    assert late.closed and await late.get() is None


@pytest.mark.asyncio
async def test_cancelled_consumer_does_not_lose_or_corrupt_subscription() -> None:
    _, bus = make_bus()
    sub = bus.subscribe()
    waiter = asyncio.create_task(sub.get())
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    bus.publish(EventKind.FRAME_CAPTURED, frame_id=1)
    e = await asyncio.wait_for(sub.get(), 1)
    assert e is not None and e.frame_id == 1


@pytest.mark.asyncio
async def test_disconnected_subscriber_is_detached() -> None:
    _, bus = make_bus()
    sub = bus.subscribe()
    waiter = asyncio.create_task(sub.get())
    await asyncio.sleep(0)
    sub.close()
    assert await asyncio.wait_for(waiter, 1) is None
    assert bus.subscriber_count == 0
    bus.publish(EventKind.FRAME_CAPTURED)  # no error after detach


def test_failing_listener_is_detached_reported_and_isolated(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, bus = make_bus()
    seen: list[int] = []

    def bad(e: Event) -> None:
        raise ValueError("listener bug")

    bus.add_listener(bad)
    bus.add_listener(lambda e: seen.append(e.seq))
    with caplog.at_level(logging.ERROR):
        bus.publish(EventKind.FRAME_CAPTURED)
        bus.publish(EventKind.FRAME_CAPTURED)
    assert seen == [1, 2]  # the healthy listener kept receiving
    assert len(bus.listener_failures) == 1
    assert "listener bug" in bus.listener_failures[0].error
    assert any("detached" in r.getMessage() for r in caplog.records)


def test_remove_listener() -> None:
    _, bus = make_bus()
    seen: list[int] = []
    remove = bus.add_listener(lambda e: seen.append(e.seq))
    bus.publish(EventKind.FRAME_CAPTURED)
    remove()
    remove()  # idempotent
    bus.publish(EventKind.FRAME_CAPTURED)
    assert seen == [1]


def test_sessions_are_separate() -> None:
    clock = FakeClock()
    a, b = EventBus(clock), EventBus(clock)
    assert a.session_id != b.session_id
    a.publish(EventKind.FRAME_CAPTURED)
    eb = b.publish(EventKind.FRAME_CAPTURED)
    assert eb.seq == 1 and eb.session_id == b.session_id
    assert len(a.events()) == len(b.events()) == 1


def test_non_monotonic_clock_is_rejected() -> None:
    class Backwards(FakeClock):
        values = iter([10, 5])

        def now_ns(self) -> int:
            return next(self.values)

    bus = EventBus(Backwards())
    bus.publish(EventKind.FRAME_CAPTURED)
    with pytest.raises(RuntimeError, match="backwards"):
        bus.publish(EventKind.FRAME_CAPTURED)
