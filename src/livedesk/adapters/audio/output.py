"""Audio output (speakers or headphones): interruptible, volume-controlled playback.

``AudioOutput.play`` runs the blocking backend write in a worker thread. Cancelling
the awaiting task, or calling :meth:`AudioOutput.cancel`, flushes the device within
about one 40 ms piece plus the server buffer. That makes barge-in stop the assistant's
speech promptly. A playback error reopens the device once, then raises.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioDeviceUnavailableError
from livedesk.adapters.audio.devices import (
    AudioDeviceInfo,
    AudioDeviceManager,
    OutputStream,
    resample_linear,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AudioOutputConfig:
    backend: Literal["auto", "pulse", "sounddevice"] = "auto"
    device: str | None = None  # None = default output; else id or name substring
    sample_rate: int = 22_050
    volume: float = 1.0  # linear gain, 0..2

    def __post_init__(self) -> None:
        if not 0.0 <= self.volume <= 2.0:
            raise ValueError("volume must be 0..2")
        if not 8_000 <= self.sample_rate <= 48_000:
            raise ValueError("sample_rate must be 8000..48000 Hz")


class AudioOutput:
    def __init__(
        self, config: AudioOutputConfig | None = None, *, manager: AudioDeviceManager | None = None
    ) -> None:
        self.config = config or AudioOutputConfig()
        self._manager = manager
        self._stream: OutputStream | None = None
        self.device: AudioDeviceInfo | None = None
        self.volume = self.config.volume
        self.played = 0
        self.cancelled = 0
        self.errors = 0
        self._lock = asyncio.Lock()  # one utterance at a time
        self._cancel_requested = False

    async def open(self) -> None:
        if self._stream is not None:
            return
        manager = self._manager or AudioDeviceManager()
        self._manager = manager
        backend, device = await asyncio.to_thread(
            manager.resolve, self.config.device, kind="output", backend=self.config.backend
        )
        self._stream = await asyncio.to_thread(backend.open_output, device, self.config.sample_rate)
        self.device = device
        log.info("audio output open: %s (%s)", device.name, backend.name)

    def _prepare(self, samples: NDArray[np.float32], rate: int) -> NDArray[np.float32]:
        x = resample_linear(np.asarray(samples, np.float32), rate, self.config.sample_rate)
        if self.volume != 1.0:
            x = np.clip(x * self.volume, -1.0, 1.0).astype(np.float32)
        return x

    async def play(self, samples: NDArray[np.float32], sample_rate: int) -> bool:
        """Play to completion. Returns False if cancelled; raises on device failure."""
        async with self._lock:
            await self.open()
            data = self._prepare(samples, sample_rate)
            self._cancel_requested = False
            for attempt in (1, 2):
                stream = self._stream
                assert stream is not None
                fut = asyncio.ensure_future(asyncio.to_thread(stream.write, data))
                try:
                    await asyncio.shield(fut)
                except asyncio.CancelledError:
                    stream.flush()
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(fut, timeout=2.0)  # writer returns after flush
                    self.cancelled += 1
                    raise
                except AudioDeviceUnavailableError as exc:
                    self.errors += 1
                    log.warning("playback failed (%s); reopening the output device", exc)
                    await self._reset()
                    if attempt == 2:
                        raise
                    await self.open()
                    continue
                if self._cancel_requested:
                    self.cancelled += 1
                    return False
                self.played += 1
                return True
            return False  # pragma: no cover

    def cancel(self) -> None:
        """Stop current playback immediately (barge-in). Safe from the event loop."""
        self._cancel_requested = True
        if self._stream is not None:
            self._stream.flush()

    async def _reset(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(stream.close)

    async def close(self) -> None:
        await self._reset()


async def play_samples(
    samples: NDArray[np.float32], sample_rate: int, *, backend: str = "auto"
) -> None:
    out = AudioOutput(AudioOutputConfig(backend=backend, sample_rate=sample_rate))  # type: ignore[arg-type]
    try:
        await out.play(samples, sample_rate)
    finally:
        await out.close()
