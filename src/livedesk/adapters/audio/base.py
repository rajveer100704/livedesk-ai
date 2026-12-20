"""Audio contracts, bounded chunk buffering and a deterministic synthetic source.

Audio is **not** dropped casually (spec section 3B). Device callbacks run on a PortAudio
thread and cannot block, so they hand chunks to :class:`AudioChunkBuffer` with
``push_threadsafe``. If the consumer falls behind and the buffer is full, the oldest
chunk is dropped **and counted as an overflow**. The ``on_overflow`` callback lets the
listen loop publish ``audio.overflow``. Overflow is a fault, never silent.
"""

from __future__ import annotations

import asyncio
import math
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

import numpy as np
from numpy.typing import NDArray

from livedesk.core.clock import Clock, seconds_to_ns


@dataclass(frozen=True, slots=True)
class AudioChunk:
    seq: int
    t_start_ns: int  # monotonic time of the first sample
    sample_rate: int
    samples: NDArray[np.float32] = field(repr=False, compare=False)  # mono, -1..1

    @property
    def duration_ns(self) -> int:
        return round(len(self.samples) * 1e9 / self.sample_rate)

    @property
    def t_end_ns(self) -> int:
        return self.t_start_ns + self.duration_ns

    def rms(self) -> float:
        if len(self.samples) == 0:
            return 0.0
        return float(np.sqrt(np.mean(np.square(self.samples, dtype=np.float64))))


class AudioDeviceUnavailableError(RuntimeError):
    pass


class AudioCaptureAdapter(Protocol):
    source_name: str

    async def start(self) -> None: ...

    async def read(self) -> AudioChunk | None:
        """Next chunk, or ``None`` at end of stream."""
        ...

    async def close(self) -> None: ...


class AudioChunkBuffer:
    """Bounded FIFO between a device thread and the event loop. Never blocks the producer."""

    def __init__(
        self, max_chunks: int, *, on_overflow: Callable[[AudioChunk], None] | None = None
    ) -> None:
        if max_chunks < 1:
            raise ValueError("max_chunks must be >= 1")
        self._q: deque[AudioChunk] = deque()
        self._max = max_chunks
        self._available = asyncio.Event()
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self.overflows = 0
        self.pushed = 0
        self._on_overflow = on_overflow

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def push(self, chunk: AudioChunk) -> None:
        """Event-loop thread only."""
        if self._closed:
            return
        self.pushed += 1
        if len(self._q) >= self._max:
            dropped = self._q.popleft()
            self.overflows += 1
            if self._on_overflow is not None:
                self._on_overflow(dropped)
        self._q.append(chunk)
        self._available.set()

    def push_threadsafe(self, chunk: AudioChunk) -> None:
        """Callable from a device thread."""
        if self._loop is None:
            raise RuntimeError("AudioChunkBuffer.bind(loop) was not called")
        self._loop.call_soon_threadsafe(self.push, chunk)

    async def get(self) -> AudioChunk | None:
        while not self._q:
            if self._closed:
                return None
            self._available.clear()
            await self._available.wait()
        return self._q.popleft()

    def close(self) -> None:
        self._closed = True
        self._available.set()

    def __len__(self) -> int:
        return len(self._q)


@dataclass(frozen=True, slots=True)
class Segment:
    kind: Literal["silence", "speech", "noise"]
    duration_s: float
    amplitude: float = 0.3


class SyntheticAudioSource:
    """Deterministic audio paced by the injected clock (real time or fake time).

    ``speech`` is an amplitude-modulated mix of voice-band tones, ``noise`` a short
    broadband burst (a cough or a door), and ``silence`` low-level noise. A seeded RNG
    makes the output identical every run.
    """

    source_name = "synthetic"

    def __init__(
        self,
        clock: Clock,
        script: Sequence[Segment],
        *,
        sample_rate: int = 16_000,
        chunk_ms: int = 20,
        seed: int = 7,
    ) -> None:
        self._clock = clock
        self._script = list(script)
        self.sample_rate = sample_rate
        self._chunk = sample_rate * chunk_ms // 1000
        self._chunk_s = chunk_ms / 1000
        self._rng = np.random.default_rng(seed)
        self._seg = 0
        self._pos = 0  # samples emitted in current segment
        self._seq = 0
        self._t0: int | None = None
        self._samples_total = 0

    async def start(self) -> None:
        self._t0 = self._clock.now_ns()

    def _render(self, seg: Segment, n: int, offset: int) -> NDArray[np.float32]:
        t = (np.arange(n) + offset) / self.sample_rate
        if seg.kind == "speech":
            env = 0.6 + 0.4 * np.sin(2 * math.pi * 4 * t)  # syllable-rate modulation
            sig = np.sin(2 * math.pi * 180 * t) + 0.5 * np.sin(2 * math.pi * 720 * t)
            out = seg.amplitude * env * sig / 1.5
        elif seg.kind == "noise":
            out = seg.amplitude * self._rng.uniform(-1, 1, n)
        else:
            out = 0.002 * self._rng.uniform(-1, 1, n)
        return out.astype(np.float32)

    async def read(self) -> AudioChunk | None:
        if self._t0 is None:
            await self.start()
        assert self._t0 is not None
        if self._seg >= len(self._script):
            return None
        seg = self._script[self._seg]
        seg_len = round(seg.duration_s * self.sample_rate)
        n = min(self._chunk, seg_len - self._pos)
        samples = self._render(seg, n, self._pos)
        t_start = self._t0 + seconds_to_ns(self._samples_total / self.sample_rate)
        self._pos += n
        self._samples_total += n
        if self._pos >= seg_len:
            self._seg += 1
            self._pos = 0
        # Pace like a device: the chunk is available once it has been "recorded". Sleep to
        # an absolute deadline, not for a relative 20 ms: relative sleeps overshoot by about
        # 1-2 ms each, and over a few seconds that drift made audio arrive later than its
        # timestamps (defect C14).
        ready_ns = self._t0 + seconds_to_ns(self._samples_total / self.sample_rate)
        await self._clock.sleep(max(0.0, (ready_ns - self._clock.now_ns()) / 1e9))
        self._seq += 1
        return AudioChunk(self._seq, t_start, self.sample_rate, samples)

    async def close(self) -> None:
        self._seg = len(self._script)


StreamFactory = Callable[[int, int, Callable[[NDArray[np.float32]], None]], object]


class SoundDeviceCapture:
    """Microphone capture through ``sounddevice`` (PortAudio). Not a project dependency.

    The PortAudio callback runs on a device thread. It timestamps the chunk with the
    injected clock and hands it to the bounded buffer via ``push_threadsafe``.
    ``stream_factory(sample_rate, blocksize, on_block)`` is injectable so the thread
    hand-off is testable without hardware. The default factory imports
    ``sounddevice`` lazily and raises :class:`AudioDeviceUnavailableError` with a clear
    message if PortAudio or a device is missing.
    """

    source_name = "microphone"

    def __init__(
        self,
        clock: Clock,
        *,
        sample_rate: int = 16_000,
        chunk_ms: int = 20,
        buffer_s: float = 10.0,
        stream_factory: StreamFactory | None = None,
        on_overflow: Callable[[AudioChunk], None] | None = None,
    ) -> None:
        self._clock = clock
        self.sample_rate = sample_rate
        self._block = sample_rate * chunk_ms // 1000
        max_chunks = max(1, round(buffer_s * 1000 / chunk_ms))
        self.buffer = AudioChunkBuffer(max_chunks, on_overflow=on_overflow)
        self._factory = stream_factory or _sounddevice_stream
        self._stream: object | None = None
        self._seq = 0

    def _on_block(self, block: NDArray[np.float32]) -> None:  # device thread
        self._seq += 1
        n = len(block)
        t_start = self._clock.now_ns() - round(n * 1e9 / self.sample_rate)
        self.buffer.push_threadsafe(
            AudioChunk(self._seq, t_start, self.sample_rate, np.asarray(block, np.float32).copy())
        )

    async def start(self) -> None:
        self.buffer.bind(asyncio.get_running_loop())
        self._stream = self._factory(self.sample_rate, self._block, self._on_block)
        start = getattr(self._stream, "start", None)
        if callable(start):
            start()

    async def read(self) -> AudioChunk | None:
        return await self.buffer.get()

    async def close(self) -> None:
        for method in ("stop", "close"):
            fn = getattr(self._stream, method, None)
            if callable(fn):
                fn()
        self.buffer.close()


def _sounddevice_stream(
    sample_rate: int, blocksize: int, on_block: Callable[[NDArray[np.float32]], None]
) -> object:
    try:
        import sounddevice as sd  # type: ignore[import-untyped,import-not-found,unused-ignore]
    except (ImportError, OSError) as exc:
        raise AudioDeviceUnavailableError(
            "microphone capture needs the sounddevice package (not a project dependency: "
            "`uv pip install sounddevice`) and the PortAudio system library: "
            f"{exc}"
        ) from exc

    def callback(indata: NDArray[np.float32], frames: int, time: object, status: object) -> None:
        on_block(indata[:, 0])

    try:
        return sd.InputStream(
            samplerate=sample_rate, blocksize=blocksize, channels=1, dtype="float32",
            callback=callback,
        )  # fmt: skip
    except Exception as exc:  # PortAudioError: no device
        raise AudioDeviceUnavailableError(f"no usable input device: {exc}") from exc
