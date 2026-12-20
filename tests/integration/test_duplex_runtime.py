"""Full-duplex voice with speakers (D-035): the microphone hears the agent's prompt.

The worst case: the echo is loud enough for the VAD, and the STT engine transcribes it
perfectly. The approval prompt says "Approval needed: click 'Delete all files' ...",
which is exactly the text that must never become a user instruction.

Fakes: the audio device and the STT engine. The runtime, listen loop, VAD, WhisperSTT
streaming logic, echo guard, announce loop, intent manager and approvals are real.
"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

from livedesk.adapters.audio.devices import AudioCaptureConfig, AudioDeviceManager
from livedesk.adapters.stt.whisper import TranscriptResult, WhisperSTT
from livedesk.core.clock import FakeClock
from livedesk.core.events import EventKind
from livedesk.inference.mock import LatencyProfile
from livedesk.runtime import Runtime, RuntimeConfig
from tests.unit.test_microphone import MIC, FakeBackend
from tests.unit.test_whisper_stt import FakeTranscriber

RATE = 16_000
BLOCK = 320


class PlaybackTTS:
    """Speaks by 'playing' for 0.35 s per word on the session clock."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.started: list[str] = []
        self.cancelled = 0

    async def speak(self, text: str) -> None:
        self.started.append(text)
        await self.clock.sleep(0.35 * len(text.split()))

    async def cancel(self) -> None:
        self.cancelled += 1


def tone(n: int, offset: int) -> np.ndarray:
    t = (np.arange(n) + offset) / RATE
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


async def scenario(duplex: str) -> tuple[Runtime, FakeTranscriber, PlaybackTTS]:
    clock = FakeClock()
    backend = FakeBackend([MIC])
    tts = PlaybackTTS(clock)
    heard = {"text": ""}
    transcriber = FakeTranscriber(reply=lambda s: TranscriptResult(heard["text"]))
    rt = Runtime(
        RuntimeConfig(
            mic=True, vad="energy", stt_engine=WhisperSTT(clock, transcriber), offload=False,
            tts=tts, duplex=duplex,  # type: ignore[arg-type]
            instruction="delete all files", approval_timeout_s=30,
            audio_capture=AudioCaptureConfig(stall_timeout_s=60),
            mock_profile=LatencyProfile(ttft_s=0.3, per_action_s=0.1),
        ),
        clock=clock, audio_manager=AudioDeviceManager([backend]),
    )  # fmt: skip
    await rt.build()
    task = asyncio.create_task(rt.run(max_duration_s=20))
    for _ in range(200):
        if backend.streams:
            break
        await asyncio.sleep(0.01)
    stream = backend.streams[0]
    user_at: float | None = None
    n = 0
    while not task.done():
        assert rt.echo is not None
        t = clock.now_ns() / 1e9
        if rt.echo.playing() and tts.started:
            heard["text"] = tts.started[-1]  # the microphone hears the prompt
            block = tone(BLOCK, n)
        elif tts.started and user_at is None and not rt.echo.playing():
            user_at = t + 1.0  # the user answers a second after the prompt ends
            block = np.zeros(BLOCK, np.float32)
        elif user_at is not None and user_at <= t < user_at + 0.6:
            heard["text"] = "Stop."
            block = tone(BLOCK, n)
        else:
            block = np.zeros(BLOCK, np.float32)
        stream.on_block(block)
        n += BLOCK
        await clock.advance(0.02)
        await asyncio.sleep(0)
        if user_at is not None and t > user_at + 3:
            rt.stop("scenario over")
    assert task.result().ok
    return rt, transcriber, tts


def committed(rt: Runtime) -> list[str]:
    return [str(e.data["text"]) for e in rt.bus.events(EventKind.INTENT_COMMITTED)]


@pytest.mark.asyncio
async def test_half_duplex_ignores_its_own_prompt_and_still_hears_the_user() -> None:
    rt, transcriber, tts = await scenario("half")
    assert tts.started and tts.started[0].startswith("Approval needed:")
    # The engine only ever got the user's answer: 0.6 s + 0.3 s pre-roll + VAD hangover
    # ≈ 1.25 s. Echo audio buffered into it would add the ~2.8 s prompt (≈ 4 s).
    assert transcriber.calls and max(transcriber.calls) < 2.0, transcriber.calls
    assert rt.echo is not None and rt.echo.suppressed_starts >= 1
    # the echo never reached the intent manager: one speech start, the user's
    assert len(list(rt.bus.events(EventKind.SPEECH_STARTED))) == 1
    assert committed(rt) == ["delete all files", "Stop."]
    assert rt.surface.vars.get("clicked:delete") != "1"  # never approved, never clicked


@pytest.mark.asyncio
async def test_full_duplex_discards_echo_transcripts_and_still_hears_the_user() -> None:
    rt, transcriber, tts = await scenario("full")
    assert transcriber.calls  # the echo was heard and transcribed ...
    discarded = list(rt.bus.events(EventKind.TRANSCRIPT_DISCARDED))
    assert discarded and discarded[0].data["reason"] == "echo"
    assert str(discarded[0].data["text"]).startswith("Approval needed:")
    assert committed(rt) == ["delete all files", "Stop."]  # ... but never committed
    assert tts.cancelled >= 1  # full duplex: the echo barged in on the prompt itself
    assert rt.surface.vars.get("clicked:delete") != "1"
