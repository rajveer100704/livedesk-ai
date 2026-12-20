# Phase 7: profiling and measurement-driven optimisation

Every number here was measured on the development machine: AMD Ryzen 5 7530U,
4 vCPUs, WSL2 Ubuntu 24.04, Python 3.12.3. The raw outputs are in
`benchmarks/results/profile/*.json`. To reproduce:

```bash
uv run python scripts/profile_runtime.py --surface synthetic --trials 10
uv run python scripts/profile_runtime.py --surface browser   --trials 10   # needs scripts/setup_browser.sh
```

Each run executes the **concurrent runtime** (the same code path as the benchmark)
for 10 trials each of `multi_step_search` and `stale_modal`, with the mock model.
It measures:

* **event-loop lag:** a probe task sleeps 10 ms and records the overshoot, which is
  how long ready callbacks waited. This is the authoritative measure of loop
  blocking;
* **cProfile.** On this setup it also attributes calls made in `to_thread`
  workers; this was verified with a minimal test. Its `tottime` is therefore CPU,
  not necessarily loop time;
* the runtime's own stage metrics, and micro-benchmarks of per-frame costs.

## Results

| Measure | Synthetic surface | Real Chromium (before → after the decode fix) |
|---|---|---|
| Event-loop lag P50 / P99 / max | 0.71 / 3.2 / 9.0 ms | 0.66 / 7.5 / 70.4 ms → 0.68 / 2.8 / 14.2 ms |
| Probe samples delayed > 20 ms | 0 of 8 476 | 3 of 11 352 → 0 of 11 351 |
| Screen capture (grab only) P50 / P95 | 4.8 / 6.4 ms | 61.9 / 88.6 ms → 61.3 / 84.7 ms |
| Action validation P50 / P95 | 0.20 / 0.42 ms | 5.6 / 12.6 ms (live CDP hit-test) |
| Action execution P50 / P95 | 0.8 / 1.6 ms | 9.1 / 90.8 ms (P95 = page loads after Enter) |
| Frames captured per trial (median) | 29 | 20 |
| Fingerprint, 1280×720 (thread) | 2.7 ms | 2.5 ms |
| Change detection (tile diff) | 0.04 ms | 0.04 ms |
| JPEG encode for the model, 1280 px | 3.6 ms (34 KB) | 3.3 ms (36 KB) |
| Loop thread idle (time in `epoll`) | 81 of 92 s | 109 of 124 s |

## Findings against the spec's checklist

| Suspect | Measured | Action |
|---|---|---|
| Event-loop blocking | Chromium: 3 stalls > 20 ms, P99 7.5 ms. The largest own-CPU items were JPEG decode (≈3.2 ms per capture) and a redundant `convert("RGB")` copy (≈2.3 ms), both on the loop | **Fixed:** decode moved to `asyncio.to_thread`, and the copy is skipped when the image is already RGB. Re-measured: P99 2.8 ms, max 14 ms, 0 stalls |
| Excessive frame encoding | Encoding happens only for frames sent to the model (2–4 per trial): 3.3–3.6 ms each | None needed |
| Repeated model calls | Unchanged-screen suppression works (TEST 5). The benchmark exposed C15 (a replan from a pre-action frame, adding ~0.7 s and 3 wasted proposals in ~20% of search trials) | **Fixed** (C15) before the benchmark. Final runs, model requests per task, concurrent vs baseline: synthetic 2/2, 2/2, 4/4 (single, multi-step, stale modal); Chromium 2/2, 2/2, 4.0/3.9. Under interruption, 3.0 vs 5.0 (synthetic) and 3.0 vs 4.83 (Chromium) |
| Queue contention | The executor queue holds at most one plan (≤ 3 actions). Validation is 0.2 ms synthetic / 5.6 ms browser | None needed |
| Slow action validation | Browser validation is dominated by the live hit-test round trip to Chromium (P50 5.6 ms), which is the safety check itself | Kept: it is the occlusion guarantee |
| Network bottlenecks | None: the mock model is local, and the sandbox is served in-process by request interception | Real-model network latency is unmeasured (no credentials) |
| Redundant observations | 20–29 captures per trial, of which 2–4 reach the model. The rest serve change detection and the ≤ 0.6 s fresh view each action is validated against. CPU: ≈5 ms per frame synthetic; on Chromium the 62 ms grab is mostly waiting on the browser | Kept: the adaptive interval already backs off to 2 FPS when stable. Lowering it trades staleness detection for CPU |

## Other measurement-driven fixes in Phases 6–7

* **C14:** the synthetic audio source drifted about 220 ms behind its own
  timestamps per utterance, because relative `sleep(20 ms)` overshoots accumulate.
  It is now paced to absolute deadlines. This shortened the measured speech-end →
  first-action time by about that amount in **both** arms.
* **C15:** frames were stamped with the time *after* fingerprinting, and inference
  accepted a frame whose capture started before the last action finished. It is now
  stamped when the grab returns, and the gate uses the capture start.
* The `inference.requests` counter was never incremented by the concurrent
  inference loop (found when the profile reported 0 requests). Fixed and tested.
* **C19:** the sequential baseline had no capture timeout. A Chromium screenshot
  that stalled across a page load hung it until the trial deadline. This failed
  28 of 90 multi-step browser baseline trials in the first full run, so that run
  was invalid as a comparison. The baseline now has the observer's 2 s bound.
* **C20:** found by tracing why concurrent interruption recovery was *slower* than
  the baseline's (median 1200 vs 927 ms). When a correction committed, the
  rejected old-plan actions made inference wait for a newer frame, up to one
  observe interval. Only executed or failed actions gate now. Concurrent recovery
  fell to a median of 905 ms.
* **C21:** an unbounded browser close leaked the Playwright driver at shutdown
  (4 of 256 trials). This was outside the measured window, but it could perturb
  neighbouring trials. The close is now bounded, and the driver is always stopped.

## What dominates latency (and what the architecture cannot remove)

On the critical path from the end of speech to the first action, the components
are:

* VAD end-of-speech hangover: 400 ms, a configuration value;
* scripted STT finalisation: 150 ms;
* mock TTFT: 350 ± 50 ms;
* the first action line: 120 ms in the mock;
* real CPU and Chromium work: a few ms on the synthetic surface, about 10–70 ms
  on the browser.

The concurrent design removes the screenshot wait and the "wait for the whole plan"
wait. It cannot remove VAD, STT or model latency; see the benchmark reports. The
biggest remaining levers are outside the architecture:

* a shorter end-of-speech hangover, or STT endpointing;
* speculative planning on stable partial transcripts. The design allows it (D-007:
  speculative proposals could never be admitted before the commit), but it is **not
  implemented**;
* a faster model.
