"""SileroVAD: decision logic with a scripted session, and the real bundled model."""

from __future__ import annotations

from collections.abc import Iterator

import numpy as np
import pytest
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioChunk
from livedesk.adapters.audio.silero import WINDOW, WINDOW_NS, SileroVAD
from livedesk.adapters.audio.vad import VadEvent, VadEventKind

RATE = 16_000


class ScriptedSession:
    """Stands in for onnxruntime: returns the next scripted probability per window."""

    def __init__(self, probs: list[float]) -> None:
        self._it: Iterator[float] = iter(probs)
        self.inputs: list[NDArray[np.float32]] = []

    def run(self, _outputs: object, feeds: dict[str, NDArray[np.float32]]) -> list[object]:
        self.inputs.append(feeds["input"])
        return [np.array([[next(self._it, 0.0)]], np.float32), feeds["h"], feeds["c"]]


def chunks(n_samples: int, size: int = 320, value: float = 0.1) -> list[AudioChunk]:
    out: list[AudioChunk] = []
    t = 0
    for i in range(0, n_samples, size):
        n = min(size, n_samples - i)
        out.append(AudioChunk(len(out) + 1, t, RATE, np.full(n, value, np.float32)))
        t += round(n * 1e9 / RATE)
    return out


def events(vad: SileroVAD, cs: list[AudioChunk]) -> list[VadEvent]:
    return [e for c in cs for e in vad.process(c)]


def test_hysteresis_debounce_and_window_accurate_timestamps() -> None:
    # windows: 2 silent, 3 voiced, a dip to 0.4 (kept by neg_threshold), 13 silent
    probs = [0.1, 0.1, 0.9, 0.9, 0.9, 0.4, *([0.1] * 13)]
    vad = SileroVAD(session=ScriptedSession(probs), start_ms=64, end_silence_ms=400)
    evs = events(vad, chunks(len(probs) * WINDOW))  # 20 ms chunks: not window-aligned
    assert [e.kind for e in evs] == [VadEventKind.START, VadEventKind.END]
    assert evs[0].t_ns == 2 * WINDOW_NS  # first voiced sample, not the detection time
    assert evs[1].t_ns == 6 * WINDOW_NS  # end of the last voiced window (the 0.4 dip)
    assert not vad.in_speech


def test_a_single_voiced_window_is_not_speech() -> None:
    vad = SileroVAD(session=ScriptedSession([0.1, 0.95, 0.1, 0.1]), start_ms=64)
    assert events(vad, chunks(4 * WINDOW)) == []


def test_model_input_carries_64_samples_of_context() -> None:
    session = ScriptedSession([0.0, 0.0])
    vad = SileroVAD(session=session)
    samples = (np.arange(2 * WINDOW) / 10_000).astype(np.float32)
    vad.process(AudioChunk(1, 0, RATE, samples))
    first, second = session.inputs
    assert first.shape == (1, 576) and not first[0, :64].any()  # zero context at the start
    assert np.array_equal(second[0, :64], samples[WINDOW - 64 : WINDOW])


def test_only_16khz_is_accepted() -> None:
    vad = SileroVAD(session=ScriptedSession([]))
    with pytest.raises(ValueError, match="16 kHz"):
        vad.process(AudioChunk(1, 0, 8_000, np.zeros(160, np.float32)))
