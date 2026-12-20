"""Category D: local speech engines in the loop (Piper TTS, faster-whisper STT).

Run: ``uv run python -m livedesk.evaluation.voice_eval --out FILE``. Needs the
``stt`` extra and Piper (``scripts/setup_tts.sh``). Nothing is played aloud and no
microphone is opened.

Two parts:

1. **TTS:** Piper's time to first audio, its real-time factor, and the barge-in
   latency from ``cancel()`` to playback stopping.

   Playback goes to a silent real-time sink: a player that blocks for exactly the
   audio's duration and returns early on cancel. No audio device is opened, so
   device and driver latency are not included.
2. **Voice command to completed task:**
   * spoken commands are synthesised by Piper: **synthetic speech, not a human
     voice**;
   * they are optionally mixed with white noise;
   * they are transcribed by faster-whisper (real local inference) with the live
     path's acceptance thresholds;
   * the transcript is given to a full LiveDesk runtime (synthetic GUI, the mock
     planner) as the instruction;
   * a task succeeds if the page heading ends up as expected.

   Reported per STT model and noise level: WER, STT latency, intent accuracy
   (whether the planner's rules map the transcript to the same intent and slot as
   the reference text), task success and end-to-end time.

   The streaming VAD/STT adapter is not in this path (whole clips are transcribed),
   and the planner is the rule-based mock, not a language model.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from livedesk.adapters.audio.devices import resample_linear
from livedesk.adapters.stt.wer import word_errors
from livedesk.evaluation.provenance import provenance
from livedesk.evaluation.report import stats
from livedesk.evaluation.resources import ResourceSampler
from livedesk.inference.mock import LatencyProfile, RuleBasedPlanner

RATE = 16_000
PROFILE = LatencyProfile(ttft_s=0.35, per_action_s=0.12, jitter_s=0.05)  # as in bench

TTS_PROMPTS = [
    "Approval needed: click Delete all files.",
    "Approval needed: type text into the search box.",
    "Opening your calendar.",
    "I searched for machine learning courses. Here are the results.",
    "Stopped. Nothing else will run until you speak again.",
    "The page changed before I could click, so I am looking again.",
]


@dataclass(frozen=True)
class Command:
    text: str
    expected_title: str


COMMANDS = [
    Command("open my calendar", "Calendar"),
    Command("show me the calendar", "Calendar"),
    Command("can you open my calendar please", "Calendar"),
    Command("go to the calendar page", "Calendar"),
    Command("open the news", "News"),
    Command("show me today's news", "News"),
    Command("take me to the news page", "News"),
    Command("search for machine learning courses", "Results for machine learning courses"),
    Command("search for cheap flights to lisbon", "Results for cheap flights to lisbon"),
    Command("search for python tutorials", "Results for python tutorials"),
    Command("search for weather in london", "Results for weather in london"),
    Command("search for vegan recipes", "Results for vegan recipes"),
]


def intent_of(text: str) -> tuple[str, str]:
    """The (intent, slot) the rule planner's rules derive from an instruction."""
    if m := RuleBasedPlanner._SEARCH.search(text.strip()):
        return "search", " ".join(re.findall(r"[a-z0-9']+", m.group(1).lower()))
    low = text.lower()
    for page, _ in RuleBasedPlanner._PAGES:
        if page in low:
            return "open", page
    for word, _, _ in RuleBasedPlanner._DANGER:
        if word in low:
            return "danger", word
    return "none", ""


def _norm(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", s.lower()))


class SilentRealtimePlayer:
    """Blocks for the audio's duration, in 10 ms steps; no device is opened."""

    def __init__(self) -> None:
        self._cancelled = asyncio.Event()
        self.reached = asyncio.Event()  # set once mark_s of audio has played
        self.mark_s = 0.4
        self.cancel_at: float | None = None
        self.stopped_at: float | None = None
        self.played_s = 0.0

    async def play(self, samples: NDArray[np.float32], sample_rate: int) -> bool:
        left = len(samples) / sample_rate
        while left > 0:
            if self._cancelled.is_set():
                self.stopped_at = time.perf_counter()
                return False
            step = min(0.01, left)
            await asyncio.sleep(step)
            left -= step
            self.played_s += step
            if self.played_s >= self.mark_s:
                self.reached.set()
        return not self._cancelled.is_set()

    def cancel(self) -> None:
        if self.cancel_at is None:  # close() cancels again; the first call is the barge-in
            self.cancel_at = time.perf_counter()
        self._cancelled.set()

    async def close(self) -> None:
        return None


async def tts_part(reps: int) -> dict[str, Any]:
    from livedesk.adapters.tts.piper import VOICE, PiperSynthesizer, PiperTTS
    from livedesk.core.clock import MonotonicClock
    from livedesk.core.metrics import MetricsRegistry

    synth = PiperSynthesizer()
    t = time.perf_counter()
    synth.load()
    load_s = time.perf_counter() - t
    trials: list[dict[str, Any]] = []
    for rep in range(reps):
        for prompt in TTS_PROMPTS:
            # first audio and real-time factor (whole synthesis, no playback)
            t0 = time.perf_counter()
            first = None
            n = 0
            for chunk in synth.synthesize(prompt):
                if first is None:
                    first = time.perf_counter() - t0
                n += len(chunk)
            synth_s = time.perf_counter() - t0
            audio_s = n / synth.sample_rate
            # barge-in: cancel 0.4 s into playback through the real PiperTTS path
            player = SilentRealtimePlayer()
            metrics = MetricsRegistry(MonotonicClock())
            tts = PiperTTS(synth, player, metrics=metrics)
            task = asyncio.create_task(tts.speak(prompt))
            mark = asyncio.create_task(player.reached.wait())
            await asyncio.wait({task, mark}, return_when=asyncio.FIRST_COMPLETED)
            mark.cancel()
            await tts.cancel()
            await task
            await tts.close()
            stop_ms = (
                (player.stopped_at - player.cancel_at) * 1e3
                if player.stopped_at is not None and player.cancel_at is not None
                else None
            )
            trials.append({
                "rep": rep, "prompt": prompt, "first_audio_ms": round(first * 1e3, 2)
                if first is not None else None,
                "synthesis_s": round(synth_s, 4), "audio_s": round(audio_s, 3),
                "rtf": round(synth_s / audio_s, 4) if audio_s else None,
                "cancel_to_silence_ms": round(stop_ms, 2) if stop_ms is not None else None,
            })  # fmt: skip
    return {
        "voice": VOICE,
        "model_load_s": round(load_s, 2),
        "trials": trials,
        "summary": {
            "first_audio_ms": stats([x["first_audio_ms"] for x in trials]),
            "rtf": stats([x["rtf"] for x in trials]),
            "cancel_to_silence_ms": stats([x["cancel_to_silence_ms"] for x in trials]),
        },
        "real": "Piper synthesis (CPU); cancellation through PiperTTS.speak/cancel",
        "simulated": "the audio sink (silent, real-time, 10 ms steps): cancel_to_silence "
        "is LiveDesk's cancel path plus up to one 10 ms sink step; audio device and driver "
        "buffering are not included",
    }


def _white(x: NDArray[np.float32], snr_db: float, seed: int) -> NDArray[np.float32]:
    rng = np.random.default_rng(seed)
    p = float(np.mean(x.astype(np.float64) ** 2))
    noise = rng.normal(0, np.sqrt(p / 10 ** (snr_db / 10)), len(x))
    return (x + noise).astype(np.float32)


async def run_task(instruction: str, seed: int) -> tuple[str | None, float, str | None]:
    from livedesk.core.events import EventKind
    from livedesk.runtime import Runtime, RuntimeConfig

    rt = Runtime(RuntimeConfig(surface="synthetic", instruction=instruction,
                               mock_profile=PROFILE, mock_seed=seed))  # fmt: skip
    await rt.build()
    assert rt.coordinator is not None

    def done() -> str | None:
        v = rt.state.intent.get().committed_version
        if v < 1 or rt.bus.first(EventKind.TASK_COMPLETED, intent_version=v) is None:
            return None
        if rt.execute is not None and rt.execute.outstanding(v):
            return None
        return "task completed"

    rt.stop_when(done)
    title: str | None = None

    async def grab() -> None:
        nonlocal title
        heads = await rt.surface.query("#title")
        title = heads[0].label if heads else None

    rt.coordinator.before_cancel("voice-eval", grab)
    t0 = time.perf_counter()
    outcome = await rt.run(max_duration_s=15.0)
    return title, time.perf_counter() - t0, outcome.stop_reason


async def voice_part(models: list[str], snrs: list[float | None], threads: int) -> dict[str, Any]:
    from livedesk.adapters.stt.whisper import FasterWhisperTranscriber, WhisperSTTConfig
    from livedesk.adapters.tts.piper import PiperSynthesizer

    cfg = WhisperSTTConfig()
    synth = PiperSynthesizer()
    clips = {}
    for c in COMMANDS:
        audio = np.concatenate(list(synth.synthesize(c.text)))
        clips[c.text] = resample_linear(audio, synth.sample_rate, RATE)
    trials: list[dict[str, Any]] = []
    for model in models:
        tr = FasterWhisperTranscriber(model, cpu_threads=threads)
        tr.load()
        tr.transcribe(clips[COMMANDS[0].text], RATE)  # warm-up, not recorded
        for snr in snrs:
            for i, c in enumerate(COMMANDS):
                x = clips[c.text] if snr is None else _white(clips[c.text], snr, 7 + i)
                t0 = time.perf_counter()
                r = tr.transcribe(x, RATE)
                stt_ms = (time.perf_counter() - t0) * 1e3
                accepted = (bool(r.text.strip()) and r.no_speech_prob < cfg.no_speech_threshold
                            and r.avg_logprob >= cfg.min_avg_logprob)  # fmt: skip
                hyp = r.text.strip() if accepted else ""
                title: str | None = None
                run_s, stop = 0.0, "rejected by STT"
                if accepted:
                    title, run_s, stop_ = await run_task(hyp, seed=100 + i)
                    stop = stop_ or "deadline"
                trials.append({
                    "model": model, "snr_db": snr, "reference": c.text, "hypothesis": hyp,
                    "accepted": accepted, "word_errors": word_errors(c.text, hyp).errors,
                    "words": word_errors(c.text, hyp).words,
                    "stt_ms": round(stt_ms, 2), "audio_s": round(len(x) / RATE, 3),
                    "intent_ok": intent_of(hyp) == intent_of(c.text),
                    "expected_title": c.expected_title, "final_title": title,
                    "task_ok": title is not None and _norm(title) == _norm(c.expected_title),
                    "task_run_s": round(run_s, 3), "stop_reason": stop,
                })  # fmt: skip
    summary: dict[str, Any] = {}
    for model in models:
        for snr in snrs:
            rows = [t for t in trials if t["model"] == model and t["snr_db"] == snr]
            key = f"{model}/{'clean' if snr is None else f'snr{snr:g}'}"
            words = sum(r["words"] for r in rows)
            summary[key] = {
                "commands": len(rows),
                "wer": round(sum(r["word_errors"] for r in rows) / words, 4) if words else None,
                "accepted": sum(r["accepted"] for r in rows),
                "intent_accuracy": round(sum(r["intent_ok"] for r in rows) / len(rows), 4),
                "task_success": round(sum(r["task_ok"] for r in rows) / len(rows), 4),
                "stt_ms": stats([r["stt_ms"] for r in rows]),
                "speech_to_done_ms": stats(
                    [r["stt_ms"] + r["task_run_s"] * 1e3 for r in rows if r["task_ok"]]
                ),
            }
    return {
        "commands": [c.text for c in COMMANDS],
        "trials": trials,
        "summary": summary,
        "real": "Piper synthesis; faster-whisper transcription; the full LiveDesk runtime "
        "(intent, observe, inference loop, safety, execution) on the synthetic GUI",
        "simulated": "the speaker is Piper (synthetic speech, one voice), noise is white "
        "noise, the planner is the rule-based mock (not a language model)",
    }


async def evaluate(models: list[str], tts_reps: int, threads: int) -> dict[str, Any]:
    with ResourceSampler() as tts_res:
        tts = await tts_part(tts_reps)
    with ResourceSampler() as voice_res:
        voice = await voice_part(models, [None, 10.0], threads)
    return {
        "category": "D: local STT/TTS (synthetic speech; no microphone, no speaker)",
        "provenance": provenance(
            stt_threads=threads,
            stt_models=models,
            tts_reps=tts_reps,
            noise_seeds="7 + command index",
            task_seeds="100 + command index",
        ),
        "tts": {**tts, "resources": tts_res.summary()},
        "voice_to_task": {**voice, "resources": voice_res.summary()},
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="local speech engines in the loop (category D)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--models", default="tiny.en,base.en")
    ap.add_argument("--tts-reps", type=int, default=5)
    ap.add_argument("--threads", type=int, default=2)
    args = ap.parse_args()
    res = asyncio.run(evaluate(args.models.split(","), args.tts_reps, args.threads))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps({"tts": res["tts"]["summary"], "voice": res["voice_to_task"]["summary"]},
                     indent=1))  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
