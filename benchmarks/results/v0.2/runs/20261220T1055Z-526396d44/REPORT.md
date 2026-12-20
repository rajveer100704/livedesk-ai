# Benchmark run 20261220T1055Z-526396d44

Commit `526396d44c2078934f16e6aa7abdee993c2357d6` (dirty: False), 2026-12-20T10:55:09+00:00. Machine: AMD Ryzen 5 7530U with Radeon Graphics, 4 logical CPUs, 4.8 GB, WSL2: True, CPU only.

Latencies are P50 / P90 / P95 / P99 (nearest rank; with n < 100, P99 is the maximum). Every value links to its raw source in `SUMMARY.json`.

## Categories

* **A**: synthetic / deterministic: scripted audio events, the mock planner, the synthetic GUI or real Chromium on local sandbox pages. Run.
* **B**: recorded human speech datasets (LibriSpeech dev-clean, CC BY 4.0). Run.
* **C**: real microphone input from a person. **Not run: owner-only** (needs a person speaking into a real microphone (never opened silently)).
* **D**: local STT/TTS engines in the loop, on synthetic (Piper) speech. Run.
* **E**: a real paid model (Anthropic API). **Not run: blocked: not authorised** (owner decision 3: no live paid API calls).
* **F**: a real cloud deployment. **Not run: blocked: no deployment** (owner decision 5: no paid hosting; see docs/DEPLOYMENT.md).

Cost per task: not reported: no paid provider was used (mock planner).


### A: synthetic / single_click / sequential

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 907.73 / 942.6 / 950.63 / 953.86 (n = 30) | ms |
| task_completion_ms | 1258.22 / 1318.56 / 1338.76 / 1338.76 (n = 30) | ms |
| ttft_ms | 347.42 / 380.39 / 386.11 / 392.59 (n = 30) | ms |
| action execution | 0.19 / 0.27 / 0.29 / 0.46 (n = 30) | ms |
| incorrect action rate | 0 | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 0 | frames |

### A: synthetic / single_click / concurrent

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 905.68 / 938.9 / 943.9 / 949.96 (n = 30) | ms |
| task_completion_ms | 1258.37 / 1319.02 / 1335.85 / 1339.36 (n = 30) | ms |
| ttft_ms | 347.53 / 380.95 / 386.37 / 391.38 (n = 30) | ms |
| action execution | 0.39 / 0.61 / 0.89 / 0.9 (n = 30) | ms |
| incorrect action rate | 0 | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 17 | frames |

### A: synthetic / single_click / ablation

| Metric | Value | Unit |
|---|---|---|
| sequential minus concurrent: speech end to first action | 2.78 / 5.51 / 6.72 / 7.65 (n = 30) | ms |

### A: synthetic / multi_step_search / sequential

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 1146.84 / 1198.72 / 1231.25 / 1241.62 (n = 30) | ms |
| task_completion_ms | 1501.19 / 1585.94 / 1625 / 1631.27 (n = 30) | ms |
| ttft_ms | 347.33 / 380.47 / 386.72 / 391.23 (n = 30) | ms |
| action execution | 0.16 / 0.25 / 0.28 / 0.35 (n = 90) | ms |
| incorrect action rate | 0 | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 0 | frames |

### A: synthetic / multi_step_search / concurrent

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 904.78 / 938.77 / 944.65 / 952.89 (n = 30) | ms |
| task_completion_ms | 1502.09 / 1590.19 / 1639.13 / 1673.03 (n = 30) | ms |
| ttft_ms | 347.28 / 380.73 / 386.74 / 393.03 (n = 30) | ms |
| action execution | 0.3 / 0.75 / 1.04 / 1.33 (n = 90) | ms |
| incorrect action rate | 0 | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 25.5 | frames |

### A: synthetic / multi_step_search / ablation

| Metric | Value | Unit |
|---|---|---|
| sequential minus concurrent: speech end to first action | 234.28 / 290.17 / 290.54 / 303.84 (n = 30) | ms |

### A: synthetic / interruption / sequential

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 1148.97 / 1197.73 / 1229.72 / 1239.46 (n = 30) | ms |
| task_completion_ms | 1655.46 / 1694.17 / 1707.22 / 1717.27 (n = 30) | ms |
| ttft_ms | 358.74 / 393.59 / 398.57 / 398.79 (n = 30) | ms |
| barge-in: correction to first new action | 923.02 / 958.26 / 961.99 / 961.99 (n = 30) | ms |
| action execution | 0.18 / 0.28 / 0.34 / 0.5 (n = 150) | ms |
| incorrect action rate | 0.6 | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 0 | frames |

### A: synthetic / interruption / concurrent

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 906.2 / 938.24 / 944.23 / 949.79 (n = 30) | ms |
| task_completion_ms | 1294.22 / 1335.2 / 1347.46 / 1653.7 (n = 30) | ms |
| ttft_ms | 346.12 / 389.37 / 391.36 / 393.97 (n = 30) | ms |
| barge-in: correction to first new action | 905.57 / 949.05 / 951.53 / 952.85 (n = 30) | ms |
| action execution | 0.36 / 0.55 / 0.62 / 1.73 (n = 84) | ms |
| incorrect action rate | 0.1667 | fraction |
| stale actions rejected | 29 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 32.5 | frames |

### A: synthetic / interruption / ablation

| Metric | Value | Unit |
|---|---|---|
| sequential minus concurrent: speech end to first action | 234.75 / 289.18 / 291.16 / 302.4 (n = 30) | ms |

### A: synthetic / stale_modal / sequential

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 1148.99 / 1199.02 / 1230.82 / 1241.8 (n = 30) | ms |
| task_completion_ms | 2496.72 / 2599.88 / 2665.96 / 2668.3 (n = 30) | ms |
| ttft_ms | 348.13 / 380.42 / 386.86 / 391.52 (n = 30) | ms |
| action execution | 0.16 / 0.23 / 0.28 / 0.38 (n = 180) | ms |
| incorrect action rate | 0.1667 | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 0 | frames |

### A: synthetic / stale_modal / concurrent

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 1146.49 / 1202.56 / 1230.21 / 1238.1 (n = 30) | ms |
| task_completion_ms | 2524.24 / 2631.82 / 2695.13 / 2698.52 (n = 30) | ms |
| ttft_ms | 347.58 / 381.77 / 386.93 / 392.04 (n = 30) | ms |
| action execution | 0.35 / 0.78 / 1.01 / 3.92 (n = 150) | ms |
| incorrect action rate | 0 | fraction |
| stale actions rejected | 30 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 43.2 | frames |

### A: synthetic / stale_modal / ablation

| Metric | Value | Unit |
|---|---|---|
| sequential minus concurrent: speech end to first action | -0.11 / 3.7 / 6.01 / 6.17 (n = 30) | ms |

### A: browser / single_click / sequential

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 991.04 / 1039.3 / 1040.13 / 1064.06 (n = 20) | ms |
| task_completion_ms | 1517.74 / 1597.21 / 1603.87 / 1615.18 (n = 20) | ms |
| ttft_ms | 348.72 / 381.05 / 386.17 / 391.07 (n = 20) | ms |
| action execution (browser action latency) | 6.64 / 8.53 / 8.56 / 9.3 (n = 20) | ms |
| incorrect action rate (synthetic surface only (needs the surface's hit record)) | — | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 0 | frames |

### A: browser / single_click / concurrent

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 921.58 / 957.92 / 963.39 / 967.7 (n = 20) | ms |
| task_completion_ms | 1626.89 / 1684.78 / 1722.64 / 1751.32 (n = 20) | ms |
| ttft_ms | 349.2 / 382.31 / 387.03 / 391.33 (n = 20) | ms |
| action execution (browser action latency) | 6.59 / 9.5 / 9.54 / 10.41 (n = 20) | ms |
| incorrect action rate (synthetic surface only (needs the surface's hit record)) | — | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 13.9 | frames |

### A: browser / single_click / ablation

| Metric | Value | Unit |
|---|---|---|
| sequential minus concurrent: speech end to first action | 71.91 / 90.69 / 96.36 / 96.41 (n = 20) | ms |

### A: browser / multi_step_search / sequential

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 1230.01 / 1290.81 / 1316.2 / 1319.41 (n = 20) | ms |
| task_completion_ms | 1911.34 / 3747.66 / 3772.66 / 3884.22 (n = 20) | ms |
| ttft_ms | 349.36 / 380.26 / 386.66 / 393.07 (n = 20) | ms |
| action execution (browser action latency) | 6.63 / 72.37 / 75.25 / 142.56 (n = 60) | ms |
| incorrect action rate (synthetic surface only (needs the surface's hit record)) | — | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 0 | frames |

### A: browser / multi_step_search / concurrent

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 933.69 / 961.69 / 965.73 / 1000.52 (n = 20) | ms |
| task_completion_ms | 1817.63 / 1963.22 / 3754.02 / 3772.49 (n = 20) | ms |
| ttft_ms | 349.88 / 382.15 / 386.85 / 391.58 (n = 20) | ms |
| action execution (browser action latency) | 12.92 / 82.7 / 86.56 / 127.2 (n = 60) | ms |
| incorrect action rate (synthetic surface only (needs the surface's hit record)) | — | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 17.4 | frames |

### A: browser / multi_step_search / ablation

| Metric | Value | Unit |
|---|---|---|
| sequential minus concurrent: speech end to first action | 287.95 / 346.07 / 354.51 / 366.15 (n = 20) | ms |

### A: browser / interruption / sequential

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 1242.67 / 1293.84 / 1324.36 / 1327.08 (n = 20) | ms |
| task_completion_ms | 2023.04 / 2443.04 / 2450.14 / 2560.59 (n = 20) | ms |
| ttft_ms | 348.75 / 393.63 / 393.82 / 395.15 (n = 20) | ms |
| barge-in: correction to first new action | 1020.89 / 1420.75 / 1469.89 / 1544.07 (n = 20) | ms |
| action execution (browser action latency) | 7.01 / 70.36 / 73.05 / 92.99 (n = 100) | ms |
| incorrect action rate (synthetic surface only (needs the surface's hit record)) | — | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 0 | frames |

### A: browser / interruption / concurrent

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 923.32 / 955.61 / 961.29 / 1008.75 (n = 20) | ms |
| task_completion_ms | 1636.55 / 1673.92 / 1678.31 / 1681.12 (n = 20) | ms |
| ttft_ms | 349.25 / 389.43 / 389.83 / 394.79 (n = 20) | ms |
| barge-in: correction to first new action | 921.69 / 959.01 / 961.12 / 990.42 (n = 20) | ms |
| action execution (browser action latency) | 8.43 / 82.82 / 89.33 / 90.54 (n = 53) | ms |
| incorrect action rate (synthetic surface only (needs the surface's hit record)) | — | fraction |
| stale actions rejected | 20 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 25.9 | frames |

### A: browser / interruption / ablation

| Metric | Value | Unit |
|---|---|---|
| sequential minus concurrent: speech end to first action | 315.61 / 365.78 / 367.23 / 374.07 (n = 20) | ms |

### A: browser / stale_modal / sequential

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 1228.71 / 1291.65 / 1319.56 / 1323.09 (n = 20) | ms |
| task_completion_ms | 3148.3 / 4992.14 / 5084.19 / 5100.24 (n = 20) | ms |
| ttft_ms | 348.45 / 380.99 / 386.45 / 391.01 (n = 20) | ms |
| action execution (browser action latency) | 4.64 / 68.42 / 69.93 / 77.86 (n = 140) | ms |
| incorrect action rate (synthetic surface only (needs the surface's hit record)) | — | fraction |
| stale actions rejected | 0 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 0 | frames |

### A: browser / stale_modal / concurrent

| Metric | Value | Unit |
|---|---|---|
| task success rate | 1 | fraction |
| speech_end_to_first_action_ms | 1148.22 / 1214.65 / 1242.18 / 1248.17 (n = 20) | ms |
| task_completion_ms | 3012.25 / 3189.89 / 3244.26 / 5065.61 (n = 20) | ms |
| ttft_ms | 349.28 / 380.35 / 386.6 / 391.49 (n = 20) | ms |
| action execution (browser action latency) | 6.23 / 77.24 / 81.27 / 84.96 (n = 100) | ms |
| incorrect action rate (synthetic surface only (needs the surface's hit record)) | — | fraction |
| stale actions rejected | 20 | count |
| inference requests cancelled | 0 | count |
| frames dropped per task (superseded) | 27.4 | frames |

### A: browser / stale_modal / ablation

| Metric | Value | Unit |
|---|---|---|
| sequential minus concurrent: speech end to first action | 75.72 / 88.07 / 94.57 / 129.3 (n = 20) | ms |

### A: browser isolation / context

| Metric | Value | Unit |
|---|---|---|
| memory added for all sessions (PSS) | 335.2 / 352.9 / 352.9 / 352.9 (n = 6) | MB |
| memory added for all sessions (summed RSS, overstates) | 792.7 / 812.5 / 812.5 / 812.5 (n = 6) | MB |
| first session ready | 880.79 / 1255.36 / 1255.36 / 1255.36 (n = 6) | ms |
| later sessions ready | 95.11 / 98.05 / 99.4 / 99.4 (n = 12) | ms |
| first screenshot | 74.79 / 89.34 / 157.64 / 157.64 (n = 18) | ms |

### A: browser isolation / process

| Metric | Value | Unit |
|---|---|---|
| memory added for all sessions (PSS) | 574.5 / 576.8 / 576.8 / 576.8 (n = 6) | MB |
| memory added for all sessions (summed RSS, overstates) | 1700.7 / 1703.6 / 1703.6 / 1703.6 (n = 6) | MB |
| first session ready | 868.71 / 881.36 / 881.36 / 881.36 (n = 6) | ms |
| later sessions ready | 897.7 / 954.63 / 1005.92 / 1005.92 (n = 12) | ms |
| first screenshot | 91.04 / 118.81 / 130.12 / 130.12 (n = 18) | ms |

### B: STT tiny.en on LibriSpeech dev-clean (73 clips)

| Metric | Value | Unit |
|---|---|---|
| WER | 0.11478 | fraction |
| real-time factor | 0.1545 | x |
| latency per clip (whole clip) (computed here from the per-clip latencies) | 924.3 / 1210.2 / 1738.9 / 2371.8 (n = 73) | ms |

### B: STT base.en on LibriSpeech dev-clean (73 clips)

| Metric | Value | Unit |
|---|---|---|
| WER | 0.0913 | fraction |
| real-time factor | 0.2842 | x |
| latency per clip (whole clip) (computed here from the per-clip latencies) | 1673.7 / 2030 / 2940.1 / 8917.6 (n = 73) | ms |

### B: VAD energy / LibriSpeech clean

| Metric | Value | Unit |
|---|---|---|
| false starts in noise-only lead-in | 0 |  |
| utterances detected | 73 | of 73 |
| segments per utterance | 1.88 |  |
| VAD CPU per audio second | 0.679 | ms |

### B: VAD silero / LibriSpeech clean

| Metric | Value | Unit |
|---|---|---|
| false starts in noise-only lead-in | 0 |  |
| utterances detected | 73 | of 73 |
| segments per utterance | 1.23 |  |
| VAD CPU per audio second | 7.482 | ms |

### B: VAD energy / LibriSpeech snr10

| Metric | Value | Unit |
|---|---|---|
| false starts in noise-only lead-in | 67 |  |
| utterances detected | 6 | of 73 |
| segments per utterance | 1.05 |  |
| VAD CPU per audio second | 0.736 | ms |

### B: VAD silero / LibriSpeech snr10

| Metric | Value | Unit |
|---|---|---|
| false starts in noise-only lead-in | 0 |  |
| utterances detected | 73 | of 73 |
| segments per utterance | 1.41 |  |
| VAD CPU per audio second | 7.457 | ms |

### B: VAD energy / LibriSpeech snr5

| Metric | Value | Unit |
|---|---|---|
| false starts in noise-only lead-in | 73 |  |
| utterances detected | 0 | of 73 |
| segments per utterance | 1 |  |
| VAD CPU per audio second | 0.75 | ms |

### B: VAD silero / LibriSpeech snr5

| Metric | Value | Unit |
|---|---|---|
| false starts in noise-only lead-in | 0 |  |
| utterances detected | 73 | of 73 |
| segments per utterance | 1.44 |  |
| VAD CPU per audio second | 7.302 | ms |

### A: VAD energy / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: white_noise | 1 | count |

### A: VAD silero / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: white_noise | 0 | count |

### A: VAD energy / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: pink_noise | 1 | count |

### A: VAD silero / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: pink_noise | 0 | count |

### A: VAD energy / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: hum_50hz | 1 | count |

### A: VAD silero / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: hum_50hz | 0 | count |

### A: VAD energy / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: keyboard_clicks | 0 | count |

### A: VAD silero / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: keyboard_clicks | 0 | count |

### A: VAD energy / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: cough_bursts | 3 | count |

### A: VAD silero / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: cough_bursts | 0 | count |

### A: VAD energy / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: v0.1_synthetic_speech_tone | 1 | count |

### A: VAD silero / synthetic non-speech

| Metric | Value | Unit |
|---|---|---|
| false starts: v0.1_synthetic_speech_tone | 0 | count |

### D: Piper TTS (en_US-ljspeech-medium)

| Metric | Value | Unit |
|---|---|---|
| first_audio_ms | 224.3 / 319.34 / 351.5 / 407.06 (n = 30) | ms |
| rtf | 0.09 / 0.09 / 0.09 / 0.12 (n = 30) | x |
| cancel_to_silence_ms | 10.32 / 10.46 / 10.59 / 10.8 (n = 30) | ms |

### D: voice to task / tiny.en/clean

| Metric | Value | Unit |
|---|---|---|
| wer | 0 | fraction |
| intent_accuracy | 1 | fraction |
| task_success | 1 | fraction |
| stt_ms | 721.69 / 793.02 / 884.9 / 884.9 (n = 12) | ms |
| speech_to_done_ms | 1551.02 / 1791.56 / 1797.69 / 1797.69 (n = 12) | ms |

### D: voice to task / tiny.en/snr10

| Metric | Value | Unit |
|---|---|---|
| wer | 0.1091 | fraction |
| intent_accuracy | 0.6667 | fraction |
| task_success | 0.6667 | fraction |
| stt_ms | 742.22 / 770.12 / 782.72 / 782.72 (n = 12) | ms |
| speech_to_done_ms | 1499.09 / 1768.07 / 1768.07 / 1768.07 (n = 8) | ms |

### D: voice to task / base.en/clean

| Metric | Value | Unit |
|---|---|---|
| wer | 0 | fraction |
| intent_accuracy | 1 | fraction |
| task_success | 1 | fraction |
| stt_ms | 1537.21 / 1603 / 1629.24 / 1629.24 (n = 12) | ms |
| speech_to_done_ms | 2351.11 / 2584.92 / 2612.59 / 2612.59 (n = 12) | ms |

### D: voice to task / base.en/snr10

| Metric | Value | Unit |
|---|---|---|
| wer | 0 | fraction |
| intent_accuracy | 1 | fraction |
| task_success | 1 | fraction |
| stt_ms | 1483.88 / 1621.82 / 1627.5 / 1627.5 (n = 12) | ms |
| speech_to_done_ms | 2385.97 / 2550.88 / 2560.65 / 2560.65 (n = 12) | ms |

### D: echo filter / near_dry

| Metric | Value | Unit |
|---|---|---|
| caught | 10 | of 11 |
| rejected_by_stt | 0 | of 11 |
| leaked | 1 | of 11 |
| leaked_would_commit | 1 | of 11 |

### D: echo filter / room

| Metric | Value | Unit |
|---|---|---|
| caught | 10 | of 11 |
| rejected_by_stt | 0 | of 11 |
| leaked | 1 | of 11 |
| leaked_would_commit | 1 | of 11 |

### D: echo filter / far_noisy

| Metric | Value | Unit |
|---|---|---|
| caught | 1 | of 11 |
| rejected_by_stt | 0 | of 11 |
| leaked | 10 | of 11 |
| leaked_would_commit | 10 | of 11 |

### D: echo filter

| Metric | Value | Unit |
|---|---|---|
| false rejections of user replies | 0 | of 242 pairs |

## Steps

Step CPU is not reported: before the sampler fix of 2026-12-20 it omitted the CPU of exited child processes, so `steps.json` under-reads CPU for subprocess steps. Peak memory was sampled while each step ran and is valid. In-process CPU figures (D-voice `resources`) are unaffected.

| Step | Exit | Duration (s) | Peak memory (MB, summed RSS of the tree) |
|---|---|---|---|
| A-e2e-synthetic | 0 | 1171.7 | 97.6 |
| A-e2e-browser | 0 | 1098.7 | 755.0 |
| A-isolation | 0 | 35.4 | 1770.1 |
| B-stt-tiny | 0 | 83.5 | 307.8 |
| B-stt-base | 0 | 147.1 | 558.1 |
| B-vad | 0 | 24.5 | 174.0 |
| D-voice | 0 | 134.9 | 618.0 |
| D-echo | 0 | 37.0 | 595.5 |
