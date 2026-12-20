"""Compare VAD providers (EnergyVAD vs SileroVAD) on recorded speech and on noise.

Run: ``uv run python -m livedesk.evaluation.vad_compare [--out FILE]``
(needs the ``stt`` extra and the corpus from ``scripts/fetch_stt_corpus.py``).

Categories, reported separately:

1. **Recorded human speech** (LibriSpeech, CC BY 4.0), clean and mixed with white
   noise at 20/10/5 dB SNR. Every clip is padded with 0.5 s of lead-in and 0.8 s of
   tail containing *only* the noise (or near-silence), so ground truth is known by
   construction:

   * **false start in lead**: a START during the lead-in, where no speech exists;
   * **detected**: a START at or after the end of the lead-in;
   * **ended**: an END event before the clip finishes (not stuck in "speech");
   * **segments per clip**: STARTs per clip (above 1 = one utterance split in two).

   No onset-latency figure is given: there is no hand-labelled onset. A model-derived
   reference (Whisper word timestamps) was tried and rejected, because it snaps to the
   clip start. The VAD reports START at the first voiced sample, so its decision
   delay is the configured debounce: 60 ms (energy) or 64 ms (Silero).
2. **Synthetic non-speech** (generated here): white noise, pink noise, a 50 Hz hum,
   keyboard-like clicks, cough-like bursts, and the v0.1 "synthetic speech" tone pair.
   Metric: false START triggers.

None of this is microphone input; microphone validation needs a person (`mic-test`).
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioChunk
from livedesk.adapters.audio.silero import SileroVAD
from livedesk.adapters.audio.vad import VAD, EnergyVAD, VadEventKind
from livedesk.stt_tools import DEFAULT_CORPUS, environment

RATE = 16_000
CHUNK = 320


def _chunks(x: NDArray[np.float32]) -> list[AudioChunk]:
    return [
        AudioChunk(i // CHUNK + 1, round(i * 1e9 / RATE), RATE, x[i : i + CHUNK])
        for i in range(0, len(x) - CHUNK + 1, CHUNK)
    ]


def run_vad(
    make: Callable[[], VAD], x: NDArray[np.float32]
) -> tuple[list[float], list[float], float]:
    """Returns (START times s, END times s, processing ms per second of audio)."""
    vad = make()
    starts: list[float] = []
    ends: list[float] = []
    t = time.perf_counter()
    for c in _chunks(x):
        for e in vad.process(c):
            (starts if e.kind is VadEventKind.START else ends).append(e.t_ns / 1e9)
    ms = (time.perf_counter() - t) * 1000
    return starts, ends, ms / (len(x) / RATE)


def _pad(x: NDArray[np.float32], lead_s: float = 0.5, tail_s: float = 0.8) -> NDArray[np.float32]:
    rng = np.random.default_rng(0)
    lead = rng.normal(0, 3e-4, round(lead_s * RATE)).astype(np.float32)
    tail = rng.normal(0, 3e-4, round(tail_s * RATE)).astype(np.float32)
    return np.concatenate([lead, x.astype(np.float32), tail])


def _add_noise(x: NDArray[np.float32], snr_db: float, seed: int) -> NDArray[np.float32]:
    rng = np.random.default_rng(seed)
    p_sig = float(np.mean(np.square(x[np.abs(x) > 1e-3]))) if np.any(np.abs(x) > 1e-3) else 1e-6
    noise = rng.normal(0, np.sqrt(p_sig / 10 ** (snr_db / 10)), len(x))
    return np.clip(x + noise, -1, 1).astype(np.float32)


def nonspeech_signals() -> dict[str, NDArray[np.float64]]:
    rng = np.random.default_rng(42)
    n = RATE * 3
    t = np.arange(n) / RATE
    white = rng.normal(0, 0.1, n)
    pink = np.cumsum(rng.normal(0, 1, n))
    pink = pink - np.convolve(pink, np.ones(400) / 400, mode="same")
    pink = 0.1 * pink / (np.std(pink) + 1e-9)
    hum = 0.2 * np.sin(2 * np.pi * 50 * t) + 0.05 * np.sin(2 * np.pi * 150 * t)
    clicks = np.zeros(n)
    for k in range(0, n - 80, RATE // 6):  # 6 key presses per second, 5 ms each
        clicks[k : k + 80] = rng.normal(0, 0.5, 80) * np.exp(-np.arange(80) / 15)
    cough = np.zeros(n)
    for start in (0.5, 1.6, 2.4):
        a, m = round(start * RATE), round(0.25 * RATE)
        env = np.exp(-np.arange(m) / (0.06 * RATE))
        cough[a : a + m] = 0.5 * rng.normal(0, 1, m) * env
    tone = (
        0.3
        * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * t))
        * (np.sin(2 * np.pi * 180 * t) + 0.5 * np.sin(2 * np.pi * 720 * t))
        / 1.5
    )
    return {
        "white_noise": white, "pink_noise": pink, "hum_50hz": hum, "keyboard_clicks": clicks,
        "cough_bursts": cough, "v0.1_synthetic_speech_tone": tone,
    }  # fmt: skip


LEAD_S = 0.5


def evaluate(corpus: Path, limit: int | None) -> dict[str, Any]:
    from faster_whisper import decode_audio  # type: ignore[import-untyped,import-not-found,unused-ignore]

    vads: dict[str, Callable[[], VAD]] = {"energy": EnergyVAD, "silero": SileroVAD}
    items = json.loads((corpus / "manifest.json").read_text())["utterances"][:limit]
    clips = [
        _pad(decode_audio(str(corpus / it["file"]), sampling_rate=RATE), lead_s=LEAD_S)
        for it in items
    ]
    speech: dict[str, Any] = {}
    for cond in ("clean", "snr20", "snr10", "snr5"):
        speech[cond] = {}
        for name, make in vads.items():
            false_lead = detected = ended = 0
            segs: list[int] = []
            cost: list[float] = []
            for i, x in enumerate(clips):
                sig = x if cond == "clean" else _add_noise(x, float(cond[3:]), seed=i)
                starts, ends, ms = run_vad(make, sig)
                cost.append(ms)
                segs.append(len(starts))
                false_lead += any(t < LEAD_S for t in starts)
                detected += any(t >= LEAD_S for t in starts)
                ended += bool(ends) and len(ends) >= len(starts)
            n = len(clips)
            speech[cond][name] = {
                "clips": n,
                "false_start_in_lead": false_lead,
                "detected": detected,
                "ended": ended,
                "segments_per_clip_mean": round(statistics.fmean(segs), 2),
                "cpu_ms_per_audio_s": round(statistics.fmean(cost), 3),
            }
    nonspeech: dict[str, Any] = {}
    for sname, raw in nonspeech_signals().items():
        nonspeech[sname] = {
            name: len(run_vad(make, raw.astype(np.float32))[0]) for name, make in vads.items()
        }
    return {
        "categories": {
            "speech": "recorded human speech (LibriSpeech, CC BY 4.0), clean and with white "
            "noise; 0.5 s noise-only lead-in and 0.8 s tail give ground truth by construction",
            "nonspeech": "synthetic non-speech signals generated in code (3 s each)",
            "not_covered": "real microphone input (needs a person: livedesk mic-test)",
        },
        "settings": {"energy": vars(EnergyVAD()), "silero": {
            "threshold": 0.5, "neg_threshold": 0.35, "start_ms": 64, "end_silence_ms": 400}},
        "environment": environment(),
        "speech": speech,
        "nonspeech_false_starts": nonspeech,
    }  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser(description="compare EnergyVAD and SileroVAD")
    ap.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    res = evaluate(args.corpus, args.limit)
    text = json.dumps(res, indent=1)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n")
    print(
        json.dumps({"speech": res["speech"], "nonspeech": res["nonspeech_false_starts"]}, indent=1)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
