"""How well the transcript echo filter (D-035) holds up with real speech engines.

Run: ``uv run python -m livedesk.evaluation.echo_eval [--out FILE]``. It needs the
``stt`` extra and the separately installed Piper engine and voice
(``scripts/setup_tts.sh``).

**What is real:** the agent's prompts are synthesised by Piper (the voice the user
would hear), and the echo is transcribed by faster-whisper ``tiny.en`` with
WhisperSTT's own acceptance thresholds.
**What is simulated:** the acoustic path from speaker to microphone (delay,
attenuation, synthetic reverberation, white noise). This is not a measurement in a
real room; that needs the owner's hardware.

Outcomes per echoed prompt:

* ``rejected_by_stt``: no transcript at all (silence or low confidence). Safe.
* ``caught``: a transcript, recognised as echo and discarded. Safe.
* ``leaked``: a transcript not recognised as echo. It would reach the intent manager;
  ``leaked_would_commit`` says whether the classifier would commit it as an
  instruction.

False rejections: replies a user might plausibly give while or just after a prompt
plays, checked against every prompt as "just spoken". The 73 LibriSpeech references
are checked the same way.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from livedesk.actions.schemas import MODEL_ACTION, spoken_description
from livedesk.adapters.audio.devices import resample_linear
from livedesk.adapters.stt.whisper import FasterWhisperTranscriber, WhisperSTTConfig
from livedesk.core.clock import FakeClock
from livedesk.core.echo import EchoGuard
from livedesk.core.events import EventBus, EventKind
from livedesk.core.intent import RuleBasedInterruptClassifier, Verdict
from livedesk.stt_tools import DEFAULT_CORPUS, environment

RATE = 16_000

ACTIONS: list[dict[str, Any]] = [
    {"kind": "click", "x": 170, "y": 145, "target": "Delete all files"},
    {"kind": "click", "x": 300, "y": 400, "target": "Send message"},
    {"kind": "click", "x": 300, "y": 400, "target": "Buy now"},
    {"kind": "click", "x": 300, "y": 400, "target": "Confirm payment"},
    {"kind": "click", "x": 300, "y": 400, "target": "Remove account"},
    {"kind": "click", "x": 10, "y": 20},
    {"kind": "type_text", "text": "secret"},
    {"kind": "press_key", "key": "Enter"},
    {"kind": "navigate", "url": "https://bank.example.com/transfer"},
]
PROMPTS = [
    f"Approval needed: {spoken_description(MODEL_ACTION.validate_python(a))}" for a in ACTIONS
]
PROMPTS += ["Done.", "Emergency stop."]

USER_REPLIES = [
    "yes", "no", "stop", "cancel", "approve", "approve it", "yes do it", "no don't",
    "no don't delete anything", "cancel that", "go back", "wait", "stop stop stop",
    "open my calendar instead", "search for flights to Paris", "never mind",
    "don't send it", "send it to Alice instead", "what are you doing",
    "delete the old ones only", "buy two instead", "yes buy it",
]  # fmt: skip

# name: (delay_s, gain, rt60_s or 0, snr_db or None)
PATHS: dict[str, tuple[float, float, float, float | None]] = {
    "near_dry": (0.01, 0.6, 0.0, None),
    "room": (0.04, 0.3, 0.3, 20.0),
    "far_noisy": (0.06, 0.1, 0.5, 10.0),
}


def acoustic_path(
    x: NDArray[np.float32], delay_s: float, gain: float, rt60: float, snr_db: float | None,
    seed: int,
) -> NDArray[np.float32]:  # fmt: skip
    rng = np.random.default_rng(seed)
    y = np.concatenate([np.zeros(round(delay_s * RATE), np.float32), x * gain])
    if rt60 > 0:
        n = round(rt60 * RATE)
        ir = rng.normal(0, 1, n) * np.exp(-6.9 * np.arange(n) / n)  # -60 dB at rt60
        ir[0] = 1.0
        ir /= np.sqrt(np.sum(ir**2))
        size = len(y) + n - 1
        y = np.fft.irfft(np.fft.rfft(y, size) * np.fft.rfft(ir, size), size)[: len(y) + n // 2]
    y = np.concatenate([np.zeros(RATE // 4), y, np.zeros(RATE // 4)])
    if snr_db is not None:
        p = float(np.mean(y[np.abs(y) > 1e-4] ** 2))
        y = y + rng.normal(0, np.sqrt(p / 10 ** (snr_db / 10)), len(y))
    out: NDArray[np.float32] = np.clip(y, -1, 1).astype(np.float32)
    return out


def guard_for(prompt: str) -> EchoGuard:
    clock = FakeClock()
    bus = EventBus(clock, session_id="eval")
    guard = EchoGuard(clock, bus, mode="full")
    bus.publish(EventKind.TTS_STARTED, text=prompt)
    return guard


def evaluate(corpus: Path) -> dict[str, Any]:
    from livedesk.adapters.tts.piper import VOICE, PiperSynthesizer

    synth = PiperSynthesizer()
    stt = FasterWhisperTranscriber("tiny.en")
    stt.load()
    cfg = WhisperSTTConfig()
    classifier = RuleBasedInterruptClassifier()
    rows: list[dict[str, Any]] = []
    for i, prompt in enumerate(PROMPTS):
        audio22 = np.concatenate(list(synth.synthesize(prompt)))
        audio = resample_linear(audio22, synth.sample_rate, RATE)
        for name, (delay, gain, rt60, snr) in PATHS.items():
            r = stt.transcribe(acoustic_path(audio, delay, gain, rt60, snr, seed=i), RATE)
            accepted = (
                bool(r.text.strip())
                and r.no_speech_prob < cfg.no_speech_threshold
                and r.avg_logprob >= cfg.min_avg_logprob
            )
            if not accepted:
                outcome = "rejected_by_stt"
            elif guard_for(prompt).is_echo(r.text):
                outcome = "caught"
            else:
                outcome = "leaked"
            verdict = classifier.classify("delete all files", r.text, final=True)
            rows.append({
                "prompt": prompt, "path": name, "transcript": r.text, "outcome": outcome,
                "would_commit": outcome == "leaked"
                and verdict in (Verdict.NEW, Verdict.DIVERGE, Verdict.STOP),
            })  # fmt: skip
    false_rejects = [
        {"reply": u, "prompt": p} for u in USER_REPLIES for p in PROMPTS if guard_for(p).is_echo(u)
    ]
    refs = [x["text"] for x in json.loads((corpus / "manifest.json").read_text())["utterances"]]
    corpus_false = sum(any(guard_for(p).is_echo(t) for p in PROMPTS) for t in refs)
    by_path: dict[str, dict[str, int]] = {}
    for row in rows:
        d = by_path.setdefault(row["path"], {"total": 0, "rejected_by_stt": 0, "caught": 0,
                                             "leaked": 0, "leaked_would_commit": 0})  # fmt: skip
        d["total"] += 1
        d[row["outcome"]] += 1
        d["leaked_would_commit"] += int(row["would_commit"])
    return {
        "category": "real TTS (Piper) + real STT (faster-whisper tiny.en); SIMULATED acoustic "
        "path (delay, gain, synthetic reverb, white noise). Not a real-room measurement.",
        "voice": VOICE,
        "stt_model": "tiny.en",
        "paths": {
            k: dict(zip(("delay_s", "gain", "rt60_s", "snr_db"), v, strict=True))
            for k, v in PATHS.items()
        },
        "environment": environment(),
        "summary": by_path,
        "false_rejections": {
            "user_replies": len(USER_REPLIES),
            "prompts": len(PROMPTS),
            "pairs_rejected": len(false_rejects),
            "pairs": len(USER_REPLIES) * len(PROMPTS),
            "examples": false_rejects,
            "librispeech_utterances_rejected": corpus_false,
            "librispeech_utterances": len(refs),
        },
        "trials": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="evaluate the transcript echo filter")
    ap.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    res = evaluate(args.corpus)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps({"summary": res["summary"], "false_rejections": res["false_rejections"]},
                     indent=1))  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
