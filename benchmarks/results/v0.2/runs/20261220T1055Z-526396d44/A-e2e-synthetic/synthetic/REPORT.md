# Benchmark report: sequential baseline vs concurrent (synthetic surface)

Generated 2026-12-20 11:14:19 UTC by `livedesk bench`. **All numbers below were measured in this run.** Raw per-trial data: `trials.jsonl`; aggregates: `comparison.json`.

> **Model: the deterministic MOCK model** (no network, no real LLM). Its latency is simulated: TTFT 350 ms, 120 ms per action line, ±50 ms uniform jitter, seeded identically for both arms of each pair. Token counts are the mock's fixed synthetic values (1200 input per request, 20 output per action line), so token and cost figures measure *request count*, not real usage. Audio is **synthetic** (scripted waveforms through the real VAD, with a scripted STT), not a microphone. These results measure the architecture with the model held constant. They are not real-model latency.

## Setup

* Host: AMD Ryzen 5 7530U with Radeon Graphics (4 CPUs), Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.39, Python 3.12.3
* Surface: `synthetic`. In-process synthetic GUI: real rendering, fingerprinting and JPEG encoding; no added capture or actuation delay.
* Trials: 30 measured pairs per scenario, after 2 warm-up pair(s) that are discarded. Within each pair the two architectures run in a random order (seed 20261219); the pair shares one model seed.
* Percentiles use the nearest-rank method. Latency statistics cover successful trials only. Rates cover all trials.
* Total benchmark wall time: 1171 s.

## Results (P50 / P90 / P95 in ms)

### `single_click`: Spoken 'open my calendar'. One simple, reversible click, then done.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 908 / 943 / 951 | 906 / 939 / 944 |
| frame_to_first_action_ms | 353 / 385 / 391 | 683 / 718 / 721 |
| task_completion_ms | 1258 / 1319 / 1339 | 1258 / 1319 / 1336 |
| ttft_ms | 347 / 380 / 386 | 348 / 381 / 386 |
| model_completion_ms | 348 / 381 / 386 | 349 / 382 / 388 |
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

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 3 ms, P90 6 ms. Concurrent was faster in 29/30 pairs.

### `multi_step_search`: Spoken search request: click the box, type the query, press Enter, verify.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1147 / 1199 / 1231 | 905 / 939 / 945 |
| frame_to_first_action_ms | 591 / 643 / 674 | 670 / 703 / 710 |
| task_completion_ms | 1501 / 1586 / 1625 | 1502 / 1590 / 1639 |
| ttft_ms | 347 / 380 / 387 | 347 / 381 / 387 |
| model_completion_ms | 586 / 638 / 669 | 589 / 642 / 672 |
| validation_ms | 0 / 0 / 0 | 0 / 0 / 0 |
| execution_ms | 0 / 0 / 0 | 0 / 1 / 1 |
| actions executed per task | 3.0 | 3.0 |
| incorrect action rate | 0.0 | 0.0 |
| stale-action rejection rate (of proposals) | 0.0 | 0.0 |
| model requests per task | 2.0 | 2.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0112 | 0.0112 |
| frames received / consumed / dropped per task | 2.0 / 2.0 / 0.0 | 27.5 / 2.0 / 25.5 |
| tokens per task in / out (mock) | 2400.0 / 80.0 | 2400.0 / 80.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 234 ms, P90 290 ms. Concurrent was faster in 30/30 pairs.

### `interruption`: Search request, then 'actually open my calendar' spoken while the first plan is executing.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1149 / 1198 / 1230 | 906 / 938 / 944 |
| frame_to_first_action_ms | 591 / 642 / 675 | 670 / 703 / 707 |
| task_completion_ms | 1655 / 1694 / 1707 | 1294 / 1335 / 1347 |
| interruption_recovery_ms | 923 / 958 / 962 | 906 / 949 / 952 |
| ttft_ms | 359 / 394 / 399 | 346 / 389 / 391 |
| model_completion_ms | 359 / 394 / 399 | 347 / 390 / 392 |
| validation_ms | 0 / 0 / 0 | 0 / 0 / 0 |
| execution_ms | 0 / 0 / 0 | 0 / 1 / 1 |
| actions executed per task | 5.0 | 2.8 |
| incorrect action rate | 0.6 | 0.1667 |
| stale-action rejection rate (of proposals) | 0.0 | 0.1921 |
| model requests per task | 5.0 | 3.033 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0268 | 0.01657 |
| obsolete actions after correction (mean / max) | 3.0 / 3.0 | 0.47 / 1.0 |
| frames received / consumed / dropped per task | 5.0 / 5.0 / 0.0 | 35.5 / 3.0 / 32.5 |
| tokens per task in / out (mock) | 6000.0 / 140.0 | 3640.0 / 100.7 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median 235 ms, P90 289 ms. Concurrent was faster in 30/30 pairs.

### `stale_modal`: Search request; a cookie modal covers the search box while the model is planning, so the planned first click is stale.

| Metric | Sequential baseline | Concurrent |
|---|---|---|
| Task success rate | 100% (30 trials) | 100% (30 trials) |
| speech_end_to_first_action_ms | 1149 / 1199 / 1231 | 1146 / 1203 / 1230 |
| frame_to_first_action_ms | 592 / 643 / 674 | 913 / 969 / 973 |
| task_completion_ms | 2497 / 2600 / 2666 | 2524 / 2632 / 2695 |
| ttft_ms | 348 / 380 / 387 | 348 / 382 / 387 |
| model_completion_ms | 587 / 638 / 668 | 590 / 646 / 672 |
| validation_ms | 0 / 0 / 0 | 0 / 0 / 0 |
| execution_ms | 0 / 0 / 0 | 0 / 1 / 1 |
| actions executed per task | 6.0 | 5.0 |
| incorrect action rate | 0.1667 | 0.0 |
| stale-action rejection rate (of proposals) | 0.0 | 0.125 |
| model requests per task | 4.0 | 4.0 |
| inference requests cancelled (total) | 0 | 0 |
| est. model cost per task, USD (illustrative, mock tokens) | 0.0224 | 0.0224 |
| frames received / consumed / dropped per task | 4.0 / 4.0 / 0.0 | 47.2 / 4.0 / 43.2 |
| tokens per task in / out (mock) | 4800.0 / 160.0 | 4800.0 / 160.0 |

Paired speech-end → first-action difference (baseline − concurrent) over 30 pairs: median -0 ms, P90 4 ms. Concurrent was faster in 15/30 pairs.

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
  "generated_utc": "2026-12-20 11:14:19 UTC",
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
  "wall_time_s": 1170.6390236430016
}
```
