"""Summarise a v0.2 benchmark run: headline numbers, each traceable to its raw file.

    uv run python -m livedesk.evaluation.summary benchmarks/results/v0.2/runs/<run>

Writes ``SUMMARY.json`` and ``REPORT.md`` into the run directory.

* **Traceability:** every number in them carries a ``source`` of the form
  ``<file>#<key|key|...>`` (``|``, because keys contain dots and slashes).
  ``tests/unit/test_benchmark_claims.py`` re-reads each source, checks the value,
  and recomputes the summaries from the raw trials.
* **STT P99:** the STT corpus summary has no P99, so it is computed here from the
  per-clip latencies by nearest rank.
* **Cost:** no cost per task is reported: no paid provider was used. The mock
  planner's token counts are simulated and stay in the raw files only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from livedesk.evaluation.report import stats

Q = ("n", "p50", "p90", "p95", "p99", "mean", "min", "max")


def get(run: Path, source: str) -> Any:
    file, _, path = source.partition("#")
    node: Any = json.loads((run / file).read_text())
    for key in path.split("|") if path else ():
        node = node[int(key)] if isinstance(node, list) else node[key]
    return node


class Summary:
    def __init__(self, run: Path) -> None:
        self.run = run
        self.items: list[dict[str, Any]] = []

    def add(self, category: str, group: str, metric: str, source: str, unit: str = "",
            note: str = "") -> None:  # fmt: skip
        value = get(self.run, source)
        if isinstance(value, dict):
            value = {k: value[k] for k in Q if k in value}
        self.items.append({"category": category, "group": group, "metric": metric,
                           "value": value, "unit": unit, "source": source,
                           **({"note": note} if note else {})})  # fmt: skip


def _e2e(s: Summary, step: str, surface: str) -> None:
    file = f"{step}/{surface}/comparison.json"
    comp = get(s.run, file)
    for sc, d in comp["scenarios"].items():
        for arch in ("sequential", "concurrent"):
            g = f"{surface} / {sc} / {arch}"
            base = f"{file}#scenarios|{sc}|{arch}"
            s.add("A", g, "task success rate", f"{base}|success_rate", "fraction")
            for m in ("speech_end_to_first_action_ms", "task_completion_ms", "ttft_ms"):
                if d[arch][m]["n"]:
                    s.add("A", g, m, f"{base}|{m}", "ms")
            if d[arch]["interruption_recovery_ms"]["n"]:
                s.add("A", g, "barge-in: correction to first new action",
                      f"{base}|interruption_recovery_ms", "ms")  # fmt: skip
            act = "action execution (browser action latency)" if surface == "browser" else (
                "action execution")  # fmt: skip
            s.add("A", g, act, f"{base}|execution_ms", "ms")
            s.add("A", g, "incorrect action rate", f"{base}|incorrect_action_rate", "fraction",
                  "synthetic surface only (needs the surface's hit record)"
                  if surface == "browser" else "")  # fmt: skip
            s.add("A", g, "stale actions rejected", f"{base}|stale_rejections_total", "count")
            s.add("A", g, "inference requests cancelled", f"{base}|inference_cancelled_total",
                  "count")  # fmt: skip
            s.add("A", g, "frames dropped per task (superseded)",
                  f"{base}|frames_per_task|dropped", "frames")  # fmt: skip
        if d["paired"]["speech_end_to_first_action_ms"]:
            s.add("A", f"{surface} / {sc} / ablation", "sequential minus concurrent: "
                  "speech end to first action",
                  f"{file}#scenarios|{sc}|paired|speech_end_to_first_action_ms|"
                  "baseline_minus_concurrent_ms", "ms")  # fmt: skip


def build(run: Path) -> dict[str, Any]:
    s = Summary(run)
    steps = {st["id"]: st for st in json.loads((run / "steps.json").read_text())}
    ok = {k for k, st in steps.items() if st["exit_status"] == 0}
    if "A-e2e-synthetic" in ok:
        _e2e(s, "A-e2e-synthetic", "synthetic")
    if "A-e2e-browser" in ok:
        _e2e(s, "A-e2e-browser", "browser")
    if "A-isolation" in ok:
        f = "A-isolation/isolation.json#summary"
        for mode in ("context", "process"):
            g = f"browser isolation / {mode}"
            s.add("A", g, "memory added for all sessions (PSS)", f"{f}|{mode}|pss_mb_added", "MB")
            s.add("A", g, "memory added for all sessions (summed RSS, overstates)",
                  f"{f}|{mode}|rss_mb_added", "MB")  # fmt: skip
            s.add("A", g, "first session ready", f"{f}|{mode}|ready_ms_first_session", "ms")
            s.add("A", g, "later sessions ready", f"{f}|{mode}|ready_ms_later_sessions", "ms")
            s.add("A", g, "first screenshot", f"{f}|{mode}|first_frame_ms", "ms")
    for step, model in (("B-stt-tiny", "tiny.en"), ("B-stt-base", "base.en")):
        if step not in ok:
            continue
        f = f"{step}/{model}.json"
        g = f"STT {model} on LibriSpeech dev-clean (73 clips)"
        s.add("B", g, "WER", f"{f}#summary|wer", "fraction")
        s.add("B", g, "real-time factor", f"{f}#summary|rtf", "x")
        lat = [t["latency_ms"] for t in get(run, f"{f}#trials")]
        s.items.append({"category": "B", "group": g, "metric": "latency per clip (whole clip)",
                        "value": {k: v for k, v in stats(lat).items() if k in Q}, "unit": "ms",
                        "source": f"{f}#trials[*].latency_ms",
                        "note": "computed here from the per-clip latencies"})  # fmt: skip
    if "B-vad" in ok:
        f = "B-vad/vad_compare.json"
        for cond in ("clean", "snr10", "snr5"):
            for vad in ("energy", "silero"):
                g = f"VAD {vad} / LibriSpeech {cond}"
                base = f"{f}#speech|{cond}|{vad}"
                s.add("B", g, "false starts in noise-only lead-in", f"{base}|false_start_in_lead")
                s.add("B", g, "utterances detected", f"{base}|detected", "of 73")
                s.add("B", g, "segments per utterance", f"{base}|segments_per_clip_mean")
                s.add("B", g, "VAD CPU per audio second", f"{base}|cpu_ms_per_audio_s", "ms")
        for sig in get(run, f"{f}#nonspeech_false_starts"):
            for vad in ("energy", "silero"):
                s.add("A", f"VAD {vad} / synthetic non-speech", f"false starts: {sig}",
                      f"{f}#nonspeech_false_starts|{sig}|{vad}", "count")  # fmt: skip
    if "D-voice" in ok:
        f = "D-voice/voice_eval.json"
        for m in ("first_audio_ms", "rtf", "cancel_to_silence_ms"):
            s.add("D", "Piper TTS (en_US-ljspeech-medium)", m, f"{f}#tts|summary|{m}",
                  "x" if m == "rtf" else "ms")  # fmt: skip
        for key in get(run, f"{f}#voice_to_task|summary"):
            g = f"voice to task / {key}"
            base = f"{f}#voice_to_task|summary|{key}"
            for m, unit in (("wer", "fraction"), ("intent_accuracy", "fraction"),
                            ("task_success", "fraction"), ("stt_ms", "ms"),
                            ("speech_to_done_ms", "ms")):  # fmt: skip
                s.add("D", g, m, f"{base}|{m}", unit)
    if "D-echo" in ok:
        f = "D-echo/echo_eval.json"
        for path in get(run, f"{f}#summary"):
            for m in ("caught", "rejected_by_stt", "leaked", "leaked_would_commit"):
                s.add("D", f"echo filter / {path}", m, f"{f}#summary|{path}|{m}", "of 11")
        s.add("D", "echo filter", "false rejections of user replies",
              f"{f}#false_rejections|pairs_rejected", "of 242 pairs")  # fmt: skip
    prov = json.loads((run / "provenance.json").read_text())
    return {
        "run": run.name,
        "commit": prov["git"]["commit"],
        "dirty": prov["git"]["dirty"],
        "timestamp_utc": prov["timestamp_utc"],
        "machine": prov["machine"],
        "categories": prov["categories"],
        "not_run": prov["not_run"],
        "steps_note": "resources.cpu_* in steps.json omit exited children's CPU (sampler "
        "defect fixed after this run when the run predates it); rss_mb_peak is valid",
        "steps": {
            k: {
                "exit_status": v["exit_status"],
                "duration_s": v["duration_s"],
                "resources": v["resources"],
            }
            for k, v in steps.items()
        },
        "cost_per_task": "not reported: no paid provider was used (mock planner)",
        "headlines": s.items,
    }


def _fmt(v: Any) -> str:
    if isinstance(v, dict):
        if not v.get("n"):
            return "n = 0"
        return (f"{v['p50']:g} / {v['p90']:g} / {v['p95']:g} / {v['p99']:g} "
                f"(n = {v['n']})")  # fmt: skip
    return "—" if v is None else f"{v:g}" if isinstance(v, float) else str(v)


def markdown(summary: dict[str, Any]) -> str:
    lines = [
        f"# Benchmark run {summary['run']}",
        "",
        f"Commit `{summary['commit']}` (dirty: {summary['dirty']}), "
        f"{summary['timestamp_utc']}. Machine: {summary['machine']['cpu']}, "
        f"{summary['machine']['logical_cpus']} logical CPUs, "
        f"{summary['machine']['memory_gb']} GB, WSL2: {summary['machine']['wsl2']}, CPU only.",
        "",
        "Latencies are P50 / P90 / P95 / P99 (nearest rank; with n < 100, P99 is the "
        "maximum). Every value links to its raw source in `SUMMARY.json`.",
        "",
        "## Categories",
        "",
    ]
    for c, desc in summary["categories"].items():
        nr = summary["not_run"].get(c)
        lines.append(f"* **{c}**: {desc}. " + (f"**Not run: {nr['status']}** ({nr['reason']})."
                                                 if nr else "Run."))  # fmt: skip
    lines += ["", f"Cost per task: {summary['cost_per_task']}.", ""]
    group = None
    for h in summary["headlines"]:
        g = f"{h['category']}: {h['group']}"
        if g != group:
            lines += ["", f"### {g}", "", "| Metric | Value | Unit |", "|---|---|---|"]
            group = g
        note = f" ({h['note']})" if h.get("note") else ""
        lines.append(f"| {h['metric']}{note} | {_fmt(h['value'])} | {h['unit']} |")
    lines += ["", "## Steps", "",
              "Step CPU is not reported: before the sampler fix of 2026-12-20 it omitted "
              "the CPU of exited child processes, so `steps.json` under-reads CPU for "
              "subprocess steps. Peak memory was sampled while each step ran and is valid. "
              "In-process CPU figures (D-voice `resources`) are unaffected.", "",
              "| Step | Exit | Duration (s) | Peak memory (MB, summed RSS of the tree) |",
              "|---|---|---|---|"]  # fmt: skip
    for k, v in summary["steps"].items():
        r = v["resources"]
        lines.append(f"| {k} | {v['exit_status']} | {v['duration_s']} | "
                     f"{r.get('rss_mb_peak', '—')} |")  # fmt: skip
    return "\n".join(lines) + "\n"


def main() -> int:
    run = Path(sys.argv[1])
    summary = build(run)
    (run / "SUMMARY.json").write_text(json.dumps(summary, indent=1) + "\n")
    (run / "REPORT.md").write_text(markdown(summary))
    print(f"wrote {run / 'SUMMARY.json'} ({len(summary['headlines'])} headline values) and "
          f"{run / 'REPORT.md'}")  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
