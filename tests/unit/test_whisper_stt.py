"""WhisperSTT streaming logic and WER, with a fake transcriber (no model needed)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pytest
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioChunk
from livedesk.adapters.stt.base import TranscriptEvent, TranscriptKind
from livedesk.adapters.stt.wer import corpus_wer, normalize, word_errors
from livedesk.adapters.stt.whisper import TranscriptResult, WhisperSTT, WhisperSTTConfig
from livedesk.core.clock import FakeClock

RATE = 16_000
CHUNK = 320  # 20 ms


@dataclass
class FakeTranscriber:
    """Returns ``reply(audio_seconds)``; optionally blocks until ``gate`` is set."""

    reply: Callable[[float], TranscriptResult] = lambda s: TranscriptResult(f"words {s:.1f}")
    gate: threading.Event | None = None
    fail: bool = False
    name: str = "fake"
    calls: list[float] = field(default_factory=list)
    loaded: int = 0

    def load(self) -> None:
        self.loaded += 1

    def transcribe(self, audio: NDArray[np.float32], sample_rate: int) -> TranscriptResult:
        seconds = len(audio) / sample_rate
        self.calls.append(seconds)
        if self.gate is not None:
            self.gate.wait(5)
        if self.fail:
            raise RuntimeError("engine crashed")
        return self.reply(seconds)


def chunk(seq: int) -> AudioChunk:
    return AudioChunk(seq, seq * 20_000_000, RATE, np.full(CHUNK, 0.1, np.float32))


async def feed(stt: WhisperSTT, *, silence: int = 0, speech: int = 0, start: int = 0) -> int:
    seq = start
    for _ in range(silence):
        seq += 1
        await stt.send(chunk(seq), speech=False)
    for _ in range(speech):
        seq += 1
        await stt.send(chunk(seq), speech=True)
    return seq


async def settle(rounds: int = 30) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0.001)


async def collect(stt: WhisperSTT) -> list[TranscriptEvent]:
    await stt.close()
    return [e async for e in stt.events()]


def make(tr: FakeTranscriber, **cfg: float) -> tuple[WhisperSTT, FakeClock]:
    clock = FakeClock()
    return WhisperSTT(clock, tr, WhisperSTTConfig(**cfg)), clock  # type: ignore[arg-type]


# -- WER -------------------------------------------------------------------------------
def test_wer_normalises_case_and_punctuation_and_counts_edits() -> None:
    assert normalize("Open my Calendar, please!") == ["open", "my", "calendar", "please"]
    assert word_errors("open my calendar", "Open my calendar.").wer == 0.0
    r = word_errors("search for machine learning courses", "search machine learning horses now")
    assert (r.errors, r.words) == (3, 5)  # deletion + substitution + insertion
    assert corpus_wer([("a b", "a b"), ("c d", "c")]).wer == pytest.approx(0.25)


# -- streaming behaviour ---------------------------------------------------------------
@pytest.mark.asyncio
async def test_partials_during_speech_and_one_final_with_preroll() -> None:
    tr = FakeTranscriber()
    stt, _ = make(tr, partial_interval_s=0.4, min_partial_audio_s=0.4, preroll_s=0.2)
    await stt.start()
    seq = await feed(stt, silence=20)  # 0.4 s of silence; the preroll keeps 0.2 s
    for _ in range(4):  # 4 x 0.4 s of speech, letting each partial finish
        seq = await feed(stt, speech=20, start=seq)
        await settle()
    await stt.end_utterance()
    events = await collect(stt)
    kinds = [e.kind for e in events]
    assert kinds.count(TranscriptKind.FINAL) == 1 and kinds[-1] is TranscriptKind.FINAL
    assert kinds.count(TranscriptKind.PARTIAL) >= 3
    assert tr.calls[-1] == pytest.approx(1.6 + 0.2, abs=0.021)  # speech plus preroll
    assert {e.utterance for e in events} == {0} and tr.loaded == 1
    final = events[-1]
    assert final.latency_ms is not None and final.confidence == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_a_partial_is_skipped_not_queued_while_the_engine_is_busy() -> None:
    gate = threading.Event()
    tr = FakeTranscriber(gate=gate)
    stt, _ = make(tr, partial_interval_s=0.2, min_partial_audio_s=0.2)
    seq = await feed(stt, speech=10)
    await settle()  # first partial now blocked inside the engine
    await feed(stt, speech=40, start=seq)
    assert stt.stats.partials_skipped >= 3 and len(tr.calls) == 1
    gate.set()
    await stt.end_utterance()
    assert sum(e.kind is TranscriptKind.FINAL for e in await collect(stt)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [
        TranscriptResult(""),  # nothing recognised
        TranscriptResult("you", no_speech_prob=0.9),  # Whisper says: not speech
        TranscriptResult("thank you", avg_logprob=-2.5),  # very low confidence
    ],
    ids=["empty", "no-speech", "low-confidence"],
)
async def test_noise_and_doubtful_results_never_become_transcripts(
    result: TranscriptResult,
) -> None:
    stt, _ = make(FakeTranscriber(reply=lambda s: result), partial_interval_s=0.2)
    await feed(stt, speech=30)
    await settle()
    await stt.end_utterance()
    assert await collect(stt) == []
    assert stt.stats.rejected == 1


@pytest.mark.asyncio
async def test_engine_failure_or_timeout_produces_no_final() -> None:
    crash, _ = make(FakeTranscriber(fail=True), partial_interval_s=9)
    await feed(crash, speech=10)
    await crash.end_utterance()
    assert await collect(crash) == [] and crash.stats.errors == 1

    gate = threading.Event()
    slow, clock = make(FakeTranscriber(gate=gate), partial_interval_s=9, final_timeout_s=1.0)
    await feed(slow, speech=10)
    await slow.end_utterance()
    await settle()
    await clock.advance(1.5)  # past final_timeout_s on the injected clock
    await settle()
    gate.set()
    assert await collect(slow) == [] and slow.stats.timeouts == 1


@pytest.mark.asyncio
async def test_a_blocked_partial_is_delivered_before_its_final() -> None:
    gate = threading.Event()
    stt, _ = make(FakeTranscriber(gate=gate), partial_interval_s=0.2, min_partial_audio_s=0.2)
    await feed(stt, speech=10)
    await settle()  # partial blocked in the engine
    await stt.end_utterance()  # final queued behind it (one worker thread)
    gate.set()
    await settle(100)
    events = await collect(stt)
    assert [e.kind for e in events] == [TranscriptKind.PARTIAL, TranscriptKind.FINAL]


@pytest.mark.asyncio
async def test_a_partial_finishing_after_its_final_is_dropped() -> None:
    stt, _ = make(FakeTranscriber(), partial_interval_s=99)
    await feed(stt, speech=10)
    await stt.end_utterance()
    await settle(100)  # final emitted; utterance 0 is finalised
    await stt._partial(0, np.zeros(RATE, np.float32))  # a straggler for utterance 0
    events = await collect(stt)
    assert [e.kind for e in events] == [TranscriptKind.FINAL]


@pytest.mark.asyncio
async def test_long_utterances_are_finalised_early_and_bounded() -> None:
    tr = FakeTranscriber()
    stt, _ = make(tr, partial_interval_s=99, max_utterance_s=1.0)
    seq = await feed(stt, speech=50)  # exactly 1.0 s: forced final
    await settle()
    await feed(stt, speech=10, start=seq)  # continues as a new utterance
    await stt.end_utterance()
    events = await collect(stt)
    assert [e.utterance for e in events] == [0, 1] and stt.stats.forced_finals == 1
    assert max(tr.calls) <= 1.0 + 1e-9


@pytest.mark.asyncio
async def test_close_without_drain_aborts_pending_finals_and_is_idempotent() -> None:
    gate = threading.Event()
    stt, _ = make(FakeTranscriber(gate=gate), partial_interval_s=9)
    await feed(stt, speech=10)
    await stt.end_utterance()
    await settle()
    await stt.close(drain=False)
    gate.set()
    await stt.close()
    assert [e async for e in stt.events()] == []


@pytest.mark.asyncio
async def test_event_queue_is_bounded_and_finals_survive() -> None:
    stt, _ = make(FakeTranscriber(), max_events=3)
    for k in range(5):
        stt._put(TranscriptEvent(TranscriptKind.PARTIAL, f"p{k}", 0, k))
    stt._put(TranscriptEvent(TranscriptKind.FINAL, "final", 0, 9))
    events = await collect(stt)
    assert len(events) <= 4 and events[-1].text == "final"
    assert stt.stats.dropped_events >= 2
