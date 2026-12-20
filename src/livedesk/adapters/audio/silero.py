"""Silero VAD (v6, ONNX), streaming, behind the :class:`VAD` protocol.

The model file ships inside ``faster-whisper`` (extra ``stt``), so it needs no
separate download. It runs through ``onnxruntime`` on one thread. Each 512-sample
window (32 ms at 16 kHz) plus 64 samples of context gives a speech probability; the
LSTM state is carried between windows.

Decisions use hysteresis and the same debounce as :class:`EnergyVAD`:

* a window is voiced if ``p >= threshold`` (or ``p >= neg_threshold`` while in speech);
* speech STARTs after ``start_ms`` of consecutive voiced audio, timestamped at the
  first voiced sample;
* speech ENDs after ``end_silence_ms`` of unvoiced audio, timestamped at the end of the
  last voiced window.

Only 16 kHz input is supported.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioChunk
from livedesk.adapters.audio.vad import VadEvent, VadEventKind

WINDOW = 512
CONTEXT = 64
RATE = 16_000
WINDOW_NS = WINDOW * 1_000_000_000 // RATE  # 32 ms


def silero_model_path() -> str:
    env = os.environ.get("LIVEDESK_SILERO_MODEL")
    if env:
        return env
    try:
        import faster_whisper  # type: ignore[import-untyped,import-not-found,unused-ignore]
    except ImportError as exc:
        raise RuntimeError(
            "Silero VAD needs the optional 'stt' extra (uv sync --extra stt)"
        ) from exc
    return os.path.join(os.path.dirname(faster_whisper.__file__), "assets", "silero_vad_v6.onnx")


def _session(path: str) -> Any:
    import onnxruntime as ort  # type: ignore[import-untyped,import-not-found,unused-ignore]

    opts = ort.SessionOptions()
    opts.inter_op_num_threads = 1
    opts.intra_op_num_threads = 1
    opts.log_severity_level = 4
    return ort.InferenceSession(path, providers=["CPUExecutionProvider"], sess_options=opts)


@dataclass
class SileroVAD:
    threshold: float = 0.5
    neg_threshold: float = 0.35
    start_ms: int = 64  # two windows
    end_silence_ms: int = 400
    model_path: str | None = None
    session: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.session is None:
            self.session = _session(self.model_path or silero_model_path())
        self._h = np.zeros((1, 1, 128), np.float32)
        self._c = np.zeros((1, 1, 128), np.float32)
        self._context = np.zeros(CONTEXT, np.float32)
        self._pending = np.zeros(0, np.float32)
        self._pending_t_ns = 0  # timestamp of _pending[0]
        self._in_speech = False
        self._voiced_ns = 0
        self._unvoiced_ns = 0
        self._first_voiced_ns = 0
        self._last_voiced_end_ns = 0
        self.last_probability = 0.0
        self.windows = 0

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def probability(self, window: NDArray[np.float32]) -> float:
        x = np.concatenate([self._context, window]).reshape(1, CONTEXT + WINDOW)
        out, self._h, self._c = self.session.run(None, {"input": x, "h": self._h, "c": self._c})
        self._context = window[-CONTEXT:].copy()
        self.windows += 1
        return float(np.asarray(out).reshape(-1)[0])

    def process(self, chunk: AudioChunk) -> list[VadEvent]:
        if chunk.sample_rate != RATE:
            raise ValueError("SileroVAD supports 16 kHz audio only")
        if len(self._pending) == 0:
            self._pending_t_ns = chunk.t_start_ns
        self._pending = np.concatenate([self._pending, chunk.samples.astype(np.float32)])
        events: list[VadEvent] = []
        while len(self._pending) >= WINDOW:
            window, self._pending = self._pending[:WINDOW], self._pending[WINDOW:]
            t0 = self._pending_t_ns
            self._pending_t_ns += WINDOW_NS
            p = self.probability(window)
            self.last_probability = p
            voiced = p >= (self.neg_threshold if self._in_speech else self.threshold)
            if voiced:
                if self._voiced_ns == 0:
                    self._first_voiced_ns = t0
                self._voiced_ns += WINDOW_NS
                self._unvoiced_ns = 0
                self._last_voiced_end_ns = t0 + WINDOW_NS
                if not self._in_speech and self._voiced_ns >= self.start_ms * 1_000_000:
                    self._in_speech = True
                    events.append(VadEvent(VadEventKind.START, self._first_voiced_ns))
            else:
                self._unvoiced_ns += WINDOW_NS
                if not self._in_speech:
                    self._voiced_ns = 0
                elif self._unvoiced_ns >= self.end_silence_ms * 1_000_000:
                    self._in_speech = False
                    self._voiced_ns = 0
                    events.append(VadEvent(VadEventKind.END, self._last_voiced_end_ns))
        return events
