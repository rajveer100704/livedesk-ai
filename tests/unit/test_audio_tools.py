"""mic-test analysis, device listing, consent gate and AudioOutput (fake backends only)."""

from __future__ import annotations

import asyncio
import io
import threading
from dataclasses import dataclass, field

import numpy as np
import pytest
from numpy.typing import NDArray

from livedesk import audio_tools
from livedesk.adapters.audio.base import AudioChunk, AudioDeviceUnavailableError
from livedesk.adapters.audio.devices import AudioDeviceInfo, AudioDeviceManager
from livedesk.adapters.audio.output import AudioOutput, AudioOutputConfig
from tests.unit.test_microphone import MIC, MONITOR, SPK, FakeBackend

RATE = 16_000


def chunks_of(signal: NDArray[np.float32], n: int = 320) -> list[AudioChunk]:
    return [
        AudioChunk(i + 1, round(i * n * 1e9 / RATE), RATE, signal[i * n : (i + 1) * n])
        for i in range(len(signal) // n)
    ]


def tone(seconds: float, amp: float) -> NDArray[np.float32]:
    t = np.arange(round(seconds * RATE)) / RATE
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def test_analysis_detects_silence_clipping_and_speech_segments() -> None:
    silent = audio_tools.analyze(chunks_of(np.zeros(RATE, np.float32)), RATE)
    assert silent.silent and not silent.speech_segments and silent.verdict().startswith("SILENT")

    quiet, loud = np.full(round(0.5 * RATE), 1e-4, np.float32), tone(1.0, 0.3)
    rep = audio_tools.analyze(chunks_of(np.concatenate([quiet, loud, quiet])), RATE)
    assert not rep.silent and not rep.clipping and rep.verdict().startswith("OK")
    (start, end), *_ = rep.speech_segments
    assert start == pytest.approx(0.5, abs=0.03) and end == pytest.approx(1.5, abs=0.03)
    assert rep.seconds == pytest.approx(2.0, abs=0.02) and rep.channels == 1

    clipped = audio_tools.analyze(chunks_of(np.clip(tone(1.0, 3.0), -1, 1)), RATE)
    assert clipped.clipping and clipped.verdict().startswith("CLIPPING")


def test_devices_listing_marks_defaults_and_monitors() -> None:
    out = io.StringIO()
    assert (
        audio_tools.list_devices(AudioDeviceManager([FakeBackend([MIC, MONITOR, SPK])]), out) == 0
    )
    text = out.getvalue()
    assert "* input" in text and "* output" in text and "monitor" in text
    assert "Built-in Microphone" in text


def test_devices_listing_reports_an_unusable_backend() -> None:
    out = io.StringIO()
    rc = audio_tools.list_devices(AudioDeviceManager([FakeBackend([MIC], usable=False)]), out)
    assert rc == 2 and "unavailable" in out.getvalue() and "library missing" in out.getvalue()


@pytest.mark.asyncio
async def test_mic_test_never_opens_the_microphone_without_consent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = FakeBackend([MIC])
    monkeypatch.setattr(audio_tools, "AudioDeviceManager", lambda: AudioDeviceManager([backend]))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))  # not a TTY, no --yes
    out = io.StringIO()
    rc = await audio_tools.mic_test(
        device=None, backend="auto", seconds=1, sample_rate=RATE, assume_yes=False,
        playback=False, out=out,
    )  # fmt: skip
    assert rc == 2 and "refusing" in out.getvalue()
    assert backend.streams == []  # no stream was ever opened


# -- AudioOutput -----------------------------------------------------------------------
@dataclass
class FakeOut:
    fail_writes: int = 0
    written: list[int] = field(default_factory=list)
    flushed: threading.Event = field(default_factory=threading.Event)
    closed: bool = False

    def write(self, samples: NDArray[np.float32]) -> None:
        if self.fail_writes:
            self.fail_writes -= 1
            raise AudioDeviceUnavailableError("sink vanished")
        self.flushed.clear()
        for i in range(0, len(samples), 100):  # like the 40 ms pieces of real backends
            if self.flushed.wait(0.001):
                return
            self.written.append(len(samples[i : i + 100]))

    def flush(self) -> None:
        self.flushed.set()

    def close(self) -> None:
        self.closed = True


@dataclass
class OutBackend(FakeBackend):
    outs: list[FakeOut] = field(default_factory=list)
    fail_first_write: int = 0

    def open_output(self, device: AudioDeviceInfo, sample_rate: int) -> FakeOut:
        o = FakeOut(fail_writes=self.fail_first_write)
        self.fail_first_write = 0
        self.outs.append(o)
        return o


@pytest.mark.asyncio
async def test_output_plays_resamples_and_applies_volume() -> None:
    backend = OutBackend([SPK])
    out = AudioOutput(AudioOutputConfig(sample_rate=8_000, volume=0.5),
                      manager=AudioDeviceManager([backend]))  # fmt: skip
    assert await out.play(np.ones(16_000, np.float32), 16_000) is True
    assert sum(backend.outs[0].written) == 8_000  # 1 s resampled to 8 kHz
    assert out.device is SPK and out.played == 1
    prepared = out._prepare(np.ones(10, np.float32), 8_000)
    assert float(prepared.max()) == pytest.approx(0.5)
    await out.close()
    assert backend.outs[0].closed


@pytest.mark.asyncio
async def test_cancel_stops_playback_and_reports_not_completed() -> None:
    backend = OutBackend([SPK])
    out = AudioOutput(AudioOutputConfig(sample_rate=8_000), manager=AudioDeviceManager([backend]))
    task = asyncio.create_task(out.play(np.zeros(800_000, np.float32), 8_000))
    await asyncio.sleep(0.05)
    out.cancel()
    assert await asyncio.wait_for(task, 2.0) is False
    assert out.cancelled == 1 and sum(backend.outs[0].written) < 800_000


@pytest.mark.asyncio
async def test_cancelling_the_task_flushes_the_device() -> None:
    backend = OutBackend([SPK])
    out = AudioOutput(AudioOutputConfig(sample_rate=8_000), manager=AudioDeviceManager([backend]))
    task = asyncio.create_task(out.play(np.zeros(800_000, np.float32), 8_000))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert backend.outs[0].flushed.is_set() and out.cancelled == 1


@pytest.mark.asyncio
async def test_a_playback_error_reopens_the_device_once() -> None:
    backend = OutBackend([SPK], fail_first_write=1)
    out = AudioOutput(AudioOutputConfig(sample_rate=8_000), manager=AudioDeviceManager([backend]))
    assert await out.play(np.zeros(800, np.float32), 8_000) is True
    assert len(backend.outs) == 2 and backend.outs[0].closed and out.errors == 1


def test_output_config_validates() -> None:
    with pytest.raises(ValueError, match="volume"):
        AudioOutputConfig(volume=3.0)
