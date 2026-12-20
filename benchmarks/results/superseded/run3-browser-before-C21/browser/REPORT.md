# Benchmark report: sequential baseline vs concurrent (browser surface)

Generated 2026-12-19 14:51:05 UTC by `livedesk bench`. **All numbers below were measured in this run.** Raw per-trial data: `trials.jsonl`; aggregates: `comparison.json`.

> **Model: the deterministic MOCK model** (no network, no real LLM). Its latency is simulated: TTFT 350 ms, 120 ms per action line, ±50 ms uniform jitter, seeded identically for both arms of each pair. Token counts are the mock's fixed synthetic values (1200 input per request, 20 output per action line), so token and cost figures measure *request count*, not real usage. Audio is **synthetic** (scripted waveforms through the real VAD, with a scripted STT), not a microphone. These results measure the architecture with the model held constant. They are not real-model latency.

## Setup

* Host: AMD Ryzen 5 7530U with Radeon Graphics (4 CPUs), Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.39, Python 3.12.3
* Surface: `browser`. Real headless Chromium (Playwright): real screenshots, DOM hit-tests and input events on the local sandbox pages.
* Trials: 30 measured pairs per scenario, after 2 warm-up pair(s) that are discarded. Within each pair the two architectures run in a random order (seed 20261219); the pair shares one model seed.
* Percentiles use the nearest-rank method. Latency statistics cover successful trials only. Rates cover all trials.
* Total benchmark wall time: 1660 s.

## Results (P50 / P90 / P95 in ms)

### `single_click`: Spoken 'open my calendar'. One simple, reversible click, then done.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1007 / 1060 / 1065 | 925 / 966 / 990 |
| frame_to_first_action_ms | 366 / 396 / 410 | 587 / 625 / 662 |
| task_completion_ms | 1556 / 1643 / 1654 | 1634 / 1719 / 1749 |
| ttft_ms | 348 / 381 / 386 | 347 / 381 / 387 |
| model_completion_ms | 348 / 381 / 387 | 348 / 383 / 388 |
| validation_ms | 6 / 8 / 9 | 8 / 32 / 44 |
| execution_ms | 7 / 11 / 14 | 8 / 13 / 15 |
| actions executed per task | 1.0 | 1.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 2.0 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0104 | 0.0104 |
| frames received / consumed / dropped per task | 2.0 / 2.0 / 0.0 | 15.4 / 2.0 / 13.4 |
| tokens per task in / out (mock) | 2400.0 / 40.0 | 2400.0 / 40.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 77 ms, P90 103 ms. Concurrent was faster in 30/30 pairs.

### `multi_step_search`: Spoken search request: click the box, type the query, press Enter, verify.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1236 / 1330 / 1347 | 929 / 955 / 975 |
| frame_to_first_action_ms | 601 / 656 / 686 | 448 / 829 / 884 |
| task_completion_ms | 1955 / 3815 / 3885 | 1880 / 3779 / 3851 |
| ttft_ms | 347 / 381 / 387 | 347 / 381 / 387 |
| model_completion_ms | 586 / 639 / 670 | 589 / 639 / 676 |
| validation_ms | 5 / 7 / 8 | 6 / 10 / 11 |
| execution_ms | 8 / 82 / 94 | 18 / 108 / 115 |
| actions executed per task | 3.0 | 3.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 2.0 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0112 | 0.0112 |
| frames received / consumed / dropped per task | 2.0 / 2.0 / 0.0 | 18.5 / 2.0 / 16.5 |
| tokens per task in / out (mock) | 2400.0 / 80.0 | 2400.0 / 80.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 318 ms, P90 379 ms. Concurrent was faster in 30/30 pairs.

### `interruption`: Search request, then 'actually open my calendar' spoken while the first plan is executing.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1248 / 1332 / 1383 | 926 / 957 / 966 |
| frame_to_first_action_ms | 604 / 661 / 685 | 475 / 895 / 1002 |
| task_completion_ms | 2070 / 2460 / 2673 | 1662 / 1791 / 1816 |
| interruption_recovery_ms | 1040 / 1465 / 1633 | 927 / 965 / 973 |
| ttft_ms | 359 / 391 / 395 | 346 / 389 / 392 |
| model_completion_ms | 359 / 392 / 395 | 347 / 391 / 393 |
| validation_ms | 5 / 7 / 7 | 6 / 10 / 16 |
| execution_ms | 8 / 78 / 84 | 9 / 96 / 171 |
| actions executed per task | 5.0 | 2.7 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.2 |
| model requests per task | 4.667 | 3.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.02507 | 0.0164 |
| obsolete actions after correction (mean / max) | 3.0 / 3.0 | 0.7 / 1.0 |
| frames received / consumed / dropped per task | 4.7 / 4.7 / 0.0 | 28.3 / 3.0 / 25.3 |
| tokens per task in / out (mock) | 5600.0 / 133.3 | 3600.0 / 100.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 326 ms, P90 390 ms. Concurrent was faster in 30/30 pairs.

### `stale_modal`: Search request; a cookie modal covers the search box while the model is planning, so the planned first click is stale.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1242 / 1309 / 1339 | 1162 / 1214 / 1249 |
| frame_to_first_action_ms | 594 / 660 / 685 | 715 / 807 / 941 |
| task_completion_ms | 3108 / 5009 / 5140 | 3073 / 5072 / 5347 |
| ttft_ms | 347 / 381 / 388 | 348 / 381 / 387 |
| model_completion_ms | 578 / 637 / 669 | 591 / 647 / 671 |
| validation_ms | 4 / 6 / 6 | 4 / 6 / 8 |
| execution_ms | 5 / 67 / 69 | 6 / 76 / 89 |
| actions executed per task | 6.9 | 5.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.125 |
| model requests per task | 3.967 | 4.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0222 | 0.0224 |
| frames received / consumed / dropped per task | 4.0 / 4.0 / 0.0 | 30.4 / 4.0 / 26.4 |
| tokens per task in / out (mock) | 4760.0 / 158.0 | 4800.0 / 160.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 80 ms, P90 102 ms. Concurrent was faster in 30/30 pairs.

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
  "generated_utc": "2026-12-19 14:51:05 UTC",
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
  "wall_time_s": 1660.2981832840005
}
```
