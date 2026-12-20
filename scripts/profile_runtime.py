"""Phase 7 profiling: event-loop lag, hot spots and per-stage costs of the real runtime.

    uv run python scripts/profile_runtime.py [--surface synthetic|browser] [--trials 10]

For each trial of the given scenarios it runs the full concurrent runtime (the same
code path as the benchmark), with:

* an event-loop lag probe: a task that sleeps 10 ms and records the overshoot. The
  overshoot is how long ready callbacks were delayed, i.e. loop blocking;
* cProfile over the whole run. On this Python 3.12 setup it was verified to also
  record calls made in ``asyncio.to_thread`` worker threads, so ``tottime`` mixes
  event-loop and worker-thread CPU. The lag probe, not the profile, is the measure
  of event-loop blocking;
* the runtime's own stage metrics (capture, validation, execution).

It then micro-benchmarks the per-frame costs (fingerprint, region fingerprint,
change detection, JPEG encode for the model) on a frame of the same surface. It
prints JSON. Nothing here is estimated: every number is measured in this run.
"""

from __future__ import annotations

import argparse
import asyncio
import cProfile
import io
import json
import pstats
import statistics
import time
from typing import Any

from livedesk.core.metrics import Stage
from livedesk.evaluation.bench import run_trial
from livedesk.evaluation.scenarios import SCENARIOS
from livedesk.perception.encode import encode_image
from livedesk.perception.fingerprint import changed_tiles, fingerprint
from livedesk.runtime import Runtime


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return s[max(0, min(len(s) - 1, round(p / 100 * len(s)) - 1))]


def summary(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    return {
        "n": len(values),
        "p50": round(pct(values, 50), 3),
        "p95": round(pct(values, 95), 3),
        "p99": round(pct(values, 99), 3),
        "max": round(max(values), 3),
        "mean": round(statistics.fmean(values), 3),
    }


async def lag_probe(out: list[float], period_s: float = 0.01) -> None:
    while True:
        t = time.perf_counter()
        await asyncio.sleep(period_s)
        out.append((time.perf_counter() - t - period_s) * 1000)


def microbench(image: Any, repeat: int = 30) -> dict[str, Any]:
    def timed(fn: Any) -> dict[str, float]:
        xs = []
        for _ in range(repeat):
            t = time.perf_counter()
            fn()
            xs.append((time.perf_counter() - t) * 1000)
        return summary(xs)

    fp = fingerprint(image, 16)
    fp2 = fingerprint(image, 16)
    return {
        "image_size": list(image.size),
        "fingerprint_ms": timed(lambda: fingerprint(image, 16)),
        "changed_tiles_ms": timed(lambda: changed_tiles(fp, fp2)),
        "encode_jpeg_1280_ms": timed(lambda: encode_image(image, max_side=1280)),
        "encoded_bytes": len(encode_image(image, max_side=1280).data),
    }


async def main(surface: str, trials: int, scenarios: list[str]) -> dict[str, Any]:
    lags: list[float] = []
    stage: dict[str, list[float]] = {"observe.capture": [], "action.validation": [],
                                     "action.execution": []}  # fmt: skip
    frames: list[int] = []
    requests: list[int] = []
    sample_image: list[Any] = []
    orig_run = Runtime.run

    async def run_with_hooks(self: Runtime, **kw: Any) -> Any:
        out = await orig_run(self, **kw)
        for name in stage:
            stage[name] += [v / 1e6 for v in self.metrics.latency(name).samples_ns]
        snap = self.metrics.snapshot()["counters"]
        assert isinstance(snap, dict)
        frames.append(int(snap.get("observe.frames.received", 0)))
        requests.append(int(snap.get("inference.requests", 0)))
        latest = self.buffer.peek_latest()
        if latest is not None and not sample_image:
            sample_image.append(latest.image.image)
        return out

    Runtime.run = run_with_hooks  # type: ignore[method-assign]
    probe = asyncio.create_task(lag_probe(lags))
    prof = cProfile.Profile()
    t0 = time.perf_counter()
    prof.enable()
    try:
        for name in scenarios:
            for i in range(trials):
                await run_trial(SCENARIOS[name], "concurrent", surface=surface,  # type: ignore[arg-type]
                                pair=i, seed=2000 + i)  # fmt: skip
    finally:
        prof.disable()
        probe.cancel()
        Runtime.run = orig_run  # type: ignore[method-assign]
    wall = time.perf_counter() - t0
    buf = io.StringIO()
    st = pstats.Stats(prof, stream=buf).sort_stats("tottime")
    st.print_stats(15)
    top = [line for line in buf.getvalue().splitlines() if line.strip()][-16:]
    return {
        "surface": surface,
        "scenarios": scenarios,
        "trials_per_scenario": trials,
        "wall_s": round(wall, 1),
        "event_loop_lag_ms": summary(lags),
        "lag_over_20ms": sum(1 for x in lags if x > 20),
        "stages_ms": {k: summary(v) for k, v in stage.items()},
        "frames_captured_per_trial": summary([float(f) for f in frames]),
        "model_requests_per_trial": summary([float(r) for r in requests]),
        "microbench": microbench(sample_image[0]) if sample_image else None,
        "top_tottime": top,
        "note": f"{Stage.OBSERVE_CAPTURE} includes the adapter grab only (C15)",
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--surface", choices=["synthetic", "browser"], default="synthetic")
    ap.add_argument("--trials", type=int, default=10)
    ap.add_argument("--scenario", action="append")
    a = ap.parse_args()
    result = asyncio.run(main(a.surface, a.trials, a.scenario or ["multi_step_search",
                                                                  "stale_modal"]))  # fmt: skip
    print(json.dumps(result, indent=2))
