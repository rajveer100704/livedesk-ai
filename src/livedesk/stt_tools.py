"""``livedesk transcribe-test``: evaluate the local STT engine.

Two modes:

* ``--corpus DIR`` (the default corpus comes from ``scripts/fetch_stt_corpus.py``):
  transcribes recorded human speech (LibriSpeech, CC BY 4.0) with the real engine and
  reports word error rate, final-transcription latency per clip, and the real-time
  factor. Results are written as JSON with environment provenance. **Category:** real
  STT engine on recorded speech. It is *not* microphone input.
* ``--mic SECONDS``: records from the microphone after an explicit prompt (or ``--yes``)
  and prints the transcript and its latency. The audio stays in memory only.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import numpy as np

from livedesk.adapters.stt.wer import corpus_wer, word_errors
from livedesk.adapters.stt.whisper import FasterWhisperTranscriber

DEFAULT_CORPUS = Path.home() / ".cache/livedesk/corpus/librispeech-dev-clean-73"


def environment() -> dict[str, Any]:
    import importlib.metadata as md

    def ver(pkg: str) -> str | None:
        try:
            return md.version(pkg)
        except md.PackageNotFoundError:
            return None

    mem_gb = None
    if Path("/proc/meminfo").exists():
        first = Path("/proc/meminfo").read_text().splitlines()[0]
        mem_gb = round(int(first.split()[1]) / 1024**2, 1)
    cpu = platform.processor() or platform.machine()
    if Path("/proc/cpuinfo").exists():
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    return {
        "timestamp_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpu": cpu,
        "cpu_count": os.cpu_count(),
        "memory_gb": mem_gb,
        "livedesk": ver("livedesk"),
        "faster_whisper": ver("faster-whisper"),
        "ctranslate2": ver("ctranslate2"),
    }


def _pct(xs: list[float], p: float) -> float:
    s = sorted(xs)
    return s[max(0, min(len(s) - 1, round(p / 100 * len(s) + 0.5) - 1))]  # nearest rank


def evaluate_corpus(
    corpus: Path, *, model: str, limit: int | None, threads: int, out: TextIO
) -> dict[str, Any]:
    from faster_whisper import decode_audio  # type: ignore[import-untyped,import-not-found,unused-ignore]

    manifest = json.loads((corpus / "manifest.json").read_text())
    items = manifest["utterances"][:limit] if limit else manifest["utterances"]
    tr = FasterWhisperTranscriber(model, cpu_threads=threads)
    t = time.perf_counter()
    tr.load()
    load_s = time.perf_counter() - t
    # One warm-up on the first clip (excluded from the statistics, and reported).
    warm = decode_audio(str(corpus / items[0]["file"]), sampling_rate=16_000)
    tr.transcribe(warm, 16_000)
    rows = []
    for i, it in enumerate(items, 1):
        audio = decode_audio(str(corpus / it["file"]), sampling_rate=16_000)
        t = time.perf_counter()
        r = tr.transcribe(audio, 16_000)
        ms = (time.perf_counter() - t) * 1000
        w = word_errors(it["text"], r.text)
        rows.append({
            "id": it["id"], "audio_s": round(len(audio) / 16_000, 3), "latency_ms": round(ms, 1),
            "rtf": round(ms / 1000 / (len(audio) / 16_000), 4), "errors": w.errors,
            "words": w.words, "reference": it["text"], "hypothesis": r.text,
            "confidence": round(r.confidence, 4), "no_speech_prob": round(r.no_speech_prob, 4),
        })  # fmt: skip
        so_far = corpus_wer([(x["reference"], x["hypothesis"]) for x in rows]).wer
        print(f"\r  {i}/{len(items)}  WER so far {so_far:.3%}", end="", file=out, flush=True)
    print(file=out)
    lat = [r["latency_ms"] for r in rows]
    total = corpus_wer([(r["reference"], r["hypothesis"]) for r in rows])
    audio_s = sum(r["audio_s"] for r in rows)
    return {
        "category": "real STT engine on recorded human speech (LibriSpeech); not microphone input",
        "engine": tr.name,
        "settings": {
            "compute_type": "int8",
            "beam_size": 1,
            "cpu_threads": threads,
            "language": "en",
            "vad_filter": False,
        },
        "corpus": {
            "path": corpus.name,
            "source": manifest.get("source"),
            "licence": manifest.get("licence"),
            "utterances": len(rows),
        },
        "environment": environment(),
        "model_load_s": round(load_s, 2),
        "warmup": "1 clip, excluded",
        "summary": {
            "wer": round(total.wer, 5),
            "word_errors": total.errors,
            "words": total.words,
            "audio_s": round(audio_s, 2),
            "rtf": round(sum(lat) / 1000 / audio_s, 4),
            "latency_ms_p50": _pct(lat, 50),
            "latency_ms_p90": _pct(lat, 90),
            "latency_ms_p95": _pct(lat, 95),
            "latency_ms_max": max(lat),
            "latency_ms_mean": round(statistics.fmean(lat), 1),
            "clip_s_min": min(r["audio_s"] for r in rows),
            "clip_s_max": max(r["audio_s"] for r in rows),
        },
        "trials": rows,
    }


async def transcribe_mic(*, seconds: float, model: str, assume_yes: bool, out: TextIO) -> int:
    from livedesk.adapters.audio.devices import AudioCaptureConfig
    from livedesk.audio_tools import record

    if not assume_yes:
        if not sys.stdin.isatty():
            print("refusing to open the microphone without confirmation (use --yes)", file=out)
            return 2
        await asyncio.to_thread(input, f"Press Enter, then speak for up to {seconds:.0f} s: ")
    tr = FasterWhisperTranscriber(model)
    await asyncio.to_thread(tr.load)
    chunks, metrics, dev = await record(AudioCaptureConfig(), seconds)
    audio = np.concatenate([c.samples for c in chunks]) if chunks else np.zeros(0, np.float32)
    t = time.perf_counter()
    r = await asyncio.to_thread(tr.transcribe, audio, 16_000)
    ms = (time.perf_counter() - t) * 1000
    print(
        f"device: {dev}  captured {len(audio) / 16_000:.2f} s  errors: {metrics['errors']}",
        file=out,
    )
    print(f"transcript: {r.text!r}", file=out)
    print(f"engine latency: {ms:.0f} ms  confidence: {r.confidence:.2f}  "
          f"no_speech_prob: {r.no_speech_prob:.2f}", file=out)  # fmt: skip
    del chunks, audio  # in memory only, never written
    return 0


def main(args: Any, out: TextIO = sys.stdout) -> int:
    if args.mic:
        return asyncio.run(
            transcribe_mic(seconds=args.mic, model=args.model, assume_yes=args.yes, out=out)
        )
    corpus = Path(args.corpus) if args.corpus else DEFAULT_CORPUS
    if not (corpus / "manifest.json").exists():
        print(f"no corpus at {corpus}: run `uv run --with pyarrow python "
              "scripts/fetch_stt_corpus.py`", file=out)  # fmt: skip
        return 2
    res = evaluate_corpus(corpus, model=args.model, limit=args.limit, threads=args.threads, out=out)
    s = res["summary"]
    print(f"{res['engine']}: WER {s['wer']:.2%} ({s['word_errors']}/{s['words']} words), "
          f"RTF {s['rtf']}, latency P50 {s['latency_ms_p50']} ms / P95 {s['latency_ms_p95']} ms "
          f"over {res['corpus']['utterances']} clips ({s['clip_s_min']}-{s['clip_s_max']} s)",
          file=out)  # fmt: skip
    if args.out:
        dest = Path(args.out)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(res, indent=1) + "\n")
        print(f"wrote {dest}", file=out)
    return 0
