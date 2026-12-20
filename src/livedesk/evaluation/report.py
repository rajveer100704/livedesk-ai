"""Aggregate trials into comparison.json and REPORT.md (actual measured values only)."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from livedesk.evaluation.metrics import DEFINITIONS, TrialMetrics

LATENCIES = (
    "speech_end_to_first_action_ms",
    "frame_to_first_action_ms",
    "task_completion_ms",
    "interruption_recovery_ms",
    "ttft_ms",
    "model_completion_ms",
)
POOLED = ("validation_ms", "execution_ms")


def percentile(values: Sequence[float], pct: float) -> float:
    """Nearest-rank percentile (the same rule as core.metrics)."""
    s = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(s)))
    return s[min(rank, len(s)) - 1]


def stats(values: Sequence[float]) -> dict[str, float | int | None]:
    v = [x for x in values if x is not None]
    if not v:
        return {"n": 0, "p50": None, "p90": None, "p95": None, "p99": None, "mean": None,
                "min": None, "max": None}  # fmt: skip
    return {
        "n": len(v),
        "p50": round(percentile(v, 50), 2),
        "p90": round(percentile(v, 90), 2),
        "p95": round(percentile(v, 95), 2),
        "p99": round(percentile(v, 99), 2),  # nearest rank: with n < 100 this is the max
        "mean": round(sum(v) / len(v), 2),
        "min": round(min(v), 2),
        "max": round(max(v), 2),
    }


def summarize(trials: Sequence[TrialMetrics]) -> dict[str, Any]:
    n = len(trials)
    ok = [t for t in trials if t.success]
    out: dict[str, Any] = {
        "trials": n,
        "success_rate": round(len(ok) / n, 4) if n else None,
        "failures": sorted({t.failure for t in trials if t.failure}),
    }
    for name in LATENCIES:
        # latencies over successful trials only (a failed trial has no defined end event)
        out[name] = stats([getattr(t, name) for t in ok if getattr(t, name) is not None])
    for name in POOLED:
        out[name] = stats([x for t in trials for x in getattr(t, name)])
    acts = sum(t.actions_executed for t in trials)
    inc = [t.incorrect_actions for t in trials if t.incorrect_actions is not None]
    props = sum(t.proposals for t in trials)
    out.update(
        actions_executed_per_task=round(acts / n, 3) if n else None,
        incorrect_action_rate=(
            round(sum(inc) / acts, 4) if inc and acts else (0.0 if inc else None)
        ),
        incorrect_actions_total=sum(inc) if inc else None,
        stale_rejection_rate=round(sum(t.stale_rejections for t in trials) / props, 4)
        if props else None,
        stale_rejections_total=sum(t.stale_rejections for t in trials),
        proposals_per_task=round(props / n, 3) if n else None,
        model_requests_per_task=round(sum(t.model_requests for t in trials) / n, 3) if n else None,
        inference_cancelled_total=sum(t.inference_cancelled for t in trials),
        tokens_per_task={
            "input": round(sum(t.input_tokens for t in trials) / n, 1) if n else None,
            "output": round(sum(t.output_tokens for t in trials) / n, 1) if n else None,
        },
        est_cost_usd_per_task=round(sum(t.est_cost_usd for t in trials) / n, 5) if n else None,
        frames_per_task={
            k: round(sum(getattr(t, f"frames_{k}") for t in trials) / n, 1) if n else None
            for k in ("received", "consumed", "dropped")
        },
    )  # fmt: skip
    obs = [t.obsolete_actions_after_correction for t in trials]
    if any(o is not None for o in obs):
        out["obsolete_actions_after_correction"] = stats([float(o) for o in obs if o is not None])
    return out


def paired(base: Sequence[TrialMetrics], conc: Sequence[TrialMetrics], metric: str) -> Any:
    b = {t.pair: getattr(t, metric) for t in base if t.success}
    c = {t.pair: getattr(t, metric) for t in conc if t.success}
    pairs = sorted(p for p in b.keys() & c.keys() if b[p] is not None and c[p] is not None)
    if not pairs:
        return None
    diffs = [b[p] - c[p] for p in pairs]
    return {
        "pairs": len(pairs),
        "baseline_minus_concurrent_ms": stats(diffs),
        "concurrent_faster_in": sum(1 for d in diffs if d > 0),
    }


def build(trials: Sequence[TrialMetrics], meta: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    scenarios = sorted({t.scenario for t in trials}, key=[t.scenario for t in trials].index)
    comparison: dict[str, Any] = {"meta": meta, "definitions": DEFINITIONS, "scenarios": {}}
    for sc in scenarios:
        base = [t for t in trials if t.scenario == sc and t.architecture == "sequential"]
        conc = [t for t in trials if t.scenario == sc and t.architecture == "concurrent"]
        comparison["scenarios"][sc] = {
            "sequential": summarize(base),
            "concurrent": summarize(conc),
            "paired": {
                m: paired(base, conc, m)
                for m in (
                    "speech_end_to_first_action_ms",
                    "task_completion_ms",
                    "interruption_recovery_ms",
                )
            },
        }
    (out_dir / "comparison.json").write_text(json.dumps(comparison, indent=2) + "\n")
    with (out_dir / "trials.jsonl").open("w") as f:
        for t in trials:
            f.write(json.dumps(asdict(t)) + "\n")
    (out_dir / "REPORT.md").write_text(markdown(comparison))
    return comparison


def _fmt(s: dict[str, Any] | None) -> str:
    if not s or not s.get("n"):
        return "n/a"
    return f"{s['p50']:.0f} / {s['p90']:.0f} / {s['p95']:.0f}"


def markdown(c: dict[str, Any]) -> str:
    m = c["meta"]
    lines = [
        f"# Benchmark report: sequential baseline vs concurrent ({m['surface']} surface)",
        "",
        f"Generated {m['generated_utc']} by `livedesk bench`. **All numbers below were "
        "measured in this run.** Raw per-trial data: `trials.jsonl`; aggregates: "
        "`comparison.json`.",
        "",
        "> **Model: the deterministic MOCK model** (no network, no real LLM). Its latency is "
        f"simulated: TTFT {m['model_profile']['ttft_s'] * 1000:.0f} ms, "
        f"{m['model_profile']['per_action_s'] * 1000:.0f} ms per action line, "
        f"±{m['model_profile']['jitter_s'] * 1000:.0f} ms uniform jitter, seeded identically "
        "for both arms of each pair. Token counts are the mock's fixed synthetic values "
        "(1200 input per request, 20 output per action line), so token and cost figures "
        "measure *request count*, not real usage. Audio is **synthetic** (scripted "
        "waveforms through the real VAD, with a scripted STT), not a microphone. These "
        "results measure the architecture with the model held constant. They are not "
        "real-model latency.",
        "",
        "## Setup",
        "",
        f"* Host: {m['host']['cpu']} ({m['host']['cpus']} CPUs), {m['host']['platform']}, "
        f"Python {m['host']['python']}",
        f"* Surface: `{m['surface']}`. {m['surface_note']}",
        f"* Trials: {m['trials']} measured pairs per scenario, after {m['warmup']} warm-up "
        "pair(s) that are discarded. Within each pair the two architectures run in a "
        f"random order (seed {m['order_seed']}); the pair shares one model seed.",
        "* Percentiles use the nearest-rank method. Latency statistics cover successful "
        "trials only. Rates cover all trials.",
        f"* Total benchmark wall time: {m['wall_time_s']:.0f} s.",
        "",
        "## Results (P50 / P90 / P95 in ms)",
        "",
    ]
    for sc, d in c["scenarios"].items():
        b, k = d["sequential"], d["concurrent"]
        lines += [
            f"### `{sc}`: {m['scenario_descriptions'][sc]}",
            "",
            "| Metric | Sequential baseline | Concurrent |",
            "|---|---|---|",
            f"| Task success rate | {b['success_rate']:.0%} ({b['trials']} trials) | "
            f"{k['success_rate']:.0%} ({k['trials']} trials) |",
        ]
        for name in LATENCIES + POOLED:
            if b[name]["n"] or k[name]["n"]:
                lines.append(f"| {name} | {_fmt(b[name])} | {_fmt(k[name])} |")
        rows = [
            ("actions executed per task", "actions_executed_per_task"),
            ("incorrect action rate", "incorrect_action_rate"),
            ("stale-action rejection rate (of proposals)", "stale_rejection_rate"),
            ("model requests per task", "model_requests_per_task"),
            ("inference requests cancelled (total)", "inference_cancelled_total"),
            ("est. model cost per task, USD (illustrative, mock tokens)", "est_cost_usd_per_task"),
        ]  # fmt: skip
        for label, key in rows:
            lines.append(f"| {label} | {b[key]} | {k[key]} |")
        if "obsolete_actions_after_correction" in b:
            ob, ok_ = b["obsolete_actions_after_correction"], k["obsolete_actions_after_correction"]
            lines.append(
                f"| obsolete actions after correction (mean / max) | {ob['mean']} / {ob['max']} "
                f"| {ok_['mean']} / {ok_['max']} |"
            )
        fb, fk = b["frames_per_task"], k["frames_per_task"]
        lines.append(
            f"| frames received / consumed / dropped per task | {fb['received']} / "
            f"{fb['consumed']} / {fb['dropped']} | {fk['received']} / {fk['consumed']} / "
            f"{fk['dropped']} |"
        )
        lines.append(
            f"| tokens per task in / out (mock) | {b['tokens_per_task']['input']} / "
            f"{b['tokens_per_task']['output']} | {k['tokens_per_task']['input']} / "
            f"{k['tokens_per_task']['output']} |"
        )
        for arm, s in (("sequential", b), ("concurrent", k)):
            if s["failures"]:
                lines.append(f"\nFailures ({arm}): " + "; ".join(s["failures"]))
        p = d["paired"]["speech_end_to_first_action_ms"]
        if p:
            diff = p["baseline_minus_concurrent_ms"]
            lines += [
                "",
                f"Paired speech-end → first-action difference (baseline − concurrent) over "
                f"{p['pairs']} pairs: median {diff['p50']:.0f} ms, P90 {diff['p90']:.0f} ms. "
                f"Concurrent was faster in {p['concurrent_faster_in']}/{p['pairs']} pairs.",
            ]
        lines.append("")
    lines += ["## Metric definitions (start → end events)", ""]
    lines += [f"* **{k}**: {v}" for k, v in c["definitions"].items()]
    lines += [
        "",
        "## Configuration",
        "",
        "```json",
        json.dumps({k: v for k, v in m.items() if k != "scenario_descriptions"}, indent=2),
        "```",
        "",
    ]
    return "\n".join(lines)
