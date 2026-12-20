"""AnnounceLoop: spoken status prompts, barge-in cancellation, fault isolation."""

from __future__ import annotations

import asyncio

import pytest

from livedesk.adapters.tts.base import RecordingTTS
from livedesk.core.clock import FakeClock
from livedesk.core.events import EventBus, EventKind
from livedesk.pipelines.announce import AnnounceLoop


class SlowTTS(RecordingTTS):
    """Takes ``seconds`` of (fake) time per prompt, like a real engine playing audio."""

    def __init__(self, clock: FakeClock, seconds: float) -> None:
        super().__init__()
        self.clock, self.seconds = clock, seconds
        self.finished: list[str] = []

    async def speak(self, text: str) -> None:
        self.spoken.append(text)
        await self.clock.sleep(self.seconds)
        self.finished.append(text)


class FlakyTTS(RecordingTTS):
    async def speak(self, text: str) -> None:
        if text == "Done.":
            raise RuntimeError("audio device lost")
        await super().speak(text)


async def started(loop: AnnounceLoop) -> asyncio.Task[None]:
    task = asyncio.create_task(loop.run())
    await asyncio.sleep(0)
    return task


async def stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_speaks_approval_done_and_estop_prompts_in_order() -> None:
    clock = FakeClock()
    bus = EventBus(clock)
    tts = RecordingTTS()
    task = await started(AnnounceLoop(tts, bus))
    bus.publish(EventKind.APPROVAL_REQUESTED, action_id="r1.0", action="click(10,20, 'Delete')")
    bus.publish(EventKind.TASK_COMPLETED, intent_version=1, summary="ok")
    bus.publish(EventKind.FRAME_CAPTURED, frame_id=3)  # not announced
    await clock.advance(0.0)
    assert list(tts.spoken) == ["Approval needed: click(10,20, 'Delete')", "Done."]
    bus.publish(EventKind.EMERGENCY_STOP, reason="user")
    await clock.advance(0.0)
    assert list(tts.spoken)[-1] == "Emergency stop."
    await stop(task)


@pytest.mark.asyncio
async def test_user_speech_cancels_the_prompt_and_drops_the_queue() -> None:
    clock = FakeClock()
    bus = EventBus(clock)
    tts = SlowTTS(clock, seconds=2.0)
    task = await started(AnnounceLoop(tts, bus))
    bus.publish(EventKind.APPROVAL_REQUESTED, action_id="a", action="click(1,1, 'Send')")
    bus.publish(EventKind.TASK_COMPLETED, intent_version=1)  # queued behind it
    await clock.advance(0.5)
    assert list(tts.spoken) == ["Approval needed: click(1,1, 'Send')"]
    bus.publish(EventKind.SPEECH_STARTED, speech_start_ns=clock.now_ns())  # barge-in
    await clock.advance(5.0)
    assert tts.finished == []  # cut off, not played to the end
    assert tts.cancelled == 1
    assert list(tts.spoken) == ["Approval needed: click(1,1, 'Send')"]  # queue dropped
    bus.publish(EventKind.TASK_COMPLETED, intent_version=2)  # later prompts still work
    await clock.advance(2.5)
    assert tts.finished == ["Done."]
    await stop(task)


@pytest.mark.asyncio
async def test_tts_failure_does_not_stop_the_loop() -> None:
    clock = FakeClock()
    bus = EventBus(clock)
    tts = FlakyTTS()
    task = await started(AnnounceLoop(tts, bus))
    bus.publish(EventKind.TASK_COMPLETED, intent_version=1)
    bus.publish(EventKind.EMERGENCY_STOP, reason="x")
    await clock.advance(0.0)
    assert not task.done()
    assert list(tts.spoken) == ["Emergency stop."]
    await stop(task)


@pytest.mark.asyncio
async def test_cancelling_the_loop_cancels_speech_and_detaches() -> None:
    clock = FakeClock()
    bus = EventBus(clock)
    tts = SlowTTS(clock, seconds=10.0)
    task = await started(AnnounceLoop(tts, bus))
    bus.publish(EventKind.TASK_COMPLETED, intent_version=1)
    await clock.advance(0.1)
    await stop(task)
    bus.publish(EventKind.TASK_COMPLETED, intent_version=2)  # listener removed
    await clock.advance(20.0)
    assert tts.finished == [] and list(tts.spoken) == ["Done."]
