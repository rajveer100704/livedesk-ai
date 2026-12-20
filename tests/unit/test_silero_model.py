"""SileroVAD with the real bundled model (needs the optional 'stt' extra)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioChunk
from livedesk.adapters.audio.silero import SileroVAD
from livedesk.adapters.audio.vad import VadEventKind

RATE = 16_000
pytest.importorskip("faster_whisper", reason="optional 'stt' extra not installed")
pytest.importorskip("onnxruntime", reason="optional 'stt' extra not installed")

CORPUS = Path.home() / ".cache/livedesk/corpus/librispeech-dev-clean-73"


def test_real_model_ignores_silence_and_broadband_noise() -> None:
    rng = np.random.default_rng(3)
    quiet = rng.normal(0, 0.001, RATE * 2).astype(np.float32)
    noise = rng.normal(0, 0.2, RATE * 2).astype(np.float32)  # loud hiss, not speech
    for signal in (quiet, noise):
        vad = SileroVAD()
        evs = [e for c in chunks_of(signal) for e in vad.process(c)]
        assert not any(e.kind is VadEventKind.START for e in evs)


@pytest.mark.skipif(not (CORPUS / "manifest.json").exists(), reason="STT corpus not fetched")
def test_real_model_detects_recorded_human_speech() -> None:
    from faster_whisper import decode_audio  # type: ignore[import-untyped,import-not-found,unused-ignore]

    items = json.loads((CORPUS / "manifest.json").read_text())["utterances"][:5]
    for it in items:
        audio = decode_audio(str(CORPUS / it["file"]), sampling_rate=RATE)
        vad = SileroVAD()
        evs = [e for c in chunks_of(audio.astype(np.float32)) for e in vad.process(c)]
        assert any(e.kind is VadEventKind.START for e in evs), it["id"]


def chunks_of(signal: NDArray[np.float32], size: int = 320) -> list[AudioChunk]:
    return [
        AudioChunk(i // size + 1, round(i * 1e9 / RATE), RATE, signal[i : i + size])
        for i in range(0, len(signal) - size + 1, size)
    ]
