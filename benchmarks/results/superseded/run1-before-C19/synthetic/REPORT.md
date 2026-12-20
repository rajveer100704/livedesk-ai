# Benchmark report: sequential baseline vs concurrent (synthetic surface)

Generated 2026-12-19 13:00:24 UTC by `livedesk bench`. **All numbers below were measured in this run.** Raw per-trial data: `trials.jsonl`; aggregates: `comparison.json`.

> **Model: the deterministic MOCK model** (no network, no real LLM). Its latency is simulated: TTFT 350 ms, 120 ms per action line, ±50 ms uniform jitter, seeded identically for both arms of each pair. Token counts are the mock's fixed synthetic values (1200 input per request, 20 output per action line), so token and cost figures measure *request count*, not real usage. Audio is **synthetic** (scripted waveforms through the real VAD, with a scripted STT), not a microphone. These results measure the architecture with the model held constant. They are not real-model latency.

## Setup

* Host: AMD Ryzen 5 7530U with Radeon Graphics (4 CPUs), Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.39, Python 3.12.3
* Surface: `synthetic`. In-process synthetic GUI: real rendering, fingerprinting and JPEG encoding; no added capture or actuation delay.
* Trials: 30 measured pairs per scenario, after 2 warm-up pair(s) that are discarded. Within each pair the two architectures run in a random order (seed 20261219); the pair shares one model seed.
* Percentiles use the nearest-rank method. Latency statistics cover successful trials only. Rates cover all trials.
* Total benchmark wall time: 1180 s.

## Results (P50 / P90 / P95 in ms)

### `single_click`: Spoken 'open my calendar'. One simple, reversible click, then done.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 910 / 944 / 951 | 906 / 939 / 945 |
| frame_to_first_action_ms | 352 / 387 / 392 | 680 / 714 / 721 |
| task_completion_ms | 1264 / 1323 / 1338 | 1259 / 1319 / 1338 |
| ttft_ms | 347 / 381 / 386 | 348 / 381 / 387 |
| model_completion_ms | 347 / 381 / 387 | 349 / 382 / 388 |
| validation_ms | 0 / 0 / 0 | 0 / 0 / 0 |
| execution_ms | 0 / 0 / 0 | 0 / 1 / 1 |
| actions executed per task | 1.0 | 1.0 |
| incorrect action rate | 0.0 | 0.0 |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 2.0 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0104 | 0.0104 |
| frames received / consumed / dropped per task | 2.0 / 2.0 / 0.0 | 19.0 / 2.0 / 17.0 |
| tokens per task in / out (mock) | 2400.0 / 40.0 | 2400.0 / 40.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 3 ms, P90 7 ms. Concurrent was faster in 27/30 pairs.

### `multi_step_search`: Spoken search request: click the box, type the query, press Enter, verify.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1149 / 1199 / 1231 | 907 / 939 / 946 |
| frame_to_first_action_ms | 593 / 643 / 673 | 661 / 695 / 699 |
| task_completion_ms | 1503 / 1585 / 1625 | 1507 / 1628 / 1652 |
| ttft_ms | 348 / 381 / 386 | 349 / 381 / 387 |
| model_completion_ms | 588 / 636 / 667 | 589 / 645 / 670 |
| validation_ms | 0 / 0 / 0 | 0 / 0 / 0 |
| execution_ms | 0 / 0 / 0 | 0 / 1 / 1 |
| actions executed per task | 3.0 | 3.0 |
| incorrect action rate | 0.0 | 0.0 |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 2.0 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0112 | 0.0112 |
| frames received / consumed / dropped per task | 2.0 / 2.0 / 0.0 | 27.3 / 2.0 / 25.3 |
| tokens per task in / out (mock) | 2400.0 / 80.0 | 2400.0 / 80.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 235 ms, P90 291 ms. Concurrent was faster in 30/30 pairs.

### `interruption`: Search request, then 'actually open my calendar' spoken while the first plan is executing.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1147 / 1200 / 1229 | 906 / 940 / 947 |
| frame_to_first_action_ms | 591 / 642 / 674 | 640 / 693 / 698 |
| task_completion_ms | 1658 / 1695 / 1713 | 1564 / 1665 / 1695 |
| interruption_recovery_ms | 927 / 959 / 963 | 1200 / 1269 / 1300 |
| ttft_ms | 359 / 393 / 399 | 347 / 389 / 392 |
| model_completion_ms | 359 / 393 / 400 | 349 / 390 / 393 |
| validation_ms | 0 / 0 / 0 | 0 / 0 / 0 |
| execution_ms | 0 / 0 / 0 | 0 / 1 / 1 |
| actions executed per task | 5.0 | 2.733 |
| incorrect action rate | 0.6 | 0.1585 |
| stale-action rejection rate (of proposals) | 0.0 | 0.2 |
| model requests per task | 5.0 | 3.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0268 | 0.0164 |
| obsolete actions after correction (mean / max) | 3.0 / 3.0 | 0.43 / 1.0 |
| frames received / consumed / dropped per task | 5.0 / 5.0 / 0.0 | 35.2 / 3.0 / 32.2 |
| tokens per task in / out (mock) | 6000.0 / 140.0 | 3600.0 / 100.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 238 ms, P90 292 ms. Concurrent was faster in 30/30 pairs.

### `stale_modal`: Search request; a cookie modal covers the search box while the model is planning, so the planned first click is stale.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1151 / 1202 / 1233 | 1147 / 1199 / 1232 |
| frame_to_first_action_ms | 593 / 643 / 676 | 901 / 953 / 988 |
| task_completion_ms | 2499 / 2605 / 2655 | 2543 / 2664 / 2695 |
| ttft_ms | 348 / 381 / 387 | 347 / 381 / 387 |
| model_completion_ms | 588 / 638 / 670 | 589 / 642 / 672 |
| validation_ms | 0 / 0 / 0 | 0 / 0 / 0 |
| execution_ms | 0 / 0 / 0 | 0 / 1 / 2 |
| actions executed per task | 6.0 | 5.0 |
| incorrect action rate | 0.1667 | 0.0 |
| stale-action rejection rate (of proposals) | 0.0 | 0.125 |
| model requests per task | 4.0 | 4.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0224 | 0.0224 |
| frames received / consumed / dropped per task | 4.0 / 4.0 / 0.0 | 46.8 / 4.0 / 42.8 |
| tokens per task in / out (mock) | 4800.0 / 160.0 | 4800.0 / 160.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 1 ms, P90 4 ms. Concurrent was faster in 18/30 pairs.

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
  "generated_utc": "2026-12-19 13:00:24 UTC",
  "surface": "synthetic",
  "surface_note": "In-process synthetic GUI: real rendering, fingerprinting and JPEG encoding; no added capture or actuation delay.",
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
  "wall_time_s": 1179.9370456410002
}
```
