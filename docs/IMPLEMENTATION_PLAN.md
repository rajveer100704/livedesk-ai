# LiveDesk AI — Implementation Plan

Written in Phase 0 (2026-12-19) and kept current. Spec: [`SPECIFICATION.md`](SPECIFICATION.md). Design:
`docs/ARCHITECTURE.md`. Live status: `PROJECT_STATUS.md`.

**Current position:** all phases (1–8) are done, followed by a final delivery
audit and release preparation. The first public release is v0.1.0. Defects found
along the way are C1–C27 in `PROJECT_STATUS.md`.

---

## 1. Repository assessment (historical: state at Phase 0)

This section records the state before any work started. For the current state,
see `PROJECT_STATUS.md`.

| Item | Finding |
|------|---------|
| Project directory | **empty** before Phase 0 (2026-12-19) |
| Git | **Not a repository.** No history. Global `user.name`/`user.email` **not configured** |
| Spec | The specification (1009 lines) was supplied from outside the project and copied verbatim into the repo root as `MASTER_PROMPT.md`. For publication it became `docs/SPECIFICATION.md`, with one personal sentence removed |
| Reusable code | None |

Files created in Phase 0: `MASTER_PROMPT.md` (copy; now `docs/SPECIFICATION.md`), `docs/ARCHITECTURE.md`,
`docs/DECISIONS.md`, `docs/IMPLEMENTATION_PLAN.md`, `PROJECT_STATUS.md`. Nothing was
overwritten or deleted.

## 2. Environment assessment (measured at Phase 0, 2026-12-19)

Historical. Since then:
* a project `.venv` has been created (D-002, D-021);
* Playwright and Chromium have been installed without sudo (D-028);
* PortAudio is still not installed.

| Resource | Value | Implication |
|----------|-------|-------------|
| Host OS | Windows 11 Home; WSL2 kernel 6.18.58.1 | Linux dev env; desktop capture constraints (R1) |
| Distro | Ubuntu 24.04.3 LTS | |
| CPU | AMD Ryzen 5 7530U, `nproc` = 4 visible to WSL | Keep CPU work (hashing/encoding) small and measured |
| RAM | ~4.8 GiB to WSL (host 7.3 GB), 2 GiB swap | No local LLMs. Chromium + Python is fine. Avoid PyTorch |
| Disk | ~904 GB free | Not a constraint |
| Python (WSL) | 3.12.3 system, **no pip**; `uv` 0.10.9 | Use uv-managed `.venv` (D-002) |
| Python (Windows) | 3.11, 3.13, 3.14 present (`py` launcher) | Option for a native-Windows capture adapter later |
| Node | v24 (nvm) | Not needed |
| Display | WSLg: `DISPLAY=:0`, `WAYLAND_DISPLAY=wayland-0` | Headed Chromium likely works. Unverified |
| Audio | WSLg PulseAudio server with `PulseAudioRDPSource` | A mic path may exist. **`libportaudio2` not installed** |
| Playwright | Not installed; no browsers cached | Needs download + possibly `install-deps` (sudo) |
| Docker | CLI present (Docker Desktop); daemon not responding | Not needed (D-018) |
| Python packages | None (no pip) | Everything goes into the project venv |

## 3. Implementation sequence

Each milestone ends with: tests green, docs updated and `PROJECT_STATUS.md` updated.
No commit was made, because Git commits were not authorised. The repository stays runnable at every step.

### Phase 1 — Core engine (offline, no devices) ✅
1.1–1.3b were approved first; 1.4–1.7 were completed in the continuous delivery run.

| # | Task | Exit criteria | Status |
|---|------|---------------|--------|
| 1.1 | **Toolchain bootstrap**: `pyproject.toml` (uv), `src/livedesk/__init__.py`, pytest + pytest-asyncio (strict) + hypothesis config, `Makefile` (`test`, `lint`, `typecheck`), `.gitignore` | ruff + mypy pass | ✅ (`.env.example` deferred until there is a variable to document) |
| 1.2 | `core/clock.py`: `Clock`, `MonotonicClock`, `FakeClock` | unit tests | ✅ |
| 1.3 | `core/frames.py` + `core/buffers.py`: frame metadata, `FrameSequencer`, `LatestFrameBuffer` | unit + Hypothesis tests for the I5 accounting invariant; 30 FPS→2 FPS simulation on FakeClock (TEST 2, unit level) | ✅ |
| 1.3b | `core/metrics.py`: counters, latency recorders, stage timer, canonical metric names (refinement 2) | unit tests | ✅ |
| 1.3c | Phase 1 audit: documentation consistency + source review | defects fixed with regression tests | ✅ (5 defects fixed, see `PROJECT_STATUS.md`) |
| 1.4 | `core/events.py`: event types + `EventRecorder` + bounded UI fan-out | unit tests | ✅ `EventBus` (sync publish, listeners, drop-oldest subscriptions) |
| 1.5 | `core/intent.py`: `IntentState`, `IntentManager`, committed version, provisional supersession, cancel hooks, `ExecutionGate` hold (D-007) | unit tests incl. partial ≠ final, false-positive release, max-hold timeout | ✅ incl. Hypothesis state machine (mutation-checked) |
| 1.6 | `core/state.py`: single-writer slices + `AppState.snapshot()` | unit tests | ✅ (+ `core/cells.py`, `safety/controller.py`) |
| 1.7 | `core/coordinator.py`: supervision, signals, stop event, ordered shutdown with timeouts; `core/logs.py` | integration test: dummy loops start/stop cleanly on stop event, on SIGINT and on a loop crash; no leaked tasks | ✅ supervised tasks, not TaskGroup (D-022); stdlib `logging` + redaction, no structlog |

### Phase 2 — Observation and audio ✅
2.1 ✅ `perception/fingerprint.py`: tiled 8×8 thumbnails, L∞ change rule (D-010 amended), change score, region fingerprint; `perception/encode.py`.
2.2 ✅ `adapters/screen/base.py` protocol; `adapters/synthetic.py` `SyntheticSurface` (capture **and** actions, z-ordered hit test, scriptable mutations); `sandbox/site.py` pages.
2.3 ✅ `pipelines/observe.py`: frame ids, change detection, adaptive interval, `poke()`, capture timeout, error streak → fatal, freeze detection, metrics.
2.4 ✅ MSS spike under WSLg (D-023: p50 3.6 ms at 1920×1080) → `adapters/screen/desktop.py` (extra `desktop`). The Playwright screenshot measurement is in Phase 4.
2.5 ✅ `adapters/audio/base.py` (chunk, bounded buffer with counted overflow, synthetic source, `SoundDeviceCapture` with injectable stream), `adapters/audio/vad.py` (`EnergyVAD`, D-024), `adapters/stt/base.py` (`ScriptedSTT`, D-025), `adapters/tts/base.py`.
2.6 ✅ `pipelines/listen.py` → `IntentManager`; dispatch is held at the moment VAD reports speech.

### Phase 3 — Inference ✅
3.1 ✅ `actions/schemas.py` (strict Pydantic union + `ActionProposal`), `actions/registry.py` (tool specs, base risk, catalogue).
3.2 ✅ `inference/parser.py` (incremental NDJSON; Hypothesis: any chunking yields identical actions, and truncation never yields a partial action).
3.3 ✅ `inference/base.py` (contract, errors, prompts), `inference/mock.py` (planner + latency profile + fault injection).
3.4 ✅ `pipelines/infer.py`: triggers, suppression of unchanged screens, early dispatch, cancellation on supersede or commit, first-token and total timeouts, bounded retries, no retry after partial delivery.
3.5 ✅ `inference/anthropic_adapter.py` (extra `anthropic`), offline-tested with a mocked transport (D-027).

### Phase 4 — Validation and execution ✅
4.1 ✅ `safety/risk.py` (allowlist + live-target risk classes), `safety/approvals.py`, `safety/audit.py` (hash chain), e-stop wiring (`safety/controller.py`).
4.2–4.3 ✅ `pipelines/execute.py`: bounded queue (the inference sink), purge by version, gate waits, live risk, approvals, freshness checks 2–7, atomic admission, timed and cancellable actuation, feedback and audit.
4.4 ✅ `adapters/browser.py` (Playwright, extra `browser`) + `sandbox/static/*.html`; `scripts/setup_browser.sh` (D-028).
4.5 ✅ TEST 4, 9, 10 at unit level (`test_execute.py`) and TEST 4, 9 with real Chromium (`tests/browser`, marker `browser`).

### Phase 5 — Integrated real-time demo ✅
5.1 ✅ `runtime.py` composition root wires all loops in the `Coordinator` (supersede → cancel inference; e-stop → executor, inference, approvals, audit; ordered shutdown). `livedesk demo` runs scripted voice scenarios with the mock model, no credentials.
5.2 ✅ `ui/` local console on the standard library (D-030): SSE stream, e-stop, approvals, mode switch, instruction box, live frame. Token, loopback and Host-header checks.
5.3 ✅ `tests/integration/test_runtime.py`: TEST 1, 3, 5, 6/7, 8, 9, 10 through the whole runtime. `test_ui.py`: UI over a real socket. The live microphone path exists (`SoundDeviceCapture`) but is untested here (no PortAudio). There is no real STT provider (D-025).

### Phase 6 — Benchmarks ✅
6.1 ✅ `evaluation/scenarios.py` (4 scenarios), `metrics.py` (named start/end events), `report.py` (JSON + Markdown + per-trial JSONL, environment metadata).
6.2 ✅ `evaluation/baseline.py`: a sequential agent on the same runtime parts (D-031).
6.3 ✅ `livedesk bench`: 30 paired, order-randomised trials after 2 warm-up pairs, on the synthetic surface and on real Chromium. Mock model, labelled as such. Real-model results: not run (no credentials).
Defects found by the benchmark and fixed before the reported run:
* C14: synthetic audio drift.
* C15: stale post-action frame.
* C16: the baseline died on a capture error.
* C18: the `inference.requests` counter was never incremented.
* C19: the baseline had no capture timeout, which invalidated the first full browser run. That run is kept under `benchmarks/results/superseded/`.
* C20: concurrent inference waited for a new frame after a rejected action.
* C21: browser close was unbounded and leaked the Playwright driver at shutdown.

C17 was found and fixed in Phase 7.

### Phase 7 — Optimisation (measurement-driven only) ✅
Event-loop lag probe, cProfile, per-frame cost micro-benchmarks (`scripts/profile_runtime.py`, results and conclusions in `docs/PERFORMANCE.md`). Optional OpenTelemetry exporter (`observability/otel.py`, D-032).

### Final delivery audit ✅
* Defects fixed: C22 (the UI token was exposed by the page), C23 (malformed
  headers caused a 500), C24 (unused TTS contract), C25 (UI URL not flushed),
  C26 (a browser test race).
* Security tests added: stale frame; approval for the wrong action id; FORBIDDEN in
  APPROVAL mode; API key absent from errors and SDK debug logs; a session persists
  nothing but the audit log.
* Benchmark results verified independently.

### Phase 8 — Final presentation ✅
README (setup, demo walkthrough, security model, limitations, trade-offs), ARCHITECTURE rewritten as built, PROJECT_STATUS, benchmark reports.

## 4. Technical risks

| ID | Risk | Likelihood / impact | Mitigation |
|----|------|--------------------|------------|
| R1 | **Screen capture under WSL2**: MSS cannot see the Windows desktop; WSLg grab behaviour unknown | High / High | D-003: Playwright/CDP capture of the sandbox is primary. Measure in 2.4. A native-Windows adapter is possible later |
| R2 | **Microphone in WSL**: needs `libportaudio2` (apt, sudo); WSLg RDP audio source latency and reliability unknown | Medium / Medium | Scripted transcript timelines for tests and benchmarks. Live mic is a demo path only. Test early in 2.5 |
| R3 | Playwright Chromium download (~hundreds of MB) and `install-deps` needing sudo | Medium / Medium | Ask approval before Phase 4. Browser tests behind a marker so the core suite stays offline |
| R4 | **Real-model latency may make sub-second impossible**: multimodal TTFT with an image is unknown until measured | High / Medium | Report honestly. Optimise what we control (overlap, suppression, early dispatch of the first complete action) |
| R5 | Provider streaming and structured-output semantics differ | Medium / Medium | Adapter normalises to `ModelEvent`. Verify docs per provider (D-017) |
| R6 | Flaky async timing tests | High if unmanaged / High | FakeClock, event-driven sync, stress tests isolated |
| R7 | Cancellation races let a stale action slip through | Medium / Critical | D-008 atomic admission re-check (no await between check and dispatch decision). Concurrency stress tests with randomised interleavings |
| R8 | Coordinate mismatch (device vs CSS px, DPI scaling) | Medium / High | Single coordinate convention, conversion in the adapter, bounds plus hit-test validation |
| R9 | Event-loop blocking (PNG/JPEG encode, hashing) | Medium / Medium | `to_thread` for heavy work, lazy encoding, loop-lag metric |
| R10 | Unfair benchmark (strawman baseline) | Medium / High (credibility) | Baseline shares the model, validator, adapters and change detection; it differs only in sequencing. Methodology documented |
| R11 | Memory pressure (4.8 GiB) with Chromium + frames | Low / Medium | Capacity-one buffer, downscaled fingerprints, headless option |
| R12 | Silero VAD pulling in PyTorch | Medium / Low | Energy VAD default; Silero optional via ONNX (verify) |
| R13 | Commits are the user's decision (not authorised in this work) | — | All work is left uncommitted in the working tree for review |

## 5. Initial test strategy

**Layers and markers (pytest).** As built: `tests/unit/`, `tests/integration/`,
`tests/stress/` (marker `stress`, opt-in) and `tests/browser/` (marker `browser`,
opt-in). There is no `live` marker: no real-provider tests exist, because no
credentials were available. The original plan was:
* `unit`: pure logic with fakes and FakeClock. Default, fully offline, target < 10 s total.
* `integration`: several components wired with fake adapters (whole coordinator with mock model + synthetic screen + scripted STT). Default, offline.
* `browser`: real Chromium via Playwright against `sandbox/`. Opt-in.
* `stress`: real-time and randomised concurrency (many intent bumps, 30 FPS producers, e-stop storms). Opt-in, run before each milestone.
* `live`: real providers and devices. Opt-in, needs env credentials. Never in CI.

**Techniques** (as built)
* Hypothesis property tests: frame-buffer accounting (I5), parser chunking and
  truncation (I3), and the intent state machine.
* Each invariant is asserted by named tests. The table is in
  `docs/ARCHITECTURE.md` section 9. The planned event-stream `InvariantChecker`
  was not built: per-invariant tests and mutation checks replaced it.
* Deterministic interleavings: fake adapters expose `asyncio.Event` checkpoints ("model has emitted half an action"), so tests can inject an interruption at an exact point. No sleeps.
* Leak checks: after shutdown, assert no pending tasks remain and all fake adapters were closed.

**Mapping to spec section 11**

| Spec test | Tests (as built) |
|-----------|------------------|
| 1 Normal request | `test_runtime::test_1_normal_request`, `browser::test_search_flow_in_real_chromium` |
| 2 Backpressure | `test_buffers(_property)`, `stress/test_buffer_realtime` (30 FPS vs 2 FPS, real time) |
| 3 Mid-sentence change | `test_runtime::test_3_…`, `test_intent`, `test_infer::test_new_intent_cancels_inflight_request`; benchmark `interruption` |
| 4 Stale UI click | `test_execute::test_stale_click_under_new_modal_is_rejected`, `browser::test_stale_click_under_modal_in_real_chromium`; benchmark `stale_modal` |
| 5 Unchanged screen | `test_runtime::test_5_…`, `test_infer::test_unchanged_screen_suppresses_inference` |
| 6 Partial stream | `test_parser`, `test_runtime::test_6_and_7_…`, `test_infer::test_truncated_stream_…` |
| 7 Model timeout | `test_runtime::test_6_and_7_…`, `test_infer` retries, `test_baseline` |
| 8 Audio interruption | `test_runtime::test_8_cough_…`, `test_listen` (synthetic audio + scripted STT only) |
| 9 Dangerous action | `test_safety`, `test_execute` (approval, approval-id, forbidden), `test_runtime::test_9_…`, `browser::test_dangerous_click_denied_…` |
| 10 Emergency stop | `test_runtime::test_10_…`, `test_execute::test_emergency_stop_…`, UI `test_controls_drive_the_runtime` (no dedicated stress test) |

## 6. Exact first implementation task (✅ done 2026-12-19)

**Task 1.1 + 1.2 + 1.3: toolchain bootstrap, `Clock`/`FakeClock`, and `LatestFrameBuffer` with its tests.**

Why this first:
1. **It is the dependency root.** Every loop timestamps through `Clock`, and the observe and inference loops meet at `LatestFrameBuffer`. Nothing else can be tested deterministically without `FakeClock`.
2. **It encodes the hardest bounded-resource invariant** (spec principles 2 and 3, TEST 2) in roughly 100 lines that can be verified fully with property tests, before any concurrency between loops exists.
3. **It needs no external devices, network or heavy packages.** It proves the toolchain (uv, pytest-asyncio strict mode, Hypothesis, ruff, mypy) on this machine at low risk.
4. **It leaves a working repository**: a green test suite that later phases extend.

Dependencies actually added (approved): dev-only `pytest`, `pytest-asyncio`,
`hypothesis`, `ruff`, `mypy`. `pydantic` was proposed here but deliberately **not**
installed because nothing in Phase 1 uses it (D-019).

## 7. Next task

See the phase ledger in `PROJECT_STATUS.md`.
