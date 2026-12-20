"""MicrophoneSource, AudioDeviceManager and helpers, against a fake backend (no hardware)."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field

import numpy as np
import pytest
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioChunk, AudioDeviceUnavailableError
from livedesk.adapters.audio.devices import (
    AudioCaptureConfig,
    AudioDeviceInfo,
    AudioDeviceManager,
    BlockCallback,
    ErrorCallback,
    OutputStream,
    resample_linear,
)
from livedesk.adapters.audio.microphone import MicrophoneSource
from livedesk.core.clock import FakeClock

MIC = AudioDeviceInfo("fake", "mic-1", "Built-in Microphone", 1, 0, 48_000, is_default_input=True)
USB = AudioDeviceInfo("fake", "mic-2", "USB Headset Microphone", 1, 0, 48_000)
MONITOR = AudioDeviceInfo("fake", "spk.monitor", "Monitor of Speakers", 2, 0, 48_000)
SPK = AudioDeviceInfo("fake", "spk", "Speakers", 0, 2, 48_000, is_default_output=True)


@dataclass
class FakeStream:
    device: AudioDeviceInfo
    on_block: BlockCallback
    on_error: ErrorCallback
    started: bool = False
    stopped: bool = False
    closed: bool = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True

    def emit(self, block: NDArray[np.float32]) -> None:
        """Deliver a block from a separate thread, as a real device does."""
        t = threading.Thread(target=self.on_block, args=(block,))
        t.start()
        t.join()


@dataclass
class FakeBackend:
    devices: list[AudioDeviceInfo]
    name: str = "fake"
    usable: bool = True
    fail_opens: int = 0
    streams: list[FakeStream] = field(default_factory=list)

    def available(self) -> tuple[bool, str]:
        return (True, "ok") if self.usable else (False, "library missing")

    def list_devices(self) -> list[AudioDeviceInfo]:
        return list(self.devices)

    def open_input(
        self,
        device: AudioDeviceInfo,
        sample_rate: int,
        block_samples: int,
        on_block: BlockCallback,
        on_error: ErrorCallback,
    ) -> FakeStream:
        if self.fail_opens:
            self.fail_opens -= 1
            raise AudioDeviceUnavailableError("device busy")
        s = FakeStream(device, on_block, on_error)
        self.streams.append(s)
        return s

    def open_output(self, device: AudioDeviceInfo, sample_rate: int) -> OutputStream:
        raise NotImplementedError


def block(level: float = 0.1, n: int = 320) -> NDArray[np.float32]:
    return np.full(n, level, dtype=np.float32)


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


# -- configuration and device selection ----------------------------------------------
def test_config_validates_and_derives_frame_size() -> None:
    assert AudioCaptureConfig(sample_rate=16_000, frame_ms=20).frame_samples == 320
    for bad in ({"channels": 2}, {"sample_rate": 4_000}, {"frame_ms": 1}, {"buffer_s": 0}):
        with pytest.raises(ValueError):  # noqa: PT011
            AudioCaptureConfig(**bad)  # type: ignore[arg-type]


def test_default_input_is_chosen_and_monitors_are_never_picked_implicitly() -> None:
    mgr = AudioDeviceManager([FakeBackend([MONITOR, USB, MIC, SPK])])
    assert mgr.resolve(None, kind="input")[1] is MIC
    assert mgr.resolve(None, kind="output")[1] is SPK
    # no default flagged: the first *real* microphone, not the monitor
    plain = [MONITOR, AudioDeviceInfo("fake", "m", "Mic", 1, 0, 16_000)]
    assert AudioDeviceManager([FakeBackend(plain)]).resolve(None, kind="input")[1].device_id == "m"
    with pytest.raises(AudioDeviceUnavailableError, match="no audio input"):
        AudioDeviceManager([FakeBackend([MONITOR, SPK])]).resolve(None, kind="input")


def test_explicit_selection_by_id_or_unique_name_substring() -> None:
    mgr = AudioDeviceManager([FakeBackend([MIC, USB, MONITOR])])
    assert mgr.resolve("mic-2", kind="input")[1] is USB
    assert mgr.resolve("usb", kind="input")[1] is USB
    assert mgr.resolve("spk.monitor", kind="input")[1] is MONITOR  # explicit: allowed
    with pytest.raises(AudioDeviceUnavailableError, match="ambiguous"):
        mgr.resolve("microphone", kind="input")
    with pytest.raises(AudioDeviceUnavailableError, match="no input device matches"):
        mgr.resolve("webcam", kind="input")


def test_unusable_backends_report_their_reasons() -> None:
    mgr = AudioDeviceManager([FakeBackend([MIC], usable=False)])
    with pytest.raises(AudioDeviceUnavailableError, match="library missing"):
        mgr.backend()
    with pytest.raises(AudioDeviceUnavailableError, match="not configured"):
        mgr.backend("pulse")


def test_resample_preserves_duration_and_tone() -> None:
    rate_in, rate_out = 48_000, 16_000
    t = np.arange(rate_in) / rate_in
    x = np.sin(2 * np.pi * 440 * t).astype(np.float32)
    y = resample_linear(x, rate_in, rate_out)
    assert y.dtype == np.float32 and len(y) == rate_out
    spectrum = np.abs(np.fft.rfft(y))
    assert abs(int(np.argmax(spectrum)) - 440) <= 1  # 1 Hz bins over 1 s
    assert resample_linear(x, rate_in, rate_in) is not None


# -- capture -------------------------------------------------------------------------
async def started_source(
    backend: FakeBackend, clock: FakeClock, **cfg: object
) -> tuple[MicrophoneSource, FakeStream]:
    src = MicrophoneSource(
        clock, AudioCaptureConfig(**cfg),  # type: ignore[arg-type]
        manager=AudioDeviceManager([backend]),
    )  # fmt: skip
    await src.start()
    return src, backend.streams[-1]


@pytest.mark.asyncio
async def test_blocks_from_the_device_thread_become_gap_free_timestamped_chunks() -> None:
    clock = FakeClock()
    src, stream = await started_source(FakeBackend([MIC]), clock)
    assert stream.started and src.device is MIC
    for level in (0.1, 0.5, 1.0):
        stream.emit(block(level))
        await clock.advance(0.02)
    await settle()
    chunks = [await src.read() for _ in range(3)]
    assert [c.seq for c in chunks if c] == [1, 2, 3]
    starts = [c.t_start_ns for c in chunks if c]
    ends = [c.t_end_ns for c in chunks if c]
    assert all(e == s2 for e, s2 in zip(ends, starts[1:], strict=False))  # gap-free
    m = src.metrics
    assert m.blocks == 3 and m.samples == 960 and m.peak == pytest.approx(1.0)
    assert m.clipped_samples == 320 and m.backend == "fake" and m.device == MIC.name
    await src.close()


@pytest.mark.asyncio
async def test_buffer_is_bounded_and_overflow_is_counted() -> None:
    clock = FakeClock()
    dropped: list[AudioChunk] = []
    src = MicrophoneSource(
        clock, AudioCaptureConfig(buffer_s=0.06, frame_ms=20),
        manager=AudioDeviceManager([FakeBackend([MIC])]), on_overflow=dropped.append,
    )  # fmt: skip
    await src.start()
    stream = src._stream
    assert isinstance(stream, FakeStream)
    for _ in range(10):
        stream.emit(block())
    await settle()
    assert len(src.buffer) == 3 and src.metrics.overflows == 7 and len(dropped) == 7
    await src.close()


@pytest.mark.asyncio
async def test_device_error_restarts_capture_and_ignores_the_dead_stream() -> None:
    clock = FakeClock()
    backend = FakeBackend([MIC])
    src, first = await started_source(backend, clock, restart_backoff_s=0.1)
    first.on_error(AudioDeviceUnavailableError("device unplugged"))
    for _ in range(10):
        await clock.advance(0.1)
        await settle()
        await asyncio.sleep(0.01)  # let to_thread open the new stream
    assert len(backend.streams) == 2 and first.closed
    assert src.metrics.restarts == 1 and src.metrics.errors == 1
    assert "unplugged" in (src.metrics.last_error or "")
    first.emit(block(0.9))  # a late block from the dead stream is ignored
    backend.streams[1].emit(block(0.2))
    await settle()
    chunk = await src.read()
    assert chunk is not None and float(chunk.samples[0]) == pytest.approx(0.2)
    await src.close()


@pytest.mark.asyncio
async def test_a_stall_is_treated_as_a_device_error() -> None:
    clock = FakeClock()
    backend = FakeBackend([MIC])
    src, _ = await started_source(backend, clock, stall_timeout_s=0.5, restart_backoff_s=0.1)
    for _ in range(12):
        await clock.advance(0.1)
        await settle()
        await asyncio.sleep(0.01)
    assert src.metrics.stalls >= 1 and src.metrics.restarts >= 1
    await src.close()


@pytest.mark.asyncio
async def test_exhausted_restarts_fail_loudly_after_buffered_audio() -> None:
    clock = FakeClock()
    backend = FakeBackend([MIC])
    src, stream = await started_source(backend, clock, max_restarts=2, restart_backoff_s=0.1)
    stream.emit(block(0.3))
    await settle()
    backend.fail_opens = 10
    stream.on_error(AudioDeviceUnavailableError("permission revoked"))
    for _ in range(10):
        await clock.advance(0.1)
        await settle()
        await asyncio.sleep(0.01)
    assert (await src.read()) is not None  # buffered audio is still delivered
    with pytest.raises(AudioDeviceUnavailableError, match="after 2 restarts"):
        await src.read()
    await src.close()


@pytest.mark.asyncio
async def test_an_explicit_device_that_disappears_is_not_replaced() -> None:
    clock = FakeClock()
    backend = FakeBackend([MIC, USB])
    src, stream = await started_source(
        backend, clock, device="usb", max_restarts=1, restart_backoff_s=0.1
    )
    backend.devices.remove(USB)  # unplugged
    stream.on_error(AudioDeviceUnavailableError("gone"))
    for _ in range(6):
        await clock.advance(0.1)
        await settle()
        await asyncio.sleep(0.01)
    assert all(s.device is USB for s in backend.streams)  # never opened MIC instead
    with pytest.raises(AudioDeviceUnavailableError):
        await src.read()
    await src.close()


@pytest.mark.asyncio
async def test_close_stops_the_stream_and_ends_reads() -> None:
    clock = FakeClock()
    src, stream = await started_source(FakeBackend([MIC]), clock)
    await src.close()
    assert stream.stopped and stream.closed
    stream.emit(block())  # after close: ignored
    await settle()
    assert await src.read() is None
    await src.close()  # idempotent
