from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest

from livedesk.adapters.audio.base import Segment, SyntheticAudioSource
from livedesk.adapters.audio.vad import EnergyVAD
from livedesk.adapters.stt.base import ScriptedSTT
from livedesk.core.cells import StateCell
from livedesk.core.clock import FakeClock
from livedesk.core.events import Event, EventBus, EventKind
from livedesk.core.intent import AdmissionVerdict, IntentConfig, IntentManager, IntentState
from livedesk.core.metrics import MetricsRegistry
from livedesk.core.state import AudioState
from livedesk.pipelines.listen import ListenLoop

OPEN = "open the browser and search for machine learning courses"


class Rig:
    def __init__(self, script: Sequence[Segment], utterances: Sequence[str | None]) -> None:
        self.clock = FakeClock()
        self.bus = EventBus(self.clock)
        self.intent_cell = StateCell("intent", IntentState())
        self.intent = IntentManager(
            self.intent_cell.claim_writer("intent"), self.clock, self.bus,
            config=IntentConfig(max_hold_s=5, final_grace_s=0.5),
        )  # fmt: skip
        self.intent.set_instruction(OPEN)
        self.audio_cell = StateCell("audio", AudioState())
        self.loop = ListenLoop(
            SyntheticAudioSource(self.clock, script),
            EnergyVAD(),
            ScriptedSTT(self.clock, utterances, words_per_second=4, final_latency_s=0.1),
            self.intent, self.audio_cell.claim_writer("listen"), self.bus,
            MetricsRegistry(self.clock),
        )  # fmt: skip
        self.admission_at_speech_start: list[AdmissionVerdict | None] = []
        self.bus.add_listener(self._on_event)

    def _on_event(self, e: Event) -> None:
        if e.kind is EventKind.SPEECH_STARTED:
            # the very moment speech is reported, the old intent must already be held
            self.admission_at_speech_start.append(
                self.intent_cell.get().admission_rejection(1, self.clock.now_ns())
            )

    async def run_to_end(self) -> None:
        task = asyncio.create_task(self.loop.run())
        while not task.done():
            await self.clock.advance(0.02)
        task.result()


@pytest.mark.asyncio
async def test_spoken_interruption_becomes_new_committed_intent() -> None:
    r = Rig(
        [Segment("silence", 0.3), Segment("speech", 1.5), Segment("silence", 1.0)],
        ["actually open my calendar"],
    )
    await r.run_to_end()
    s = r.intent_cell.get()
    assert (s.committed_version, s.committed_text) == (2, "actually open my calendar")
    assert r.admission_at_speech_start == [AdmissionVerdict.DISPATCH_HELD]
    started = r.bus.first(EventKind.SPEECH_STARTED)
    assert started is not None
    kinds = [e.kind for e in r.bus.events() if e.seq >= started.seq]  # skip the v1 commit
    first_partial = kinds.index(EventKind.TRANSCRIPT_PARTIAL)
    assert kinds[0] is EventKind.SPEECH_STARTED and first_partial > 0
    assert kinds.index(EventKind.INTENT_SUPERSEDING) < kinds.index(EventKind.INTENT_COMMITTED)
    ended = r.bus.first(EventKind.SPEECH_ENDED)
    assert ended is not None and ended.data["speech_end_ns"] == 1_800_000_000
    assert r.audio_cell.get().chunks == 140 and not r.audio_cell.get().mic_active
    assert s.admission_rejection(2, r.clock.now_ns()) is None


@pytest.mark.asyncio
async def test_cough_holds_briefly_then_releases_without_changing_intent() -> None:
    r = Rig(
        [Segment("silence", 0.3), Segment("noise", 0.12, 0.5), Segment("silence", 1.5)],
        [None],
    )
    await r.run_to_end()
    s = r.intent_cell.get()
    assert s.committed_version == 1
    assert r.admission_at_speech_start == [AdmissionVerdict.DISPATCH_HELD]
    assert s.admission_rejection(1, r.clock.now_ns()) is None
    assert r.bus.first(EventKind.DISPATCH_RELEASED, released="speech") is not None


@pytest.mark.asyncio
async def test_spoken_stop() -> None:
    r = Rig([Segment("silence", 0.2), Segment("speech", 0.6), Segment("silence", 1.0)], ["stop"])
    await r.run_to_end()
    s = r.intent_cell.get()
    assert s.is_stop and s.committed_version == 2


@pytest.mark.asyncio
async def test_listen_loop_cancellation_closes_everything() -> None:
    r = Rig([Segment("speech", 30.0)], ["a very long utterance that never ends"])
    task = asyncio.create_task(r.loop.run())
    await r.clock.advance(1.0)
    assert r.audio_cell.get().speech
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not r.audio_cell.get().mic_active
    others = {t for t in asyncio.all_tasks() if t is not asyncio.current_task()}
    assert others == set()
