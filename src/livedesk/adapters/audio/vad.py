"""Voice activity detection.

:class:`EnergyVAD` is the dependency-free default (D-016). A chunk is *voiced* if its
RMS exceeds ``max(threshold, noise_floor * floor_ratio)``, where the noise floor
adapts slowly during silence. Debouncing:

* speech **starts** after ``start_ms`` of consecutive voiced audio (a 20 ms click is
  ignored; a ≥ 60 ms cough is not, which is why intent holds have deadlines);
* speech **ends** after ``end_silence_ms`` of consecutive unvoiced audio. The reported
  end time is the end of the last voiced chunk, not the detection time.

Silero VAD is not implemented (D-024): it needs onnxruntime and a model download, and
no microphone is available here to validate it. The :class:`VAD` protocol is the
seam for adding it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from livedesk.adapters.audio.base import AudioChunk


class VadEventKind(StrEnum):
    START = "start"
    END = "end"


@dataclass(frozen=True, slots=True)
class VadEvent:
    kind: VadEventKind
    t_ns: int  # START: first voiced sample; END: end of last voiced chunk


class VAD(Protocol):
    @property
    def in_speech(self) -> bool: ...

    def process(self, chunk: AudioChunk) -> list[VadEvent]: ...


@dataclass
class EnergyVAD:
    threshold: float = 0.02
    floor_ratio: float = 3.0
    start_ms: int = 60
    end_silence_ms: int = 400
    floor_alpha: float = 0.05

    def __post_init__(self) -> None:
        self._in_speech = False
        self._voiced_ns = 0
        self._unvoiced_ns = 0
        self._first_voiced_ns: int | None = None
        self._last_voiced_end_ns = 0
        self._floor = 0.0

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def process(self, chunk: AudioChunk) -> list[VadEvent]:
        level = chunk.rms()
        voiced = level > max(self.threshold, self._floor * self.floor_ratio)
        events: list[VadEvent] = []
        if voiced:
            if self._voiced_ns == 0:
                self._first_voiced_ns = chunk.t_start_ns
            self._voiced_ns += chunk.duration_ns
            self._unvoiced_ns = 0
            self._last_voiced_end_ns = chunk.t_end_ns
            if not self._in_speech and self._voiced_ns >= self.start_ms * 1_000_000:
                self._in_speech = True
                events.append(
                    VadEvent(VadEventKind.START, self._first_voiced_ns or chunk.t_start_ns)
                )
        else:
            self._unvoiced_ns += chunk.duration_ns
            if not self._in_speech:
                self._voiced_ns = 0
                self._floor = (1 - self.floor_alpha) * self._floor + self.floor_alpha * level
            elif self._unvoiced_ns >= self.end_silence_ms * 1_000_000:
                self._in_speech = False
                self._voiced_ns = 0
                events.append(VadEvent(VadEventKind.END, self._last_voiced_end_ns))
        return events
