# Benchmark report: sequential baseline vs concurrent (browser surface)

Generated 2026-12-19 15:36:57 UTC by `livedesk bench`. **All numbers below were measured in this run.** Raw per-trial data: `trials.jsonl`; aggregates: `comparison.json`.

> **Model: the deterministic MOCK model** (no network, no real LLM). Its latency is simulated: TTFT 350 ms, 120 ms per action line, ±50 ms uniform jitter, seeded identically for both arms of each pair. Token counts are the mock's fixed synthetic values (1200 input per request, 20 output per action line), so token and cost figures measure *request count*, not real usage. Audio is **synthetic** (scripted waveforms through the real VAD, with a scripted STT), not a microphone. These results measure the architecture with the model held constant. They are not real-model latency.

## Setup

* Host: AMD Ryzen 5 7530U with Radeon Graphics (4 CPUs), Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.39, Python 3.12.3
* Surface: `browser`. Real headless Chromium (Playwright): real screenshots, DOM hit-tests and input events on the local sandbox pages.
* Trials: 30 measured pairs per scenario, after 2 warm-up pair(s) that are discarded. Within each pair the two architectures run in a random order (seed 20261219); the pair shares one model seed.
* Percentiles use the nearest-rank method. Latency statistics cover successful trials only. Rates cover all trials.
* Total benchmark wall time: 1605 s.

## Results (P50 / P90 / P95 in ms)

### `single_click`: Spoken 'open my calendar'. One simple, reversible click, then done.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 996 / 1040 / 1060 | 922 / 952 / 960 |
| frame_to_first_action_ms | 367 / 399 / 403 | 581 / 628 / 654 |
| task_completion_ms | 1534 / 1622 / 1644 | 1626 / 1696 / 3488 |
| ttft_ms | 347 / 380 / 386 | 347 / 381 / 387 |
| model_completion_ms | 347 / 381 / 386 | 348 / 383 / 388 |
| validation_ms | 6 / 6 / 7 | 6 / 27 / 34 |
| execution_ms | 6 / 10 / 14 | 7 / 10 / 11 |
| actions executed per task | 1.0 | 1.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 2.0 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0104 | 0.0104 |
| frames received / consumed / dropped per task | 2.0 / 2.0 / 0.0 | 15.5 / 2.0 / 13.5 |
| tokens per task in / out (mock) | 2400.0 / 40.0 | 2400.0 / 40.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 74 ms, P90 106 ms. Concurrent was faster in 30/30 pairs.

### `multi_step_search`: Spoken search request: click the box, type the query, press Enter, verify.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1241 / 1291 / 1338 | 928 / 958 / 970 |
| frame_to_first_action_ms | 605 / 652 / 685 | 467 / 521 / 522 |
| task_completion_ms | 1932 / 3752 / 3823 | 1818 / 1956 / 2194 |
| ttft_ms | 348 / 381 / 386 | 347 / 381 / 386 |
| model_completion_ms | 587 / 636 / 668 | 588 / 640 / 670 |
| validation_ms | 4 / 6 / 6 | 5 / 9 / 12 |
| execution_ms | 7 / 74 / 76 | 17 / 82 / 85 |
| actions executed per task | 3.0 | 3.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 2.0 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0112 | 0.0112 |
| frames received / consumed / dropped per task | 2.0 / 2.0 / 0.0 | 19.0 / 2.0 / 17.0 |
| tokens per task in / out (mock) | 2400.0 / 80.0 | 2400.0 / 80.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 304 ms, P90 368 ms. Concurrent was faster in 30/30 pairs.

### `interruption`: Search request, then 'actually open my calendar' spoken while the first plan is executing.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1256 / 1339 / 1415 | 923 / 976 / 980 |
| frame_to_first_action_ms | 612 / 659 / 684 | 459 / 674 / 800 |
| task_completion_ms | 2016 / 2383 / 2438 | 1653 / 1687 / 1709 |
| interruption_recovery_ms | 1021 / 1357 / 1416 | 921 / 960 / 965 |
| ttft_ms | 357 / 393 / 398 | 346 / 389 / 391 |
| model_completion_ms | 357 / 393 / 399 | 347 / 390 / 392 |
| validation_ms | 5 / 7 / 7 | 6 / 10 / 13 |
| execution_ms | 9 / 74 / 77 | 13 / 87 / 100 |
| actions executed per task | 5.0 | 2.7 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.2 |
| model requests per task | 4.833 | 3.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.02593 | 0.0164 |
| obsolete actions after correction (mean / max) | 3.0 / 3.0 | 0.7 / 1.0 |
| frames received / consumed / dropped per task | 4.8 / 4.8 / 0.0 | 28.4 / 3.0 / 25.4 |
| tokens per task in / out (mock) | 5800.0 / 136.7 | 3600.0 / 100.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 307 ms, P90 392 ms. Concurrent was faster in 30/30 pairs.

### `stale_modal`: Search request; a cookie modal covers the search box while the model is planning, so the planned first click is stale.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1204 / 1303 / 1318 | 1154 / 1215 / 1240 |
| frame_to_first_action_ms | 577 / 655 / 684 | 676 / 743 / 805 |
| task_completion_ms | 3202 / 5035 / 5069 | 2995 / 3221 / 3316 |
| ttft_ms | 348 / 381 / 387 | 347 / 381 / 387 |
| model_completion_ms | 561 / 638 / 669 | 589 / 643 / 672 |
| validation_ms | 5 / 6 / 6 | 5 / 7 / 7 |
| execution_ms | 5 / 72 / 76 | 7 / 85 / 88 |
| actions executed per task | 6.7 | 5.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.125 |
| model requests per task | 3.9 | 4.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0218 | 0.0224 |
| frames received / consumed / dropped per task | 3.9 / 3.9 / 0.0 | 30.3 / 4.0 / 26.3 |
| tokens per task in / out (mock) | 4680.0 / 154.0 | 4800.0 / 160.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 81 ms, P90 102 ms. Concurrent was faster in 27/30 pairs.

## Metric definitions (start → end events)

* **speech_end_to_first_action_ms**: start: speech.ended.data.speech_end_ns of the utterance that produced the task's intent version (the end of the last voiced 20 ms audio chunk, as the VAD reports it; it does not include the VAD's end-of-speech hangover). end: t_ns of the first action.executed of that version whose action is actuating (not wait/done), published after the surface reports the action complete
* **frame_to_first_action_ms**: start: source_captured_at_ns of that first executed action (when its screenshot finished capturing). end: as above
* **task_completion_ms**: start: speech_end_ns of the last utterance. end: t_ns of task.completed for the final intent version
* **ttft_ms**: first inference request of the final version: inference.first_token.ttft_ms
* **model_completion_ms**: first inference request of the final version: inference.started.t_ns → inference.completed.t_ns (same request_id)
* **validation_ms**: every actuating action: the action.validation stage (validation start → verdict)
* **execution_ms**: every actuating action: the action.execution stage (dispatch → done)
* **interruption_recovery_ms**: interruption scenario only: speech_end_ns of the correcting utterance → the first actuating action.executed of the new version
* **obsolete_actions_after_correction**: interruption scenario only: actuating actions of an older version executed after speech.started.data.speech_start_ns of the correcting utterance
* **frames**: received: frames captured (observe.frames.received); consumed: distinct frames sent to the model (inference.started.frame_id); dropped: received − consumed (superseded by a newer frame before any request used them)
* **incorrect_actions**: executed clicks whose element actually hit (surface record, synthetic surface only) differs from the element the plan targeted (topmost element at the point in the source screenshot), plus obsolete actions after a correction

## Configuration

```json
{
  "generated_utc": "2026-12-19 15:36:57 UTC",
  "surface": "browser",
  "surface_note": "Real headless Chromium (Playwright): real screenshots, DOM hit-tests and input events on the local sandbox pages.",
  "trials": 30,
  "warmup": 2,
  "order_seed": 20261219,
  "model": "mock (DeterministicMockModel + RuleBasedPlanner)",
  "model_profile": {
    "ttft_s": 0.35,
    "per_action_s": 0.12,
    "jitter_s": 0.05
  },
  "audio": "synthetic waveforms \u2192 EnergyVAD \u2192 ScriptedSTT (final latency 150 ms)",
  "host": {
    "cpu": "AMD Ryzen 5 7530U with Radeon Graphics",
    "cpus": 4,
    "platform": "Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.39",
    "python": "3.12.3"
  },
  "wall_time_s": 1605.3174095900013
}
```
