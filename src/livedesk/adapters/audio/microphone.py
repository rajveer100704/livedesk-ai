"""MicrophoneSource: supervised, bounded capture from a real input device.

It implements :class:`AudioCaptureAdapter`, so the listen loop is unchanged.

Threading. The backend delivers blocks on its own thread. ``_on_block`` and
``_on_error`` only enqueue onto the event loop (``call_soon_threadsafe``). All state
(buffer, metrics, timestamps) is mutated on the event-loop thread.

Failure handling:

* **device error** (unplugged, permission revoked, server gone) or a **stall** (no
  audio for ``stall_timeout_s``) closes the stream and retries with backoff;
* after ``max_restarts`` consecutive failed restarts, the source is *failed*:
  ``read()`` raises :class:`AudioDeviceUnavailableError` once the buffered audio is
  consumed, so the coordinator surfaces the fault. The stream never just ends silently;
* an explicitly selected device is never replaced by another one.

Privacy. Samples live only in the bounded in-memory buffer. Nothing is written to disk.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

import numpy as np
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioChunk, AudioChunkBuffer, AudioDeviceUnavailableError
from livedesk.adapters.audio.devices import (
    AudioBackend,
    AudioCaptureConfig,
    AudioCaptureMetrics,
    AudioDeviceInfo,
    AudioDeviceManager,
    AudioStream,
)
from livedesk.core.clock import Clock

log = logging.getLogger(__name__)

CLIP_LEVEL = 0.999


class MicrophoneSource:
    source_name = "microphone"

    def __init__(
        self,
        clock: Clock,
        config: AudioCaptureConfig | None = None,
        *,
        manager: AudioDeviceManager | None = None,
        on_overflow: Callable[[AudioChunk], None] | None = None,
    ) -> None:
        self._clock = clock
        self.config = config or AudioCaptureConfig()
        self._manager = manager
        cap = max(1, round(self.config.buffer_s * 1000 / self.config.frame_ms))
        self.buffer = AudioChunkBuffer(cap, on_overflow=self._overflowed)
        self._user_overflow = on_overflow
        self.metrics = AudioCaptureMetrics(buffer_capacity=cap)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._backend: AudioBackend | None = None
        self._device: AudioDeviceInfo | None = None
        self._stream: AudioStream | None = None
        self._generation = 0  # ignores late callbacks from a closed stream
        self._seq = 0
        self._next_t_ns = 0
        self._last_block_ns = 0
        self._error: asyncio.Event = asyncio.Event()
        self._failed: str | None = None
        self._closed = False
        self._supervisor: asyncio.Task[None] | None = None

    # -- lifecycle ---------------------------------------------------------------------
    @property
    def device(self) -> AudioDeviceInfo | None:
        return self._device

    async def start(self) -> None:
        """Resolve the device and start capturing. Raises if it cannot be opened."""
        if self._supervisor is not None:
            return
        self._loop = asyncio.get_running_loop()
        self.buffer.bind(self._loop)
        if self._manager is None:
            self._manager = AudioDeviceManager()
        await self._open()
        self._supervisor = asyncio.create_task(self._supervise(), name="microphone:supervisor")

    async def _open(self) -> None:
        assert self._manager is not None
        manager = self._manager
        cfg = self.config
        backend, device = await asyncio.to_thread(
            manager.resolve, cfg.device, kind="input", backend=cfg.backend
        )
        self._generation += 1
        gen = self._generation
        stream = await asyncio.to_thread(
            backend.open_input, device, cfg.sample_rate, cfg.frame_samples,
            lambda block: self._from_thread(self._on_block, gen, block),
            lambda exc: self._from_thread(self._on_error, gen, exc),
        )  # fmt: skip
        await asyncio.to_thread(stream.start)
        self._backend, self._device, self._stream = backend, device, stream
        self._last_block_ns = self._clock.now_ns()
        self.metrics.backend, self.metrics.device = backend.name, device.name
        self.metrics.sample_rate = cfg.sample_rate
        log.info("microphone open: %s (%s) at %d Hz", device.name, backend.name, cfg.sample_rate)

    async def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        self._generation += 1  # late callbacks from this stream are now ignored
        if stream is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(stream.stop)
            with contextlib.suppress(Exception):
                await asyncio.to_thread(stream.close)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        sup, self._supervisor = self._supervisor, None
        if sup is not None:
            sup.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sup
        await self._close_stream()
        self.buffer.close()

    # -- thread hand-off ---------------------------------------------------------------
    def _from_thread(self, fn: Callable[[int, Any], None], gen: int, arg: Any) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):  # loop closed during shutdown
            loop.call_soon_threadsafe(fn, gen, arg)

    def _on_block(self, gen: int, block: NDArray[np.float32]) -> None:
        if gen != self._generation or self._closed:
            return
        now = self._clock.now_ns()
        n = len(block)
        dur = round(n * 1e9 / self.config.sample_rate)
        # Monotonic, gap-free timestamps; re-anchored to the clock if we drift behind.
        t_start = max(self._next_t_ns, now - dur)
        self._next_t_ns = t_start + dur
        self._last_block_ns = now
        self._seq += 1
        m = self.metrics
        m.blocks += 1
        m.samples += n
        if n:
            absb = np.abs(block)
            m.last_rms = float(np.sqrt(np.mean(np.square(block, dtype=np.float64))))
            m.peak = float(absb.max())
            m.clipped_samples += int(np.count_nonzero(absb >= CLIP_LEVEL))
        self.buffer.push(AudioChunk(self._seq, t_start, self.config.sample_rate, block))
        m.buffer_depth = len(self.buffer)

    def _on_error(self, gen: int, exc: BaseException) -> None:
        if gen != self._generation or self._closed:
            return
        self.metrics.record_error(str(exc))
        self._error.set()

    def _overflowed(self, chunk: AudioChunk) -> None:
        self.metrics.overflows += 1
        if self._user_overflow is not None:
            self._user_overflow(chunk)

    # -- supervision -------------------------------------------------------------------
    async def _supervise(self) -> None:
        cfg = self.config
        poll = min(0.25, cfg.stall_timeout_s / 4)
        while True:
            await self._clock.sleep(poll)
            stalled = (self._clock.now_ns() - self._last_block_ns) / 1e9 > cfg.stall_timeout_s
            if not self._error.is_set() and not stalled:
                continue
            if stalled and not self._error.is_set():
                self.metrics.stalls += 1
                self.metrics.record_error(f"no audio for {cfg.stall_timeout_s:.1f} s")
            self._error.clear()
            if not await self._restart():
                return

    async def _restart(self) -> bool:
        cfg = self.config
        await self._close_stream()
        for attempt in range(1, cfg.max_restarts + 1):
            await self._clock.sleep(cfg.restart_backoff_s * attempt)
            try:
                await self._open()
            except AudioDeviceUnavailableError as exc:
                self.metrics.record_error(f"restart {attempt}/{cfg.max_restarts}: {exc}")
                continue
            self.metrics.restarts += 1
            log.warning("microphone restarted after an error (attempt %d)", attempt)
            return True
        self._failed = (
            f"microphone unavailable after {cfg.max_restarts} restarts: {self.metrics.last_error}"
        )
        log.error(self._failed)
        self.buffer.close()
        return False

    # -- consumer ----------------------------------------------------------------------
    async def read(self) -> AudioChunk | None:
        chunk = await self.buffer.get()
        self.metrics.buffer_depth = len(self.buffer)
        if chunk is None and self._failed is not None:
            raise AudioDeviceUnavailableError(self._failed)
        return chunk
