# Benchmark report: sequential baseline vs concurrent (browser surface)

Generated 2026-12-20 11:32:17 UTC by `livedesk bench`. **All numbers below were measured in this run.** Raw per-trial data: `trials.jsonl`; aggregates: `comparison.json`.

> **Model: the deterministic MOCK model** (no network, no real LLM). Its latency is simulated: TTFT 350 ms, 120 ms per action line, ±50 ms uniform jitter, seeded identically for both arms of each pair. Token counts are the mock's fixed synthetic values (1200 input per request, 20 output per action line), so token and cost figures measure *request count*, not real usage. Audio is **synthetic** (scripted waveforms through the real VAD, with a scripted STT), not a microphone. These results measure the architecture with the model held constant. They are not real-model latency.

## Setup

* Host: AMD Ryzen 5 7530U with Radeon Graphics (4 CPUs), Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.39, Python 3.12.3
* Surface: `browser`. Real headless Chromium (Playwright): real screenshots, DOM hit-tests and input events on the local sandbox pages.
* Trials: 20 measured pairs per scenario, after 2 warm-up pair(s) that are discarded. Within each pair the two architectures run in a random order (seed 20261219); the pair shares one model seed.
* Percentiles use the nearest-rank method. Latency statistics cover successful trials only. Rates cover all trials.
* Total benchmark wall time: 1097 s.

## Results (P50 / P90 / P95 in ms)

### `single_click`: Spoken 'open my calendar'. One simple, reversible click, then done.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (20 trials) | 100% (20 trials) |
| speech_end_to_first_action_ms | 991 / 1039 / 1040 | 922 / 958 / 963 |
| frame_to_first_action_ms | 366 / 400 / 402 | 620 / 662 / 666 |
| task_completion_ms | 1518 / 1597 / 1604 | 1627 / 1685 / 1723 |
| ttft_ms | 349 / 381 / 386 | 349 / 382 / 387 |
| model_completion_ms | 349 / 381 / 386 | 350 / 384 / 388 |
| validation_ms | 6 / 6 / 6 | 5 / 12 / 19 |
| execution_ms | 7 / 9 / 9 | 7 / 10 / 10 |
| actions executed per task | 1.0 | 1.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 2.0 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0104 | 0.0104 |
| frames received / consumed / dropped per task | 2.0 / 2.0 / 0.0 | 15.9 / 2.0 / 13.9 |
| tokens per task in / out (mock) | 2400.0 / 40.0 | 2400.0 / 40.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 20 pairs: median 72 ms, P90 91 ms. Concurrent was faster in 20/20 pairs.

### `multi_step_search`: Spoken search request: click the box, type the query, press Enter, verify.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (20 trials) | 100% (20 trials) |
| speech_end_to_first_action_ms | 1230 / 1291 / 1316 | 934 / 962 / 966 |
| frame_to_first_action_ms | 593 / 662 / 685 | 523 / 576 / 578 |
| task_completion_ms | 1911 / 3748 / 3773 | 1818 / 1963 / 3754 |
| ttft_ms | 349 / 380 / 387 | 350 / 382 / 387 |
| model_completion_ms | 578 / 645 / 670 | 581 / 647 / 672 |
| validation_ms | 4 / 6 / 8 | 5 / 15 / 18 |
| execution_ms | 7 / 72 / 75 | 13 / 83 / 87 |
| actions executed per task | 3.0 | 3.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 2.0 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0112 | 0.0112 |
| frames received / consumed / dropped per task | 2.0 / 2.0 / 0.0 | 19.4 / 2.0 / 17.4 |
| tokens per task in / out (mock) | 2400.0 / 80.0 | 2400.0 / 80.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 20 pairs: median 288 ms, P90 346 ms. Concurrent was faster in 20/20 pairs.

### `interruption`: Search request, then 'actually open my calendar' spoken while the first plan is executing.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (20 trials) | 100% (20 trials) |
| speech_end_to_first_action_ms | 1243 / 1294 / 1324 | 923 / 956 / 961 |
| frame_to_first_action_ms | 592 / 660 / 684 | 498 / 538 / 595 |
| task_completion_ms | 2023 / 2443 / 2450 | 1637 / 1674 / 1678 |
| interruption_recovery_ms | 1021 / 1421 / 1470 | 922 / 959 / 961 |
| ttft_ms | 349 / 394 / 394 | 349 / 389 / 390 |
| model_completion_ms | 349 / 394 / 394 | 351 / 391 / 391 |
| validation_ms | 4 / 5 / 6 | 6 / 9 / 19 |
| execution_ms | 7 / 70 / 73 | 8 / 83 / 89 |
| actions executed per task | 5.0 | 2.65 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.2 |
| model requests per task | 4.65 | 3.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.02498 | 0.0164 |
| obsolete actions after correction (mean / max) | 3.0 / 3.0 | 0.7 / 1.0 |
| frames received / consumed / dropped per task | 4.7 / 4.7 / 0.0 | 28.9 / 3.0 / 25.9 |
| tokens per task in / out (mock) | 5580.0 / 133.0 | 3600.0 / 100.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 20 pairs: median 316 ms, P90 366 ms. Concurrent was faster in 20/20 pairs.

### `stale_modal`: Search request; a cookie modal covers the search box while the model is planning, so the planned first click is stale.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (20 trials) | 100% (20 trials) |
| speech_end_to_first_action_ms | 1229 / 1292 / 1320 | 1148 / 1215 / 1242 |
| frame_to_first_action_ms | 592 / 661 / 684 | 737 / 826 / 837 |
| task_completion_ms | 3148 / 4992 / 5084 | 3012 / 3190 / 3244 |
| ttft_ms | 348 / 381 / 386 | 349 / 380 / 387 |
| model_completion_ms | 577 / 645 / 669 | 583 / 647 / 678 |
| validation_ms | 4 / 5 / 6 | 4 / 6 / 7 |
| execution_ms | 5 / 68 / 70 | 6 / 77 / 81 |
| actions executed per task | 7.0 | 5.0 |
| incorrect action rate | None | None |
| stale-action rejection rate (of proposals) | 0.0 | 0.125 |
| model requests per task | 4.0 | 4.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0224 | 0.0224 |
| frames received / consumed / dropped per task | 4.0 / 4.0 / 0.0 | 31.4 / 4.0 / 27.4 |
| tokens per task in / out (mock) | 4800.0 / 160.0 | 4800.0 / 160.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 20 pairs: median 76 ms, P90 88 ms. Concurrent was faster in 20/20 pairs.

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
  "generated_utc": "2026-12-20 11:32:17 UTC",
  "surface": "browser",
  "surface_note": "Real headless Chromium (Playwright): real screenshots, DOM hit-tests and input events on the local sandbox pages.",
  "trials": 20,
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
  "wall_time_s": 1096.8429597249997
}
```
