"""The microphone path through the real runtime: MicrophoneSource → VAD → WhisperSTT
streaming logic → intent → mock model → admission → synthetic GUI.

Fakes: the audio *device* (a backend emitting blocks as the fake clock advances) and
the Whisper *engine* (returns a fixed transcript). Everything between them is real.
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
from livedesk.runtime import Runtime, RuntimeConfig, task_done
from livedesk.sandbox import site
from tests.unit.test_microphone import MIC, FakeBackend
from tests.unit.test_whisper_stt import FakeTranscriber

RATE = 16_000
BLOCK = 320


def tone(n: int) -> np.ndarray:
    t = np.arange(n) / RATE
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


@pytest.mark.asyncio
async def test_spoken_command_from_the_microphone_path_executes() -> None:
    clock = FakeClock()
    backend = FakeBackend([MIC])
    transcriber = FakeTranscriber(reply=lambda s: TranscriptResult("Open my calendar."))
    stt = WhisperSTT(clock, transcriber)
    rt = Runtime(
        RuntimeConfig(
            mic=True, vad="energy", stt_engine=stt, offload=False,
            audio_capture=AudioCaptureConfig(stall_timeout_s=30),
            mock_profile=LatencyProfile(ttft_s=0.3, per_action_s=0.1),
        ),
        clock=clock, audio_manager=AudioDeviceManager([backend]),
    )  # fmt: skip
    await rt.build()
    rt.stop_when(task_done(rt))
    task = asyncio.create_task(rt.run(max_duration_s=12))
    for _ in range(200):  # the microphone opens in a worker thread (real time)
        if backend.streams:
            break
        await asyncio.sleep(0.01)
    stream = backend.streams[0]
    speech = tone(round(1.2 * RATE))
    quiet = np.zeros(BLOCK, np.float32)
    i = 0
    while not task.done():
        t = clock.now_ns() / 1e9
        if 0.3 <= t < 1.5:
            block = speech[i * BLOCK : (i + 1) * BLOCK]
            i += 1
        else:
            block = quiet
        if len(block) == BLOCK:
            stream.on_block(block)
        await clock.advance(0.02)
        await asyncio.sleep(0)  # let worker-thread STT results land
    assert task.result().ok
    committed = list(rt.bus.events(EventKind.INTENT_COMMITTED))
    assert committed and committed[0].data["text"] == "Open my calendar."
    assert rt.surface.url == site.CALENDAR
    assert transcriber.calls, "the STT engine was never called"
    assert rt.microphone is not None and rt.microphone.metrics.blocks > 100
    assert rt.microphone.metrics.overflows == 0
