# PROJECT_STATUS

Last updated: 2026-12-20 (release preparation).

**Current status:** all phases (0–8) of the project specification are implemented, and
each passed its exit gate. The first public release is **v0.1.0**, under the
Apache-2.0 licence.

## Phase ledger
| Phase | Status | Gate evidence |
|-------|--------|---------------|
| 0 assessment, architecture, plan | done, approved with 3 refinements | `docs/ARCHITECTURE.md`, `DECISIONS.md`, `IMPLEMENTATION_PLAN.md` |
| 1 core engine (clock, frames, buffer, metrics, events, intent + barge-in, state, coordinator, timeouts, logging) | done | `test_clock`, `test_frames`, `test_buffers(_property)`, `test_metrics`, `test_events`, `test_intent` (Hypothesis state machine), `test_state`, `test_coordinator`, `test_timeouts`, `stress/` |
| 2 observation + audio | done | `test_perception`, `test_synthetic_surface`, `test_observe`, `test_audio`, `test_listen`, `test_desktop_capture` (real-display capture passed) |
| 3 inference | done | `test_parser`, `test_infer`, `test_anthropic_adapter` (offline, mocked transport) |
| 4 validation + execution + safety | done | `test_safety`, `test_execute` (incl. admission races), `tests/browser` (real Chromium) |
| 5 integrated runtime, demo, UI | done | `integration/test_runtime.py` (TEST 1, 3, 5, 6/7, 8, 9, 10), `integration/test_ui.py` (real socket) |
| 6 benchmarks | done | `integration/test_baseline.py`, `benchmarks/results/{synthetic,browser}/` |
| 7 optimisation + observability | done | `docs/PERFORMANCE.md`, `benchmarks/results/profile/`, `test_otel.py` |
| 8 final docs | done | README, ARCHITECTURE, DECISIONS, IMPLEMENTATION_PLAN, PERFORMANCE, this file |
| final delivery audit | done | C22–C26 fixed; security tests added (stale frame, approval id, forbidden in approval mode, key leak, persistence); docs reconciled |

## Defects found and fixed
Every fix has a regression test. "Mutation-checked" means the test was run against
the code with the fix removed and failed there.

| # | Phase | Defect | Fix | Regression test |
|---|-------|--------|-----|-----------------|
| C1 | 1.5 | Expired intent holds never published `dispatch.released` | `_release` publishes when holds were removed and none remain | `test_intent.py` |
| C2 | 1.5 | Hypothesis invariants silently not running (the method name clashed with Hypothesis internals). A mutation removing the `superseding` admission check went undetected | renamed to `intent_invariants_hold`; added a time-passes rule | `test_intent.py::IntentMachine` (mutation now caught) |
| C3 | 1.7 | A `TaskGroup` coordinator hangs forever on a loop that ignores cancellation, which blocks e-stop shutdown | supervised tasks with a per-loop cancel timeout and abandonment (D-022) | `test_coordinator.py` |
| C4 | 2.1 | dHash fingerprint: random bit flips on flat noisy tiles | 8×8 thumbnail L∞ rule (D-010) | `test_perception.py::test_small_noise_is_ignored` |
| C5 | 2.1 | dHash fingerprint missed ten typed characters | same | `test_perception.py::test_small_typed_text_detected` |
| C6 | 2.3 | `with_timeout` swallowed the caller's cancellation, so the full suite hung in 2 of 6 runs | `cancel_and_drain` via `asyncio.wait` | `test_timeouts.py` (mutation-checked), `stress/test_observe_cancellation.py` |
| C7 | 3.4 | Inference waiting for a post-action frame was never woken when it arrived; the agent stalled after an action with no visible effect | wake on `frame.captured` while waiting | `test_infer.py` (mutation-checked) |
| C8 | 3.4 | A hold that expired without `tick()`, or was shortened by speech end, never re-woke inference | timed recheck at the earliest deadline; wake on `speech.ended` | `test_infer.py` (mutation-checked) |
| C9 | 3.4 | A retry after a mid-plan stall re-proposed queued actions (double click) | never retry a partially delivered plan | `test_infer.py` (mutation-checked) |
| C10 | 4.3 | The executor awaited the actuation via `asyncio.shield`: an e-stop or adapter exception **killed the execution loop** | `asyncio.wait`, and a guarded loop body (`INTERNAL_ERROR`) | `test_execute.py` (mutation-checked) |
| C11 | 4.3 | The executor's gate was not woken when speech end shortened a hold | wake on `speech.ended` | `test_execute.py` (mutation-checked) |
| C12 | 4.3 | (coverage gap) Removing the atomic intent re-check at admission was not caught | race tests that change the intent during validation | `test_execute.py` (mutation-checked) |
| C13 | 4.1 | Clicking *into* a password field was SENSITIVE because of its label | keywords escalate only non-editable controls; typing stays FORBIDDEN | `test_safety.py` |
| C14 | 6 | Synthetic audio drifted ≈220 ms behind its timestamps per utterance, because relative sleeps accumulated overshoot | pace to absolute deadlines | `test_audio.py::test_synthetic_source_does_not_drift_in_real_time` (mutation-checked) |
| C15 | 6 | Frames were stamped after fingerprinting, and inference accepted a frame whose capture *started* before the last action finished. It replanned from the pre-action screen (≈0.7 s and 3 wasted proposals in ≈20% of search trials) | stamp at grab return; gate on capture start | `test_infer.py::test_frame_whose_capture_straddles_an_action_is_not_used` (mutation-checked) |
| C16 | 6 | Baseline: a `CaptureError` ("page navigated during capture" on Chromium) **killed the sequential agent** | a failed cycle is reported and retried | `test_baseline.py` (2 tests, mutation-checked) |
| C17 | 7 | Browser capture decoded the JPEG and made a redundant RGB copy **on the event loop** (lag P99 7.5 ms, max 70 ms, 3 stalls > 20 ms) | decode in `to_thread`; skip the copy when already RGB → P99 2.8 ms, max 14 ms, 0 stalls | `tests/browser` asserts RGB; profile in `docs/PERFORMANCE.md` |
| C18 | 7 | The `inference.requests` counter was never incremented by the concurrent loop | increment before `inference.started` | `test_infer.py::test_unchanged_screen_suppresses_inference` |
| C19 | 6 | Baseline: `capture()` had **no timeout**. A Chromium screenshot stalled across the page load after Enter, so the agent waited until the 25 s trial deadline. This failed 28 of 90 multi-step browser baseline trials in the first full run, which was therefore invalid | 2 s capture bound, the same as the concurrent observer; the timeout becomes a `CaptureError` and the cycle retries | `test_baseline.py::test_capture_hang_times_out_and_the_next_cycle_recovers` (mutation-checked) |
| C20 | 6 | Concurrent inference treated a **rejected** action (e.g. old-plan actions dropped as `STALE_INTENT` when a correction commits) like one that changed the screen. It then waited for a newer frame, up to one observe interval: ≈300 ms in interruption recovery | only executed or failed actions gate on a post-action frame | `test_infer.py::test_rejected_actions_do_not_make_inference_wait_for_a_new_frame` (fails on the old code) + `test_failed_action_still_requires_a_post_action_frame` |
| C21 | 6 | `PlaywrightSurface.close()` awaited `browser.close()` unbounded. In 4 of 256 browser trials it took over 5 s, the coordinator's shutdown hook cancelled it, and the Playwright **driver subprocess leaked** ("Event loop is closed" warnings at exit) | Chromium close bounded at 2 s; the driver is always stopped in `finally`, which also terminates a browser that did not close | `tests/browser/test_browser_e2e.py::test_close_is_bounded_and_always_stops_the_driver` (checks `/proc` for leaked processes; mutation-checked) |
| C22 | audit | **Security:** the UI served its page, with the session token embedded, to any client that could reach loopback; only the Host header was checked. Any local process could read the token and approve actions. The module docstring also claimed the token was printed in the URL; it was not | the page requires the token in its URL and does not embed it; `livedesk ui` prints the tokenised URL, which is never logged; `Referrer-Policy: no-referrer` | `test_ui.py::test_page_needs_the_token_and_malformed_requests_get_4xx` + `test_page_state_and_frame` (mutation-checked) |
| C23 | audit | UI: a negative or non-numeric `Content-Length`, or a header block over the stream limit, raised inside the handler: a 500 and a logged traceback instead of a 4xx | validate `Content-Length` (400); cap headers at 8 KiB and catch `LimitOverrunError` (431) | same test (mutation-checked) |
| C24 | audit | `adapters/tts` was imported nowhere, yet its docstring said the agent spoke approval prompts | `pipelines/announce.AnnounceLoop`: approval, done and e-stop prompts through the TTS contract; user speech cancels them; TTS faults are isolated. Opt-in via `RuntimeConfig.tts`; on in the CLI demo with `RecordingTTS` | `tests/unit/test_announce.py` (4 tests); `test_runtime.py::test_9` asserts the prompt (wiring mutation-checked) |
| C25 | audit | `livedesk ui` printed its URL without flushing: with stdout piped (a log file, a supervisor), the URL stayed in the buffer until exit | `print(..., flush=True)` | `test_ui.py::test_cli_prints_the_tokenised_url_immediately_when_piped` (subprocess; mutation-checked) |
| C26 | audit | Test race: `test_search_flow_in_real_chromium` queried `#title` as soon as the URL changed. The URL changes at navigation *commit*, before the new DOM exists, so the query occasionally found nothing (1 failure in the final verification) | wait, bounded, for the element itself; the assertions are unchanged | the test itself; 5 consecutive browser-suite passes |
| C27 | release prep | `scripts/setup_browser.sh`: (a) its `uv sync --extra browser` was an *exact* sync, which uninstalled the other extras, so the Claude-adapter, OTel and desktop tests were then silently skipped; (b) it failed on macOS (no `ldd` under `set -e`), on Ubuntu ≤ 22.04 (`libasound2t64` missing) and on non-apt distributions, without guidance | `uv sync --inexact`; skip the library check outside Linux; pick `libasound2t64` or `libasound2`; arm64 triplet; clear instructions without apt | No automated test (shell script). Verified with ShellCheck (clean), by `make setup-browser` here with all 4 extras still installed, and by a fresh-clone run |

The Phase 1 audit also found and fixed 5 earlier defects: `FakeClock` moving
backwards, zero-ns sleeps parking forever, frame loss on a metric error, the image
payload in `Frame.__repr__`, and a percentile rounding error. See the History section.

## Test results
Final verification, 2026-12-19. Each command was run separately; the exit codes are
real.

| Command | Exit | Result |
|---------|------|--------|
| `uv run ruff check .` | 0 | All checks passed |
| `uv run ruff format --check .` | 0 | all files already formatted |
| `uv run mypy` (strict) | 0 | no issues in 100 source files |
| `uv run pytest` (default: unit + integration) | 0 | 259 passed, 7 deselected (opt-in) |
| `uv run pytest -m stress` | 0 | 2 passed |
| `uv run pytest -m browser` (real Chromium) | 0 | 5 passed (also 5 consecutive repeats after the C26 fix) |
| `uv run pytest tests/integration` | 0 | 20 passed |
| `make check` (lint + typecheck + all tests) | 0 | 266 passed |
| `make test-all` | 0 | 266 passed; no Chromium or driver process left afterwards |

No test is skipped or marked xfail. A test that needs credentials or hardware
(a real Claude call, a microphone) does not exist rather than being skipped. Those
paths are listed as unvalidated below.

Demos run on the final code (exit 0):
* `livedesk demo --scenario interrupt`: the v1 click was rejected `STALE_INTENT`
  when v2 committed, and the task completed;
* `livedesk demo --scenario danger --approve approve --surface browser`: an
  approval was requested and spoken through the TTS contract, then approved, and
  the task completed;
* `livedesk ui`: the tokenised URL printed while running; `GET /` without the
  token returned 403; the page body does not contain the token.

## Benchmark results
Sources: `benchmarks/results/synthetic/` (third run) and
`benchmarks/results/browser/` (fourth run, after C21).
* 30 measured pairs per scenario after 2 warm-up pairs; arm order randomised;
  shared model seed per pair;
* **480 of 480 measured trials succeeded**;
* the statistics were recomputed independently from `trials.jsonl`: counts,
  pairing, seeds and nearest-rank P50/P90/P95 all match `comparison.json`.

**Mock model and synthetic audio:** see the README for the full tables and what
this does and does not show. The headline, P50 speech-end → first action:

| Scenario | Synthetic seq → conc | Chromium seq → conc |
|---|---|---|
| single click | 912 → 906 ms | 996 → 922 ms |
| multi-step search | 1154 → 906 ms | 1241 → 928 ms |
| interruption | 1154 → 905 ms; recovery 928 → 905 ms | 1256 → 923 ms; recovery 1021 → 921 ms |
| stale modal | 1152 → 1148 ms | 1204 → 1154 ms |

**Sub-1-second (P95):**
* met by the concurrent arm for single-click, multi-step and interruption on
  both surfaces;
* not met for stale modal (a replan is needed);
* the baseline meets it only for the synthetic single click.

**Caveats:**
* While the browser trials from interruption pair 5 to stale-modal pair 2 ran
  (58 trials, 4 of them warm-ups), short test commands ran intermittently
  alongside, each under 5 s. The paired,
  randomised order spreads any slowdown across both arms.
* Chromium capture stalls (recovered by the 2 s timeout) cause ~+1.9 s tails in
  both arms. Tracing confirmed that each slow trial had a capture timeout.

Superseded runs are kept, with READMEs explaining why, in
`benchmarks/results/superseded/`.

## Known limitations
* **Model:** benchmarks and demos use the deterministic mock model. No real Claude
  call has been made: there are no credentials. The Claude adapter is tested only
  against a mocked transport.
* **Audio:** synthetic waveforms through the real `EnergyVAD`, and `ScriptedSTT`.
  No microphone has been tested: PortAudio is not installed (assumption A4 is
  unverified). No streaming STT provider is integrated (D-025). Silero VAD (A3) is
  not implemented.
* **Surfaces:**
  * the browser surface drives only the private sandbox site;
  * desktop capture (`mss`) works, but desktop actuation is deliberately not
    implemented, because it would mean unrestricted host control.
* **Barge-in residual:** the VAD's 60 ms onset debounce lets an action admitted
  in that window run after the correction began (0.5–0.7 per interruption trial;
  traced: 13 of 14 were admitted in the window, 1 was in flight, 0 after
  detection).
* **Chromium capture stall** across page loads (headless, WSL2): recovered by
  the 2 s bound in both arms. The root cause in Chromium was not investigated
  further.
* **TTS:** prompts go through the contract to `RecordingTTS`; no audio is played.
* **Speculative planning** on stable partial transcripts is designed for (D-007)
  but not implemented. The speech-end → first-action floor is VAD hangover
  (400 ms) + STT final (150 ms) + model TTFT.
* **Incorrect-action metric:** needs ground truth that only the synthetic GUI
  records. It is reported as "None" on Chromium.
* **Test infrastructure:**
  * `FakeClock` does not virtualise `asyncio.timeout` or `wait_for`; the code uses
    `core/timeouts.with_timeout` instead (D-020).
  * `FakeClock`'s settle depth is 32 hops.
* **Metrics:** `LatencyRecorder` keeps the first 100,000 samples and reports
  `truncated=True` beyond that. Several components are single-threaded by contract.
* **Audit log:** tamper-evident, not tamper-proof.
* **Browser on WSL2 without sudo:** Chromium's missing system libraries are
  extracted into `.local-libs/` by `scripts/setup_browser.sh`. `LD_LIBRARY_PATH`
  is set only for the browser process.

## Open items
* **Optional, needs credentials or hardware:**
  * a real-model benchmark (`--model anthropic`; paid API usage);
  * real microphone testing (PortAudio and a device);
  * an STT provider choice.

## History
* **Phase 0** (2026-12-19): repository and environment inspection, architecture,
  plan and decisions. Approved with three refinements: barge-in (D-007),
  observability from Phase 1 (D-014) and non-global execution locking (D-008).
* **Phase 1** (2026-12-19): core primitives, followed by an audit that found 5
  defects:
  * `FakeClock`: overlapping `advance()` could move time backwards, and a 0-ns
    sleep parked forever;
  * `LatestFrameBuffer` lost a frame on a metric error;
  * `Frame.__repr__` included the image payload;
  * `nearest_rank_percentile` had a float rounding error (p7 of 100 gave rank 8).

  All were fixed with tests. Then tasks 1.4–1.7 (C1–C3).
* **Continuous delivery run** (2026-12-19, authorised to proceed through all
  phases without per-phase approval; never commit or push): Phases 2–8, with
  defects C4–C27 as above. Dependencies were added only where the roadmap needed
  them:
  * core: numpy, pillow, pydantic;
  * extras: mss, anthropic, playwright, opentelemetry-sdk.

  See D-014, D-019, D-023, D-027, D-028 and D-032.
* **Benchmark history:** the first full 30-pair run was invalid because of C19.
  It is kept in `benchmarks/results/superseded/run1-before-C19/`, with a README,
  and is not cited. A second run was stopped when C20 was found. The third run's
  synthetic results are the reported ones. Its browser part (0 failures) was
  superseded by C21, a shutdown leak, and is kept in
  `benchmarks/results/superseded/run3-browser-before-C21/`. The reported browser
  results come from a fourth run on the final code.
* **Release preparation** (2026-12-20):
  * hygiene review of all 144 publishable files;
  * a local Windows path and the names of unrelated private projects removed
    from `docs/IMPLEMENTATION_PLAN.md`;
  * `setup_browser.sh` made portable and non-destructive (C27);
  * the README restructured;
  * the whole workflow verified from a fresh export of the publishable files.

  The user chose Apache-2.0 (copyright: Rajveer Singh Saggu); `LICENSE` and `NOTICE`
  were added. `MASTER_PROMPT.md` was published as `docs/SPECIFICATION.md`, with
  one sentence of personal context removed.
  GitHub Actions CI (`.github/workflows/ci.yml`: lint, types, core, stress and
  real-Chromium tests, demos, build, core-only install) and a static project site
  (`site/`, deployed to GitHub Pages by `.github/workflows/pages.yml`) were added.
