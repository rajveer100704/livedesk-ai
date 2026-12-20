"""Benchmark runner: paired, order-randomised trials of both architectures.

    uv run livedesk bench --trials 30 [--surface synthetic|browser] [--scenario ...]

Each trial is one full session in real (monotonic) time:

* a fresh runtime (same config except ``architecture``);
* the same synthetic voice recording and the same screens;
* the same mock model with the same seed.

It ends when the final instruction's task completes or a deadline passes. Results
are written to ``<out>/<surface>/``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import gc
import logging
import os
import platform
import random
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from livedesk.core.events import Event, EventKind
from livedesk.core.metrics import Stage
from livedesk.evaluation import report
from livedesk.evaluation.metrics import TrialMetrics, compute
from livedesk.evaluation.scenarios import SCENARIOS, Scenario
from livedesk.inference.mock import LatencyProfile
from livedesk.runtime import Runtime, RuntimeConfig

log = logging.getLogger(__name__)
Arch = Literal["sequential", "concurrent"]
PROFILE = LatencyProfile(ttft_s=0.35, per_action_s=0.12, jitter_s=0.05)


def _stop_condition(rt: Runtime, expected_versions: int) -> Any:
    def check() -> str | None:
        v = rt.state.intent.get().committed_version
        if v != expected_versions:
            return None
        if rt.bus.first(EventKind.TASK_COMPLETED, intent_version=v) is None:
            return None
        if rt.execute is not None and rt.execute.outstanding(v):
            return None
        return "task completed"

    return check


async def _inject_modal(surface: Any) -> None:
    if hasattr(surface, "open_modal"):
        await surface.open_modal()
    else:
        from livedesk.sandbox import site

        site.open_modal(surface)


async def run_trial(
    sc: Scenario,
    arch: Arch,
    *,
    surface: Literal["synthetic", "browser"],
    pair: int,
    seed: int,
    profile: LatencyProfile = PROFILE,
    deadline_s: float = 25.0,
) -> TrialMetrics:
    cfg = RuntimeConfig(
        surface=surface,
        architecture=arch,
        voice=sc.voice,
        mock_profile=profile,
        mock_seed=seed,
        approval_timeout_s=5.0,
    )
    rt = Runtime(cfg)
    await rt.build()
    assert rt.coordinator is not None
    rt.stop_when(_stop_condition(rt, sc.utterances))
    loop = asyncio.get_running_loop()
    pending: list[asyncio.Task[None]] = []
    if sc.modal_after_speech_end_event_s is not None:
        ends = 0

        def on_event(ev: Event) -> None:
            nonlocal ends
            if ev.kind is EventKind.SPEECH_ENDED:
                ends += 1
                if ends == sc.utterances:
                    delay = sc.modal_after_speech_end_event_s
                    loop.call_later(
                        delay or 0.0,
                        lambda: pending.append(loop.create_task(_inject_modal(rt.surface))),
                    )

        rt.bus.add_listener(on_event)
    title_ok = False

    async def check_title() -> None:
        nonlocal title_ok
        heads = await rt.surface.query("#title")
        title_ok = bool(heads) and heads[0].label == sc.expected_title

    rt.coordinator.before_cancel("bench-check", check_title)
    t0 = time.perf_counter()
    outcome = await rt.run(max_duration_s=deadline_s)
    wall = time.perf_counter() - t0
    await asyncio.gather(*pending, return_exceptions=True)
    history = getattr(rt.surface, "history", None)
    hits = [r.target_label for r in history if r.kind == "click"] if history is not None else None
    raw = rt.metrics.snapshot()["counters"]
    assert isinstance(raw, dict)
    counters = {str(k): int(v) for k, v in raw.items()}
    return compute(
        scenario=sc.name,
        architecture=arch,
        pair=pair,
        seed=seed,
        events=rt.bus.events(),
        expected_versions=sc.utterances,
        interruption=sc.interruption,
        title_ok=title_ok,
        stop_reason=outcome.stop_reason,
        wall_s=wall,
        counters=counters,
        validation_ns=rt.metrics.latency(Stage.ACTION_VALIDATION).samples_ns,
        execution_ns=rt.metrics.latency(Stage.ACTION_EXECUTION).samples_ns,
        click_hits=hits,
    )


def _host() -> dict[str, Any]:
    cpu = platform.processor() or "unknown CPU"
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {
        "cpu": cpu,
        "cpus": os.cpu_count(),
        "platform": platform.platform(),
        "python": sys.version.split()[0],
    }


async def main(
    *,
    trials: int = 30,
    surface: Literal["synthetic", "browser"] = "synthetic",
    out: str = "benchmarks/results",
    scenarios: Sequence[str] | None = None,
    warmup: int = 2,
    order_seed: int = 20261219,
) -> int:
    names = list(scenarios or SCENARIOS)
    rng = random.Random(order_seed)
    results: list[TrialMetrics] = []
    started = time.perf_counter()
    for name in names:
        sc = SCENARIOS[name]
        for pair in range(-warmup, trials):
            seed = 1000 + pair
            order: list[Arch] = ["sequential", "concurrent"]
            rng.shuffle(order)
            for arch in order:
                gc.collect()
                t = await run_trial(sc, arch, surface=surface, pair=pair, seed=seed)
                status = "ok" if t.success else f"FAIL ({t.failure})"
                first = t.speech_end_to_first_action_ms
                print(
                    f"{name:<18} pair {pair:>3} {arch:<10} {status:<6} first-action "
                    f"{first if first is None else round(first)} ms, wall {t.wall_s:.1f} s",
                    flush=True,
                )
                if pair >= 0:
                    results.append(t)
    meta = {
        "generated_utc": dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "surface": surface,
        "surface_note": (
            "Real headless Chromium (Playwright): real screenshots, DOM hit-tests and "
            "input events on the local sandbox pages."
            if surface == "browser"
            else "In-process synthetic GUI: real rendering, fingerprinting and JPEG encoding; "
            "no added capture or actuation delay."
        ),
        "trials": trials,
        "warmup": warmup,
        "order_seed": order_seed,
        "model": "mock (DeterministicMockModel + RuleBasedPlanner)",
        "model_profile": {
            "ttft_s": PROFILE.ttft_s,
            "per_action_s": PROFILE.per_action_s,
            "jitter_s": PROFILE.jitter_s,
        },
        "audio": "synthetic waveforms → EnergyVAD → ScriptedSTT (final latency 150 ms)",
        "host": _host(),
        "wall_time_s": time.perf_counter() - started,
        "scenario_descriptions": {n: SCENARIOS[n].description for n in names},
    }
    out_dir = Path(out) / surface
    report.build(results, meta, out_dir)
    print(f"wrote {out_dir / 'comparison.json'} and {out_dir / 'REPORT.md'}")
    return 0
