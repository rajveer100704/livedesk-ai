# Benchmark report: sequential baseline vs concurrent (browser surface)

Generated 2026-12-19 13:33:48 UTC by `livedesk bench`. **All numbers below were measured in this run.** Raw per-trial data: `trials.jsonl`; aggregates: `comparison.json`.

> **Model: the deterministic MOCK model** (no network, no real LLM). Its latency is simulated: TTFT 350 ms, 120 ms per action line, ±50 ms uniform jitter, seeded identically for both arms of each pair. Token counts are the mock's fixed synthetic values (1200 input per request, 20 output per action line), so token and cost figures measure *request count*, not real usage. Audio is **synthetic** (scripted waveforms through the real VAD, with a scripted STT), not a microphone. These results measure the architecture with the model held constant. They are not real-model latency.

## Setup

* Host: AMD Ryzen 5 7530U with Radeon Graphics (4 CPUs), Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.39, Python 3.12.3
* Surface: `browser`. Real headless Chromium (Playwright): real screenshots, DOM hit-tests and input events on the local sandbox pages.
* Trials: 30 measured pairs per scenario, after 2 warm-up pair(s) that are discarded. Within each pair the two architectures run in a random order (seed 20261219); the pair shares one model seed.
* Percentiles use the nearest-rank method. Latency statistics cover successful trials only. Rates cover all trials.
* Total benchmark wall time: 2106 s.

## Results (P50 / P90 / P95 in ms)

### `single_click`: Spoken 'open my calendar'. One simple, reversible click, then done.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 997 / 1047 / 1054 | 923 / 957 / 986 |
| frame_to_first_action_ms | 366 / 399 / 408 | 590 / 616 / 630 |
| task_completion_ms | 1543 / 1623 / 1682 | 1642 / 1735 / 1755 |
| ttft_ms | 347 / 381 / 389 | 348 / 381 / 387 |
| model_completion_ms | 347 / 381 / 389 | 349 / 382 / 388 |
| validation_ms | 6 / 7 / 8 | 6 / 27 / 56 |
| execution_ms | 7 / 10 / 11 | 8 / 12 / 14 |
| actions executed per task | 1.0 | 1.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 2.0 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0104 | 0.0104 |
| frames received / consumed / dropped per task | 2.0 / 2.0 / 0.0 | 15.4 / 2.0 / 13.4 |
| tokens per task in / out (mock) | 2400.0 / 40.0 | 2400.0 / 40.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 74 ms, P90 109 ms. Concurrent was faster in 29/30 pairs.

### `multi_step_search`: Spoken search request: click the box, type the query, press Enter, verify.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 63% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1240 / 1313 / 1323 | 927 / 956 / 966 |
| frame_to_first_action_ms | 606 / 684 / 696 | 481 / 508 / 539 |
| task_completion_ms | 1873 / 1983 / 2002 | 1804 / 1948 / 1995 |
| ttft_ms | 349 / 387 / 392 | 347 / 381 / 387 |
| model_completion_ms | 589 / 668 / 680 | 588 / 642 / 673 |
| validation_ms | 4 / 6 / 6 | 5 / 10 / 14 |
| execution_ms | 6 / 74 / 76 | 16 / 81 / 84 |
| actions executed per task | 3.0 | 3.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 1.633 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.00929 | 0.0112 |
| frames received / consumed / dropped per task | 1.6 / 1.6 / 0.0 | 19.0 / 2.0 / 17.0 |
| tokens per task in / out (mock) | 1960.0 / 72.7 | 2400.0 / 80.0 |

Failures (sequential): task not completed before the deadline

Paired speech-end → first-action difference (baseline − concurrent) over 19 pairs: median 321 ms, P90 356 ms. Concurrent was faster in 19/19 pairs.

### `interruption`: Search request, then 'actually open my calendar' spoken while the first plan is executing.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 73% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1234 / 1302 / 1309 | 922 / 950 / 969 |
| frame_to_first_action_ms | 600 / 665 / 684 | 465 / 526 / 819 |
| task_completion_ms | 2005 / 2056 / 2072 | 2105 / 2202 / 2212 |
| interruption_recovery_ms | 1009 / 1034 / 1041 | 1411 / 1473 / 1513 |
| ttft_ms | 358 / 392 / 394 | 347 / 389 / 391 |
| model_completion_ms | 358 / 393 / 394 | 349 / 390 / 392 |
| validation_ms | 4 / 7 / 7 | 5 / 9 / 11 |
| execution_ms | 7 / 72 / 78 | 8 / 86 / 89 |
| actions executed per task | 4.467 | 2.7 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.2 |
| model requests per task | 3.933 | 3.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.02125 | 0.0164 |
| obsolete actions after correction (mean / max) | 3.0 / 3.0 | 0.7 / 1.0 |
| frames received / consumed / dropped per task | 3.9 / 3.9 / 0.0 | 29.3 / 3.0 / 26.3 |
| tokens per task in / out (mock) | 4720.0 / 118.7 | 3600.0 / 100.0 |

Failures (sequential): task not completed before the deadline

Paired speech-end → first-action difference (baseline − concurrent) over 22 pairs: median 313 ms, P90 372 ms. Concurrent was faster in 22/22 pairs.

### `stale_modal`: Search request; a cookie modal covers the search box while the model is planning, so the planned first click is stale.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 70% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1221 / 1283 / 1300 | 1162 / 1206 / 1239 |
| frame_to_first_action_ms | 591 / 653 / 653 | 696 / 770 / 797 |
| task_completion_ms | 3049 / 3155 / 3175 | 3048 / 3231 / 4942 |
| ttft_ms | 349 / 378 / 380 | 348 / 381 / 387 |
| model_completion_ms | 576 / 636 / 637 | 590 / 639 / 672 |
| validation_ms | 4 / 6 / 6 | 4 / 6 / 7 |
| execution_ms | 5 / 70 / 72 | 6 / 78 / 82 |
| actions executed per task | 7.0 | 5.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.125 |
| model requests per task | 3.7 | 4.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.02084 | 0.0224 |
| frames received / consumed / dropped per task | 3.7 / 3.7 / 0.0 | 30.7 / 4.0 / 26.7 |
| tokens per task in / out (mock) | 4440.0 / 154.0 | 4800.0 / 160.0 |

Failures (sequential): task not completed before the deadline

Paired speech-end → first-action difference (baseline − concurrent) over 21 pairs: median 80 ms, P90 85 ms. Concurrent was faster in 21/21 pairs.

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
  "generated_utc": "2026-12-19 13:33:48 UTC",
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
  "wall_time_s": 2105.609583648
}
```
