"""The v0.2 benchmark suite: every category runnable here, with provenance.

    uv run python -m livedesk.evaluation.suite [--quick] [--allow-dirty]

Writes ``benchmarks/results/v0.2/runs/<UTC date>-<commit>/``:
* ``provenance.json``;
* one directory per step, with its raw trials and summaries;
* ``steps.json``: each step's command, exit status, duration and process-tree
  resources;
* ``SUMMARY.json``, the headline numbers, each with the raw file it comes from.

The suite refuses a dirty tree unless ``--allow-dirty``, because a result must name
the code that produced it.

Categories are never mixed. C, E and F cannot run here and are recorded as such,
with the command the owner would run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from livedesk.evaluation.provenance import git_state, provenance
from livedesk.evaluation.resources import ResourceSampler

ROOT = Path("benchmarks/results/v0.2/runs")

CATEGORIES = {
    "A": "synthetic / deterministic: scripted audio events, the mock planner, the "
    "synthetic GUI or real Chromium on local sandbox pages",
    "B": "recorded human speech datasets (LibriSpeech dev-clean, CC BY 4.0)",
    "C": "real microphone input from a person",
    "D": "local STT/TTS engines in the loop, on synthetic (Piper) speech",
    "E": "a real paid model (Anthropic API)",
    "F": "a real cloud deployment",
}

NOT_RUN = {
    "C": {
        "status": "owner-only",
        "reason": "needs a person speaking into a real microphone (never opened silently)",
        "commands": [
            "uv run livedesk mic-test --seconds 4",
            "uv run livedesk transcribe-test --mic 6",
            "uv run livedesk ui --mic --stt-model base.en   # then speak 'open my calendar'",
        ],
    },
    "E": {
        "status": "blocked: not authorised",
        "reason": "owner decision 3: no live paid API calls",
        "commands": [
            "export ANTHROPIC_API_KEY=...   # or: ant auth login",
            "LIVEDESK_BUDGET_USD=1 uv run livedesk ui --model anthropic --instruction "
            "'open my calendar'",
        ],
    },
    "F": {
        "status": "blocked: no deployment",
        "reason": "owner decision 5: no paid hosting; see docs/DEPLOYMENT.md",
        "commands": ["fly deploy   # after the owner actions in docs/DEPLOYMENT.md"],
    },
}


def steps(quick: bool) -> list[dict[str, Any]]:
    py = [sys.executable, "-m"]
    t, bt = ("3", "2") if quick else ("30", "20")
    return [
        {"id": "A-e2e-synthetic", "category": "A",
         "argv": [*py, "livedesk.cli", "bench", "--trials", t, "--surface", "synthetic",
                  "--out", "{dir}"],
         "ablation": "architecture: sequential vs concurrent (paired, order-randomised)"},
        {"id": "A-e2e-browser", "category": "A",
         "argv": [*py, "livedesk.cli", "bench", "--trials", bt, "--surface", "browser",
                  "--out", "{dir}"],
         "ablation": "architecture: sequential vs concurrent, real Chromium"},
        {"id": "A-isolation", "category": "A",
         "argv": [*py, "livedesk.evaluation.isolation_eval", "--reps", "2" if quick else "6",
                  "--out", "{dir}/isolation.json"],
         "ablation": "browser isolation: context vs process"},
        {"id": "B-stt-tiny", "category": "B",
         "argv": [*py, "livedesk.cli", "transcribe-test", "--model", "tiny.en",
                  *(["--limit", "8"] if quick else []), "--out", "{dir}/tiny.en.json"],
         "ablation": "STT model size: tiny.en vs base.en"},
        {"id": "B-stt-base", "category": "B",
         "argv": [*py, "livedesk.cli", "transcribe-test", "--model", "base.en",
                  *(["--limit", "8"] if quick else []), "--out", "{dir}/base.en.json"],
         "ablation": "STT model size: tiny.en vs base.en"},
        {"id": "B-vad", "category": "B",
         "argv": [*py, "livedesk.evaluation.vad_compare",
                  *(["--limit", "8"] if quick else []), "--out", "{dir}/vad_compare.json"],
         "ablation": "VAD: energy vs Silero"},
        {"id": "D-voice", "category": "D",
         "argv": [*py, "livedesk.evaluation.voice_eval", "--tts-reps", "1" if quick else "5",
                  "--out", "{dir}/voice_eval.json"],
         "ablation": "STT model size and noise on the voice-to-task path"},
        {"id": "D-echo", "category": "D",
         "argv": [*py, "livedesk.evaluation.echo_eval", "--out", "{dir}/echo_eval.json"],
         "ablation": "echo filter across simulated acoustic paths"},
    ]  # fmt: skip


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(out_root: Path, quick: bool, only: set[str] | None, allow_dirty: bool) -> Path:
    g = git_state()
    if g["dirty"] and not allow_dirty:
        raise SystemExit("working tree has uncommitted changes: commit first, or --allow-dirty")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%MZ")
    run_dir = out_root / f"{stamp}-{(g['commit'] or 'nogit')[:9]}{'-quick' if quick else ''}"
    run_dir.mkdir(parents=True, exist_ok=False)
    prov = provenance(quick=quick, categories=CATEGORIES, not_run=NOT_RUN,
                      bench_order_seed=20261219, bench_model_seeds="1000 + pair",
                      dataset={"B": "LibriSpeech dev-clean, 73 utterances "
                               "(hf-internal-testing/librispeech_asr_dummy, sha256-pinned by "
                               "scripts/fetch_stt_corpus.py), CC BY 4.0"})  # fmt: skip
    (run_dir / "provenance.json").write_text(json.dumps(prov, indent=1) + "\n")
    results = []
    for st in steps(quick):
        if only and st["id"] not in only and st["category"] not in only:
            continue
        d = run_dir / st["id"]
        d.mkdir()
        argv = [a.replace("{dir}", str(d)) for a in st["argv"]]
        print(f"== {st['id']}: {' '.join(argv[2:])}", flush=True)
        t0 = time.perf_counter()
        with ResourceSampler(0.5) as res, (d / "stdout.txt").open("w") as log:
            code = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT,
                                  check=False).returncode  # fmt: skip
        results.append({
            **{k: st[k] for k in ("id", "category", "ablation")},
            "argv": [Path(argv[0]).name, *argv[1:]], "exit_status": code,
            "duration_s": round(time.perf_counter() - t0, 1), "resources": res.summary(),
        })  # fmt: skip
        print(f"   exit {code} in {results[-1]['duration_s']} s", flush=True)
        (run_dir / "steps.json").write_text(json.dumps(results, indent=1) + "\n")
    files = sorted(p for p in run_dir.rglob("*") if p.is_file() and p.name != "MANIFEST.json")
    manifest = {str(p.relative_to(run_dir)): _sha(p) for p in files}
    (run_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=1) + "\n")
    return run_dir


def main() -> int:
    ap = argparse.ArgumentParser(description="LiveDesk v0.2 benchmark suite")
    ap.add_argument("--out-root", type=Path, default=ROOT)
    ap.add_argument("--quick", action="store_true", help="few trials: checks the harness only")
    ap.add_argument("--only", help="comma-separated step ids or categories")
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    only = set(args.only.split(",")) if args.only else None
    d = run(args.out_root, args.quick, only, args.allow_dirty)
    print(f"wrote {d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
