from __future__ import annotations

import asyncio
import builtins
import threading
from collections.abc import Callable
from typing import Any

import numpy as np
import pytest
from numpy.typing import NDArray

from livedesk.adapters.audio.base import (
    AudioChunk,
    AudioChunkBuffer,
    AudioDeviceUnavailableError,
    Segment,
    SoundDeviceCapture,
    SyntheticAudioSource,
)
from livedesk.adapters.audio.vad import EnergyVAD, VadEvent, VadEventKind
from livedesk.adapters.stt.base import ScriptedSTT, TranscriptKind
from livedesk.core.clock import FakeClock, MonotonicClock, seconds_to_ns


async def drain(clock: FakeClock, src: SyntheticAudioSource) -> list[AudioChunk]:
    out: list[AudioChunk] = []

    async def reader() -> None:
        while (c := await src.read()) is not None:
            out.append(c)

    task = asyncio.create_task(reader())
    while not task.done():
        await clock.advance(0.02)
    return out


@pytest.mark.asyncio
async def test_synthetic_source_is_paced_timestamped_and_deterministic() -> None:
    clock = FakeClock()
    script = [Segment("silence", 0.1), Segment("speech", 0.2)]
    a = await drain(clock, SyntheticAudioSource(clock, script))
    assert len(a) == 15 and all(len(c.samples) == 320 for c in a)
    assert [c.t_start_ns for c in a] == [seconds_to_ns(0.02) * i for i in range(15)]
    assert clock.now_ns() >= seconds_to_ns(0.3)  # paced like a device
    clock2 = FakeClock()
    b = await drain(clock2, SyntheticAudioSource(clock2, script))
    assert all(np.array_equal(x.samples, y.samples) for x, y in zip(a, b, strict=True))
    assert a[-1].rms() > 10 * a[0].rms()


def run_vad(chunks: list[AudioChunk], **kw: Any) -> list[VadEvent]:
    vad = EnergyVAD(**kw)
    return [e for c in chunks for e in vad.process(c)]


@pytest.mark.asyncio
async def test_vad_detects_speech_with_accurate_boundaries() -> None:
    clock = FakeClock()
    chunks = await drain(
        clock,
        SyntheticAudioSource(
            clock, [Segment("silence", 0.5), Segment("speech", 1.0), Segment("silence", 0.6)]
        ),
    )
    events = run_vad(chunks)
    assert [e.kind for e in events] == [VadEventKind.START, VadEventKind.END]
    assert events[0].t_ns == seconds_to_ns(0.5)  # first voiced sample
    assert events[1].t_ns == seconds_to_ns(1.5)  # end of last voiced chunk, not detection


@pytest.mark.asyncio
async def test_vad_ignores_clicks_but_reports_cough_false_positive() -> None:
    clock = FakeClock()
    click = await drain(
        clock,
        SyntheticAudioSource(
            clock, [Segment("silence", 0.3), Segment("noise", 0.02, 0.5), Segment("silence", 0.6)]
        ),
    )
    assert run_vad(click) == []
    clock2 = FakeClock()
    cough = await drain(
        clock2,
        SyntheticAudioSource(
            clock2, [Segment("silence", 0.3), Segment("noise", 0.1, 0.5), Segment("silence", 0.6)]
        ),
    )
    assert [e.kind for e in run_vad(cough)] == [VadEventKind.START, VadEventKind.END]


def chunk(seq: int) -> AudioChunk:
    return AudioChunk(seq, seq * 20_000_000, 16_000, np.zeros(320, np.float32))


@pytest.mark.asyncio
async def test_chunk_buffer_overflow_is_counted_and_reported() -> None:
    dropped: list[int] = []
    buf = AudioChunkBuffer(3, on_overflow=lambda c: dropped.append(c.seq))
    for i in range(1, 6):
        buf.push(chunk(i))
    assert (buf.overflows, dropped, len(buf)) == (2, [1, 2], 3)
    got = [await buf.get() for _ in range(3)]
    assert [c.seq for c in got if c] == [3, 4, 5]
    buf.close()
    assert await buf.get() is None


@pytest.mark.asyncio
async def test_threadsafe_push_from_device_thread() -> None:
    buf = AudioChunkBuffer(100)
    buf.bind(asyncio.get_running_loop())

    def produce() -> None:
        for i in range(1, 51):
            buf.push_threadsafe(chunk(i))

    t = threading.Thread(target=produce)
    t.start()
    t.join()
    got = [await asyncio.wait_for(buf.get(), 1) for _ in range(50)]
    assert [c.seq for c in got if c] == list(range(1, 51))


class FakeStream:
    def __init__(self, on_block: Callable[[NDArray[np.float32]], None], n: int) -> None:
        self.on_block, self.n = on_block, n
        self.started = self.stopped = self.closed = False
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.started = True

        def produce() -> None:
            for _ in range(self.n):
                self.on_block(np.full((320,), 0.1, np.float32))

        self.thread = threading.Thread(target=produce)
        self.thread.start()

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_sounddevice_capture_thread_handoff_with_fake_stream() -> None:
    streams: list[FakeStream] = []

    def factory(sr: int, block: int, on_block: Callable[[NDArray[np.float32]], None]) -> object:
        assert (sr, block) == (16_000, 320)
        streams.append(FakeStream(on_block, 10))
        return streams[-1]

    cap = SoundDeviceCapture(MonotonicClock(), stream_factory=factory)
    await cap.start()
    got = [await asyncio.wait_for(cap.read(), 1) for _ in range(10)]
    assert [c.seq for c in got if c] == list(range(1, 11))
    assert all(c is not None and c.rms() == pytest.approx(0.1) for c in got)
    await cap.close()
    assert streams[0].started and streams[0].stopped and streams[0].closed
    assert await cap.read() is None
    assert streams[0].thread is not None
    streams[0].thread.join()


@pytest.mark.asyncio
async def test_missing_sounddevice_gives_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kw: Any) -> Any:
        if name == "sounddevice":
            raise OSError("PortAudio library not found")
        return real_import(name, *args, **kw)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    cap = SoundDeviceCapture(MonotonicClock())
    with pytest.raises(AudioDeviceUnavailableError, match="PortAudio"):
        await cap.start()


@pytest.mark.asyncio
async def test_scripted_stt_partials_then_final_and_silent_utterances() -> None:
    clock = FakeClock()
    stt = ScriptedSTT(clock, ["open my calendar", None], words_per_second=4, final_latency_s=0.2)
    events: list[tuple[str, str]] = []

    async def consume() -> None:
        async for ev in stt.events():
            events.append((ev.kind.value, ev.text))

    consumer = asyncio.create_task(consume())
    speech = AudioChunk(1, 0, 16_000, np.zeros(16_000 // 4, np.float32))  # 0.25 s
    for _ in range(3):
        await stt.send(speech, speech=True)
    await stt.end_utterance()
    await clock.advance(0.2)
    await stt.send(speech, speech=True)  # second utterance: a cough (None)
    await stt.end_utterance()
    await clock.advance(0.5)
    await stt.close()
    await consumer
    assert events == [
        ("partial", "open"),
        ("partial", "open my"),
        ("partial", "open my calendar"),
        ("final", "open my calendar"),
    ]
    assert TranscriptKind.FINAL.value == "final"


@pytest.mark.asyncio
async def test_synthetic_source_does_not_drift_in_real_time() -> None:
    """Regression (C14): per-chunk relative sleeps accumulated ~1-2 ms each, so after 2 s
    chunks arrived ~200 ms later than their timestamps said. Delivery must track the
    timestamps."""
    clock = MonotonicClock()
    src = SyntheticAudioSource(clock, [Segment("speech", 1.5, 0.3)])
    lags_ms = []
    while (chunk := await src.read()) is not None:
        lags_ms.append((clock.now_ns() - chunk.t_end_ns) / 1e6)
    assert len(lags_ms) == 75
    assert lags_ms[-1] < 25, lags_ms[-5:]  # one chunk of slack, not an accumulated drift
