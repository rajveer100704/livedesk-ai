"""Property-based tests for LatestFrameBuffer.

1. A stateful model check: random interleavings of put / get_nowait / peek / close
   are compared against a trivial reference model after every step.
2. Randomised async producer/consumer schedules on a FakeClock: the accounting
   invariant, latest-frame preference, id ordering and bounded liveness of payloads
   hold for every schedule.
"""

from __future__ import annotations

import asyncio

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from livedesk.core.buffers import BufferClosedError, FrameOrderError, LatestFrameBuffer
from livedesk.core.clock import FakeClock
from tests.support import Payload, PayloadTracker, make_frame


class LatestFrameBufferMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.buf: LatestFrameBuffer[int] = LatestFrameBuffer()
        # reference model
        self.next_id = 1
        self.latest_id: int | None = None
        self.pending = False
        self.received = self.consumed = self.dropped = 0
        self.consumed_ids: list[int] = []
        self.closed = False

    @precondition(lambda self: not self.closed)
    @rule(gap=st.integers(min_value=1, max_value=5))
    def put(self, gap: int) -> None:
        fid = self.next_id + gap - 1
        dropped = self.buf.put(make_frame(fid, fid))
        if self.pending:
            assert dropped is not None and dropped.frame_id == self.latest_id
            self.dropped += 1
        else:
            assert dropped is None
        self.next_id = fid + 1
        self.latest_id = fid
        self.pending = True
        self.received += 1

    @precondition(lambda self: not self.closed and self.latest_id is not None)
    @rule(back=st.integers(min_value=0, max_value=3))
    def put_out_of_order(self, back: int) -> None:
        assert self.latest_id is not None
        bad = max(1, self.latest_id - back)
        with pytest.raises(FrameOrderError):
            self.buf.put(make_frame(bad, bad))

    @precondition(lambda self: not self.closed)
    @rule()
    def get_nowait(self) -> None:
        got = self.buf.get_nowait()
        if self.pending:
            assert got is not None and got.frame_id == self.latest_id
            self.consumed += 1
            self.consumed_ids.append(got.frame_id)
            self.pending = False
        else:
            assert got is None

    @rule()
    def peek(self) -> None:
        latest = self.buf.peek_latest()
        if self.closed or self.latest_id is None:
            assert latest is None
        else:
            assert latest is not None and latest.frame_id == self.latest_id

    @rule()
    def close(self) -> None:
        self.buf.close()
        if not self.closed and self.pending:
            self.dropped += 1
        self.pending = False
        self.closed = True

    @precondition(lambda self: self.closed)
    @rule()
    def ops_after_close_fail(self) -> None:
        with pytest.raises(BufferClosedError):
            self.buf.get_nowait()
        with pytest.raises(BufferClosedError):
            self.buf.put(make_frame(self.next_id, 0))

    @invariant()
    def accounting_matches_model_and_balances(self) -> None:
        s = self.buf.stats
        assert (s.received, s.consumed, s.dropped, s.pending) == (
            self.received,
            self.consumed,
            self.dropped,
            int(self.pending),
        )
        assert s.balanced
        assert s.pending in (0, 1)
        assert self.consumed_ids == sorted(set(self.consumed_ids))  # strictly increasing


TestLatestFrameBufferStateful = LatestFrameBufferMachine.TestCase
TestLatestFrameBufferStateful.settings = settings(max_examples=200, stateful_step_count=60)


@settings(max_examples=150, deadline=None)
@given(
    produce_gaps_ms=st.lists(st.integers(min_value=0, max_value=100), min_size=1, max_size=80),
    consume_ms=st.lists(st.integers(min_value=0, max_value=400), min_size=1, max_size=40),
)
def test_async_schedules_preserve_invariants(
    produce_gaps_ms: list[int], consume_ms: list[int]
) -> None:
    """For arbitrary producer gaps and consumer processing times (including zero),
    the buffer balances, never hands out a stale frame, and keeps at most two
    payloads alive (buffered + the one being created/processed)."""

    async def scenario() -> tuple[list[int], int, int]:
        clock = FakeClock()
        buf: LatestFrameBuffer[Payload] = LatestFrameBuffer()
        consumed: list[int] = []
        payloads = PayloadTracker()

        async def producer() -> None:
            for i, gap in enumerate(produce_gaps_ms, start=1):
                buf.put(make_frame(i, payloads.new(i), captured_at_ns=clock.now_ns()))
                payloads.observe()
                await clock.sleep(gap / 1000)

        async def consumer() -> None:
            for ms in consume_ms:
                frame = await buf.get()
                assert frame.frame_id == buf.stats.last_put_id  # newest at take time
                consumed.append(frame.frame_id)
                payloads.observe()
                del frame
                await clock.sleep(ms / 1000)

        prod = asyncio.create_task(producer())
        cons = asyncio.create_task(consumer())
        horizon = (sum(produce_gaps_ms) + sum(consume_ms)) / 1000 + 1
        await clock.advance(horizon)
        assert prod.done()
        buf.close()
        await asyncio.gather(cons, return_exceptions=True)
        s = buf.stats
        assert s.balanced and s.pending == 0
        assert s.received == len(produce_gaps_ms)
        assert s.consumed == len(consumed)
        return consumed, payloads.max_alive, s.dropped

    consumed, max_alive, dropped = asyncio.run(scenario())
    assert consumed == sorted(set(consumed))
    assert max_alive <= 2
    assert dropped == len(produce_gaps_ms) - len(consumed)
