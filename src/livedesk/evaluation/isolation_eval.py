"""Ablation: browser isolation per session, "context" versus "process" (D-037, D-040).

Run: ``uv run python -m livedesk.evaluation.isolation_eval --out FILE``. Real
headless Chromium (needs the ``browser`` extra).

For each mode, ``reps`` times:
* start a fresh manager;
* open ``sessions`` sessions for different users, one after another;
* measure each session's time to ready (page loaded) and its first screenshot;
* record the memory of the whole process tree with every session open;
* close everything.

Memory is reported two ways:
* summed RSS, which counts pages shared between Chromium's processes once per
  process and so overstates;
* PSS, which splits shared pages between their users: the better estimate of the
  real cost.

Modes alternate run by run, so drift on this machine affects both equally.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import time
from pathlib import Path
from typing import Any, cast

from livedesk.adapters.browser_sessions import BrowserSessionManager, SessionLimits
from livedesk.core.clock import MonotonicClock
from livedesk.evaluation.provenance import provenance
from livedesk.evaluation.report import stats
from livedesk.evaluation.resources import tree_pss_bytes, tree_usage


async def one_run(mode: str, sessions: int) -> dict[str, Any]:
    gc.collect()
    _, rss0, procs0 = tree_usage()
    pss0 = tree_pss_bytes() or 0
    mgr = BrowserSessionManager(MonotonicClock(), SessionLimits(max_sessions=sessions),
                                isolation=mode)  # type: ignore[arg-type]  # fmt: skip
    ready_ms, first_frame_ms = [], []
    try:
        for i in range(sessions):
            t0 = time.perf_counter()
            s = await mgr.create(f"user{i}")
            ready_ms.append((time.perf_counter() - t0) * 1e3)
            t1 = time.perf_counter()
            await cast(Any, s.surface).capture()
            first_frame_ms.append((time.perf_counter() - t1) * 1e3)
        await asyncio.sleep(0.5)  # let renderers settle
        _, rss, procs = tree_usage()
        pss = tree_pss_bytes() or 0
    finally:
        await mgr.shutdown()
    return {
        "mode": mode,
        "ready_ms": [round(x, 2) for x in ready_ms],
        "first_frame_ms": [round(x, 2) for x in first_frame_ms],
        "rss_mb_with_all_open": round(rss / 2**20, 1),
        "rss_mb_added": round((rss - rss0) / 2**20, 1),
        "pss_mb_added": round((pss - pss0) / 2**20, 1),
        "processes_added": procs - procs0,
        "launches": mgr.launches,
    }


async def evaluate(reps: int, sessions: int) -> dict[str, Any]:
    runs = []
    for rep in range(reps):
        order = ["context", "process"] if rep % 2 == 0 else ["process", "context"]
        for mode in order:
            r = await one_run(mode, sessions)
            r["rep"] = rep
            runs.append(r)
            print(f"rep {rep} {mode:<7} +{r['rss_mb_added']} MB, ready {r['ready_ms']}",
                  flush=True)  # fmt: skip
    summary = {}
    for mode in ("context", "process"):
        rs = [r for r in runs if r["mode"] == mode]
        summary[mode] = {
            "runs": len(rs),
            "sessions_per_run": sessions,
            "ready_ms_first_session": stats([r["ready_ms"][0] for r in rs]),
            "ready_ms_later_sessions": stats([x for r in rs for x in r["ready_ms"][1:]]),
            "first_frame_ms": stats([x for r in rs for x in r["first_frame_ms"]]),
            "rss_mb_added": stats([r["rss_mb_added"] for r in rs]),
            "pss_mb_added": stats([r["pss_mb_added"] for r in rs]),
            "processes_added": stats([r["processes_added"] for r in rs]),
        }
    return {
        "category": "A: deterministic (real Chromium, local sandbox pages; no network)",
        "ablation": "browser isolation per session: context vs process",
        "provenance": provenance(reps=reps, sessions=sessions, order="alternating by rep"),
        "runs": runs,
        "summary": summary,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="browser isolation ablation")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--reps", type=int, default=6)
    ap.add_argument("--sessions", type=int, default=3)
    args = ap.parse_args()
    res = asyncio.run(evaluate(args.reps, args.sessions))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps(res["summary"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
