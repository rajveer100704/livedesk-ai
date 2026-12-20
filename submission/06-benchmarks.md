# 6. Benchmarks: methodology, results and statistics

**Run:** `benchmarks/results/v0.2/runs/20261220T1055Z-526396d44/`
* **Code:** commit `526396d44c2078934f16e6aa7abdee993c2357d6`, a clean tree.
* **Time:** 2026-12-20, 10:55–11:58 UTC.
* **Machine:** AMD Ryzen 5 7530U, 4 logical CPUs, 4.8 GB, WSL2. CPU only.

**Files in the run:**
* `REPORT.md`: every table;
* `SUMMARY.json`: 244 headline values, each with the raw file and key it came from;
* `MANIFEST.json`: the SHA-256 of every raw file;
* `provenance.json`: versions, seeds, the dataset and the command.

**Verification:** `tests/unit/test_benchmark_claims.py` re-reads every headline
from its raw source and recomputes the end-to-end summaries from the raw trials.
A falsified headline, an edited raw file and a stale summary were each caught
(mutation-checked on a copy of the run).

## Categories (kept separate)

| | Category | Run here? |
|---|---|---|
| A | Synthetic / deterministic: scripted audio events, the **mock planner (not AI)**, the synthetic GUI or real headless Chromium on local sandbox pages | yes |
| B | Recorded human speech: LibriSpeech dev-clean, 73 utterances, CC BY 4.0, sha256-pinned | yes |
| C | Real microphone with a person | **no**: owner action |
| D | Local STT/TTS engines in the loop, on **synthetic (Piper) speech** | yes |
| E | Real paid model | **no**: not authorised |
| F | Real cloud deployment | **no**: not deployed |

No cost per task is reported, because no paid provider was used. The mock's token
counts are simulated and stay in the raw files.

## Statistics

* **Percentiles:** P50 / P90 / P95 / P99 by nearest rank (the same rule as the
  runtime's own metrics).
* **Small samples:** with n < 100, **P99 is the sample maximum**; read it as such.
* **Latencies:** taken over successful trials.
* **Architecture ablation:**
  * paired, with the arm order randomised within each pair (seed 20261219);
  * both arms in a pair share the mock model's seed (1000 + pair);
  * 2 warm-up pairs discarded;
  * 30 pairs (synthetic) or 20 (Chromium) per scenario.
* **Other evaluations:** one pass over the corpus or command set (B, D), or 6
  alternating repetitions (isolation).

## A. End to end, and the architecture ablation

The mock planner's configured model latency is TTFT 350 ms, 120 ms per action and
±50 ms jitter. These figures measure LiveDesk's pipeline around a model, not a
model.

**Task success:** **400 of 400 trials** succeeded (240 synthetic, 160 Chromium,
across both arms and all 4 scenarios), with 0 failures.

**Incorrect actions** (synthetic surface, which records what each click hit;
wrong-target clicks plus obsolete actions executed after a correction):

| Scenario | Sequential | Concurrent |
|---|---|---|
| single click, multi-step search | 0 | 0 |
| interruption | **90 of 150 actions (60%)**: all 3 obsolete actions in every trial | 14 of 84 (16.7%): 0.47 obsolete actions per trial |
| stale modal | **30 of 180 (16.7%)**: one click per trial lands on the modal | **0** |

This is the architecture's main safety effect:
* In the concurrent arm, a correction cancels queued old-intent actions.
* In the concurrent arm, admission-time hit-testing catches a click made stale by
  the modal.
* The remaining 0.47 obsolete actions per trial are admitted in the ~60 ms
  before the VAD fires: the documented barge-in window (README, Limitations).

**Speech end to first action, sequential minus concurrent** (paired difference,
ms; positive means concurrent is faster):

| Scenario | Synthetic P50 / P90 / P95 / P99 (n=30) | Chromium P50 / P90 / P95 / P99 (n=20) |
|---|---|---|
| single click | 2.8 / 5.5 / 6.7 / 7.7 | 71.9 / 90.7 / 96.4 / 96.4 |
| multi-step search | **234.3** / 290.2 / 290.5 / 303.8 | **288.0** / 346.1 / 354.5 / 366.2 |
| interruption | **234.8** / 289.2 / 291.2 / 302.4 | **315.6** / 365.8 / 367.2 / 374.1 |
| stale modal | −0.1 / 3.7 / 6.0 / 6.2 | 75.7 / 88.1 / 94.6 / 129.3 |

**Reading:**
* Streaming dispatch helps most when the plan has several actions: the first
  action no longer waits for the whole plan.
* It makes no difference for a one-click plan on the synthetic surface.
* On Chromium the concurrent arm also gains about 70 ms on single actions: it
  already holds a fresh frame, where the sequential arm takes one before planning.

**Selected absolute latencies, concurrent arm, ms** (P50 / P95 / P99):

| Metric | Synthetic | Chromium |
|---|---|---|
| Speech end → first action, multi-step | 904.8 / 944.7 / 952.9 | 933.7 / 965.7 / 1000.5 |
| Task completion, multi-step | 1502.1 / 1639.1 / 1673.0 | 1817.6 / 3754.0 / 3772.5 |
| Barge-in: correction → first new action | 905.6 / 951.5 / 952.9 | 921.7 / 961.1 / 990.4 |
| Browser action execution (pooled actions) | — | 12.9 / 86.6 / 127.2 (multi-step, n=60) |

**The +1.9 s Chromium completion tails** (for example a P95 of 3,754 ms) are the
known capture stall across a page load, recovered by the 2 s capture timeout. It
happens in both arms (README, v0.1). Inference was never cancelled in these
scenarios: the corrections arrive after the first plan's request has finished.

## A. Ablation: browser isolation per session (3 sessions, 6 repetitions each)

| Mode | Memory added, PSS (P50) | Summed RSS (overstates) | First session ready (P50) | Later sessions ready (P50) | First screenshot (P50) |
|---|---|---|---|---|---|
| `context` (shared Chromium) | **335 MB** | 793 MB | 881 ms | **95 ms** | 75 ms |
| `process` (Chromium each) | **575 MB** | 1,701 MB | 869 ms | **898 ms** | 91 ms |

* **PSS** splits shared pages between the processes that use them. The RSS sum
  counts Chromium's shared memory once per process; v0.1's D-037 figures (757 /
  1,631 MB) were RSS sums and overstate the cost.
* **Process isolation** costs about 80 MB more per session and about 0.8 s more to
  start each later session.

## B. Recorded human speech (LibriSpeech dev-clean, 73 clips, 481 s of audio)

**STT ablation by model size** (faster-whisper, int8, 2 threads, beam 1, whole
clips):

| Model | WER | RTF | Latency per clip, ms (P50 / P90 / P95 / P99) |
|---|---|---|---|
| `tiny.en` | 11.48% | 0.155 | 924 / 1,210 / 1,739 / 2,372 |
| `base.en` | **9.13%** | 0.284 | 1,674 / 2,030 / 2,940 / 8,918 |

The `base.en` P99 is the 29 s clip. Latency scales with clip length, because whole
clips are transcribed.

**VAD ablation, energy versus Silero.** Each clip has a 0.5 s noise-only lead-in,
so a start in the lead-in is a false start by construction.

| Condition | Energy: false starts / detected (of 73) | Silero: false starts / detected (of 73) |
|---|---|---|
| clean | 0 / 73 | 0 / 73 |
| 10 dB SNR white noise | **67 / 6** | 0 / 73 |
| 5 dB SNR | **73 / 0** | 0 / 73 |

Segments per utterance in clean speech: energy 1.88, Silero 1.23.
* The energy VAD splits utterances, and in noise it fires on the noise itself.
* Silero holds up.
* This is why Silero is the default for real audio (D-034).

## D. Local speech engines (synthetic Piper speech; no microphone, no speaker)

**Piper TTS** (`en_US-ljspeech-medium`, 6 prompts × 5 repetitions):
* **First audio:** P50 224 ms, P95 352 ms, P99 407 ms.
* **Barge-in, `cancel()` to silence:** P50 10.3 ms, P99 10.8 ms. This is
  LiveDesk's cancel path plus one 10 ms step of the silent test sink; a real
  device's buffering is not included.

**Voice command to completed task:**
* 12 commands, Piper speech → faster-whisper → the full runtime → the expected page
  heading;
* noise is added white noise;
* the planner is the mock.

| STT / audio | WER | Intent accuracy | Task success | STT ms P50 / P95 | Speech → done ms P50 / P95 |
|---|---|---|---|---|---|
| tiny.en, clean | 0.0% | 12/12 | 12/12 | 722 / 885 | 1,551 / 1,798 |
| tiny.en, 10 dB | 10.9% | **8/12** | **8/12** | 742 / 783 | 1,499 / 1,768 |
| base.en, clean | 0.0% | 12/12 | 12/12 | 1,537 / 1,629 | 2,351 / 2,613 |
| base.en, 10 dB | 0.0% | 12/12 | 12/12 | 1,484 / 1,628 | 2,386 / 2,561 |

**Finding:** a mis-heard command is executed faithfully. The four tiny.en failures
at 10 dB were:
* "show me today's news" → "Show me today's videos.", which matched no page, so
  nothing was done;
* "search for machine learning courses" → "surfed from machine learning courses.",
  which matched no intent;
* "search for cheap flights to lisbon" → a search for "keep flights to Lisbon";
* "search for python tutorials" → a search for "pipe and tutorials".

The two wrong searches ran. They are reversible, but the agent does not confirm
what it heard.

**Echo filter** (11 spoken approval prompts through a simulated acoustic path;
whether each transcript reaches the intent manager):

| Path | Caught or rejected | Leaked |
|---|---|---|
| near, dry | 10 | 1 |
| room (20 dB, 0.3 s RT60) | 10 | 1 |
| far, noisy (10 dB, 0.5 s RT60) | 1 | **10** |

* 0 of 242 user replies were falsely rejected.
* Half duplex, the default, ignores speech during prompts entirely. Full duplex
  without headphones is unsafe on far, noisy paths.

**Run-to-run variance (category D):**
* Piper's synthesis is non-deterministic: three syntheses of one sentence gave
  three different lengths.
* So D results vary between runs. An earlier run of the echo evaluation (kept in
  `benchmarks/results/v0.2/echo/`) leaked 7 of 11 on the far, noisy path, not 10.
* A harness smoke run had tiny.en at 10 dB at 10 of 12 tasks, not 8.
* Treat single-run D figures as indicative. Repeated runs would be needed for
  intervals.

## Resources

The run's per-step CPU figures are **not valid**: the sampler omitted the CPU of
exited child processes. That is fixed after this run, and `REPORT.md` explains it.
Peak memory, sampled while each step ran, is valid:
* the 3-session isolation step peaked at 1,770 MB (summed RSS);
* the Chromium end-to-end step at 755 MB;
* `base.en` at 558 MB.

## Reproduce

See [10-reproduce.md](10-reproduce.md).

## Earlier results

`benchmarks/results/{synthetic,browser}/` hold the v0.1 baseline (2026-12-19), and
`benchmarks/results/v0.2/{stt,vad,echo}/` the first v0.2 evaluation runs. Neither
recorded a commit; they are kept, not replaced.
