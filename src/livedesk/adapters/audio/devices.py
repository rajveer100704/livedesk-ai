"""Audio devices: descriptors, configuration, metrics, the backend contract and the manager.

A *backend* is a host audio API:

* ``pulse``: PulseAudio or PipeWire-pulse via libpulse. This covers Linux desktops and
  WSLg, where the Windows default microphone and speaker appear as ``RDPSource`` and
  ``RDPSink``.
* ``sounddevice``: PortAudio. This covers macOS, Windows, and Linux with PortAudio.

Every backend delivers **mono float32 blocks in [-1, 1]** at the requested sample rate.
That is the internal audio format of the whole pipeline (``AudioChunk``). A backend
that cannot capture at the requested rate captures at the device rate, and the
stream resamples (``resample_linear``).

Device callbacks run on backend threads. They must not block and must not touch
event-loop state; ``MicrophoneSource`` handles the hand-off.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

import numpy as np
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioDeviceUnavailableError

BlockCallback = Callable[[NDArray[np.float32]], None]
ErrorCallback = Callable[[BaseException], None]


@dataclass(frozen=True, slots=True)
class AudioDeviceInfo:
    """One input or output endpoint as reported by a backend.

    ``device_id`` is backend-specific and stable for the life of the device (a
    PulseAudio source name, or a PortAudio index rendered as a string).
    """

    backend: str
    device_id: str
    name: str
    max_input_channels: int
    max_output_channels: int
    default_sample_rate: int
    is_default_input: bool = False
    is_default_output: bool = False

    @property
    def is_input(self) -> bool:
        return self.max_input_channels > 0

    @property
    def is_output(self) -> bool:
        return self.max_output_channels > 0

    @property
    def is_monitor(self) -> bool:
        """A PulseAudio monitor source records *speaker output*, not a microphone."""
        return self.device_id.endswith(".monitor")


@dataclass(frozen=True, slots=True)
class AudioCaptureConfig:
    """Microphone capture settings.

    ``device`` selects an input: ``None`` means the backend default; otherwise give an
    exact device id or a case-insensitive name substring. If an explicitly chosen
    device disappears, capture fails with an error; it never silently switches to
    another microphone.
    """

    backend: Literal["auto", "pulse", "sounddevice"] = "auto"
    device: str | None = None
    sample_rate: int = 16_000
    channels: int = 1  # mono only, for now
    frame_ms: int = 20
    buffer_s: float = 10.0  # bound of the device → event-loop queue
    max_restarts: int = 5  # consecutive failed restarts before giving up
    restart_backoff_s: float = 0.5
    stall_timeout_s: float = 2.0  # no audio for this long counts as a device error

    def __post_init__(self) -> None:
        if self.channels != 1:
            raise ValueError("only mono capture is supported")
        if not 8_000 <= self.sample_rate <= 48_000:
            raise ValueError("sample_rate must be 8000..48000 Hz")
        if not 5 <= self.frame_ms <= 200:
            raise ValueError("frame_ms must be 5..200")
        if self.buffer_s <= 0 or self.stall_timeout_s <= 0:
            raise ValueError("buffer_s and stall_timeout_s must be positive")

    @property
    def frame_samples(self) -> int:
        return self.sample_rate * self.frame_ms // 1000


@dataclass(slots=True)
class AudioCaptureMetrics:
    """Counters for one capture session. Updated on the event-loop thread only."""

    blocks: int = 0
    samples: int = 0
    overflows: int = 0  # blocks dropped because the consumer fell behind
    errors: int = 0
    restarts: int = 0
    stalls: int = 0
    last_error: str | None = None
    last_rms: float = 0.0
    peak: float = 0.0
    clipped_samples: int = 0
    buffer_depth: int = 0
    buffer_capacity: int = 0
    device: str | None = None
    backend: str | None = None
    sample_rate: int = 0
    history: list[str] = field(default_factory=list)  # bounded error history

    def record_error(self, message: str, keep: int = 20) -> None:
        self.errors += 1
        self.last_error = message
        self.history.append(message)
        del self.history[:-keep]

    def as_dict(self) -> dict[str, object]:
        return {
            "backend": self.backend,
            "device": self.device,
            "sample_rate": self.sample_rate,
            "blocks": self.blocks,
            "samples": self.samples,
            "overflows": self.overflows,
            "errors": self.errors,
            "restarts": self.restarts,
            "stalls": self.stalls,
            "last_error": self.last_error,
            "rms": round(self.last_rms, 5),
            "peak": round(self.peak, 5),
            "clipped_samples": self.clipped_samples,
            "buffer_depth": self.buffer_depth,
            "buffer_capacity": self.buffer_capacity,
        }


class AudioStream(Protocol):
    def start(self) -> None: ...

    def stop(self) -> None: ...

    def close(self) -> None: ...


class OutputStream(Protocol):
    def write(self, samples: NDArray[np.float32]) -> None:
        """Blocking write (call from a worker thread)."""
        ...

    def flush(self) -> None:
        """Discard queued audio immediately (barge-in)."""
        ...

    def close(self) -> None: ...


class AudioBackend(Protocol):
    name: str

    def available(self) -> tuple[bool, str]:
        """(usable, reason). Must not open any device."""
        ...

    def list_devices(self) -> list[AudioDeviceInfo]: ...

    def open_input(
        self,
        device: AudioDeviceInfo,
        sample_rate: int,
        block_samples: int,
        on_block: BlockCallback,
        on_error: ErrorCallback,
    ) -> AudioStream:
        """Open (not start) a mono capture stream delivering ``block_samples`` per block."""
        ...

    def open_output(self, device: AudioDeviceInfo, sample_rate: int) -> OutputStream: ...


def resample_linear(x: NDArray[np.float32], src_rate: int, dst_rate: int) -> NDArray[np.float32]:
    """Resample mono audio by linear interpolation, with a crude low-pass on downsampling.

    This is adequate for VAD and speech recognition, which are band-limited to speech.
    It is not intended for music. Edge effects at block boundaries are below the
    speech-recognition noise floor.
    """
    if src_rate == dst_rate or len(x) == 0:
        return x.astype(np.float32, copy=False)
    if dst_rate < src_rate:
        k = max(1, round(src_rate / dst_rate))
        if k > 1:  # moving-average anti-alias filter
            x = np.convolve(x, np.ones(k, dtype=np.float32) / k, mode="same").astype(np.float32)
    n_out = max(1, round(len(x) * dst_rate / src_rate))
    t_out = np.linspace(0.0, len(x) - 1, n_out)
    return np.interp(t_out, np.arange(len(x)), x).astype(np.float32)


def default_backend_order() -> tuple[str, ...]:
    return ("pulse", "sounddevice") if sys.platform.startswith("linux") else ("sounddevice",)


def make_backend(name: str) -> AudioBackend:
    if name == "pulse":
        from livedesk.adapters.audio.pulse import PulseBackend

        return PulseBackend()
    if name == "sounddevice":
        from livedesk.adapters.audio.sd_backend import SoundDeviceBackend

        return SoundDeviceBackend()
    raise ValueError(f"unknown audio backend {name!r}")


class AudioDeviceManager:
    """Chooses a backend and resolves device selections. Never opens a device itself."""

    def __init__(self, backends: Sequence[AudioBackend] | None = None) -> None:
        if backends is None:
            backends = [make_backend(n) for n in default_backend_order()]
        self._backends = list(backends)

    def status(self) -> list[tuple[str, bool, str]]:
        return [(b.name, *b.available()) for b in self._backends]

    def backend(self, name: str = "auto") -> AudioBackend:
        reasons = []
        for b in self._backends:
            if name not in ("auto", b.name):
                continue
            ok, why = b.available()
            if ok:
                return b
            reasons.append(f"{b.name}: {why}")
        if name != "auto" and not any(b.name == name for b in self._backends):
            raise AudioDeviceUnavailableError(f"audio backend {name!r} is not configured")
        raise AudioDeviceUnavailableError(
            "no usable audio backend (" + "; ".join(reasons) + "). See docs/AUDIO_PIPELINE.md"
        )

    def list_devices(self, name: str = "auto") -> list[AudioDeviceInfo]:
        return self.backend(name).list_devices()

    def resolve(
        self, selector: str | None, *, kind: Literal["input", "output"], backend: str = "auto"
    ) -> tuple[AudioBackend, AudioDeviceInfo]:
        b = self.backend(backend)
        devices = [d for d in b.list_devices() if (d.is_input if kind == "input" else d.is_output)]
        # a monitor records speaker output: never pick one implicitly
        real = [d for d in devices if not d.is_monitor] if kind == "input" else devices
        if selector is None:
            flag = "is_default_input" if kind == "input" else "is_default_output"
            for d in real:
                if getattr(d, flag):
                    return b, d
            if real:
                return b, real[0]
            raise AudioDeviceUnavailableError(f"no audio {kind} device found ({b.name})")
        for d in devices:
            if d.device_id == selector:
                return b, d
        matches = [d for d in devices if selector.lower() in d.name.lower()]
        if len(matches) == 1:
            return b, matches[0]
        if not matches:
            raise AudioDeviceUnavailableError(f"no {kind} device matches {selector!r}")
        names = ", ".join(repr(d.name) for d in matches)
        raise AudioDeviceUnavailableError(f"{selector!r} is ambiguous: {names}")
