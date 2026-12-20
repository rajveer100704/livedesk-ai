# LiveDesk AI — Architecture (as built)

Status (2026-12-19): Phases 0–8 are implemented. This document describes the code as
it is. Rationale for each choice is in `docs/DECISIONS.md` (D-xxx). Measured
performance is in `benchmarks/results/*/REPORT.md`. Spec: [`SPECIFICATION.md`](SPECIFICATION.md).

---

## 1. Goal in one sentence

Cut the time from *user intent* to the *first safe, validated action* by running
observation, listening, inference and execution concurrently, while ensuring that
no stale, partial, unpermitted or superseded action is *admitted* for execution
(section 9). Admission cannot recall what is already under way: an action admitted
before speech is detected (~60 ms VAD onset) or already sent to the browser, and the
few milliseconds between the live hit-test and the click, are documented residual
windows (D-008, README "Limitations").

The latency target matters less than the correctness invariants (section 9).

---

## 2. Process and runtime model

```
                 ┌──────────────────── one Python process, one asyncio event loop ────────────────────┐
 screen grab ───►│ ObserveLoop ──fingerprint (thread)──► LatestFrameBuffer (capacity 1, replace)       │
 (adapter;       │      ▲ poke(expect_change)                    │ peek_latest()                         │
  thread for mss)│      │                                        ▼                                       │
 audio device ──►│ ListenLoop: chunk → EnergyVAD → STT ──► IntentManager (versioned intent, holds)      │
 (callback ring) │                                           │  supersede hook        │ committed v        │
                 │                                           ▼                        ▼                    │
                 │                              InferenceLoop ── stream NDJSON ──► ActionProposal(v, frame,  │
                 │                              (one request in flight;            region fingerprint)     │
                 │                               cancel on new version)              │ submit               │
                 │                                                                   ▼                      │
                 │   SafetyController ─ e-stop ─►  ExecutionLoop: queue → gate → live risk → approval →     │
                 │   (mode, latch)                 fresh view → freshness checks → ATOMIC ADMISSION →       │
                 │                                 actuation task (per-surface slot, timeout, cancellable)  │
                 │                                      │                                                   │
                 │                                      ▼  ComputerActionAdapter (Playwright sandbox page /  │
                 │                                          synthetic GUI)                                   │
                 │ EventBus (append-only timeline, sync listeners)   AuditLog (hash-chained JSONL)           │
                 │ MetricsRegistry (raw-sample latencies, counters)  UI server (stdlib HTTP + SSE)           │
                 │ Coordinator: supervised tasks, ordered shutdown, signal handling                         │
                 └───────────────────────────────────────────────────────────────────────────────────────────┘
```

* **One asyncio event loop owns all state.** Threads exist only at the edges: the
  `mss` grab, fingerprinting and JPEG encoding (`asyncio.to_thread`), and the
  PortAudio callback (`call_soon_threadsafe` into a bounded ring). They never touch
  state.
* **Composition root:** `livedesk.runtime.Runtime` builds every component for one
  session from a `RuntimeConfig` and wires the hooks (section 5.5). There are no
  module-level mutable globals.
* **Supervision:** `core/coordinator.py` runs each loop as an explicitly supervised
  task, not inside a `TaskGroup` (D-022), so a loop that ignores cancellation cannot
  hang shutdown.

---

## 3. Shared state: single-writer cells

`core/cells.py`: a `StateCell[T]` holds one frozen dataclass. `claim_writer(name)`
may be called **once** and returns the only `Writer`. Everyone else reads with
`get()`. Under asyncio a reference swap is atomic, so no locks are needed.
Execution holds no global lock. The only mutual exclusion is the per-surface
actuation slot.

| Cell | Writer | Contents |
|---|---|---|
| `screen` | ObserveLoop | last frame id/time, last change frame, change score, capture health |
| `audio` | ListenLoop | mic active, speech flag, chunks, overflows |
| `intent` | IntentManager | committed version and text, partial text, superseding flag, holds with deadlines |
| `agent` | InferenceLoop | status, request id, requests, suppressed, cancelled, TTFT, task_done_version |
| `execution` | ExecutionLoop | queued, executed, rejected, last result/latency, results_seq |
| `safety` | SafetyController | mode, e-stop latch and reason, dispatch_blocked |
| `lifecycle` | Coordinator | phase, failures |

`AppState.snapshot()` returns one consistent plain-data view (used by the UI).

---

## 4. Core primitives (`src/livedesk/core/`)

* **Clock** (`clock.py`): `MonotonicClock` and `FakeClock` (deadline-stepping
  `advance`, D-020). All durations are monotonic ns. `timeouts.py` provides
  fakeable `with_timeout` and `cancel_and_drain`, which never swallow the caller's
  cancellation (defect C6).
* **Frames** (`frames.py`): `FrameMeta(frame_id, capture_started_ns, captured_at_ns,
  size, surface)`. `captured_at_ns` is when the grab returned, before any
  post-processing (C15). `SurfaceIdentity(kind, id, locator)`: the browser
  identity includes a navigation counter, so a navigation changes the identity.
* **LatestFrameBuffer** (`buffers.py`): capacity one with replacement. The producer
  never blocks. Invariant `received == consumed + dropped + pending` (I5).
* **EventBus** (`events.py`): `publish()` is synchronous and appends a typed `Event`
  (kind, `t_ns`, seq, intent_version, correlation ids, data) to the session
  timeline, then calls listeners synchronously. `subscribe()` gives bounded,
  drop-oldest queues for lossy consumers (UI SSE). Benchmarks compute every metric
  from this timeline.
* **Metrics** (`metrics.py`): counters and raw-sample latency recorders with exact
  nearest-rank percentiles. Canonical names are in `Stage` / `Count`.
* **Logging** (`logs.py`): stdlib `logging`, a JSON formatter and a filter that
  redacts secret-looking keys (D-014 amended: no structlog).

---

## 5. The four loops (`src/livedesk/pipelines/`)

### 5.1 ObserveLoop (`observe.py`)
Capture → fingerprint (offloaded) → change detection → `buffer.put`. The interval
adapts: `min_interval_s` (1/30 s) after a change or a `poke(expect_change=True)` from
the executor, backing off to `max_interval_s` (0.5 s) after
`stable_frames_before_backoff` identical frames. Capture timeouts and error streaks
publish `capture.fault`. Too many in a row raise `CaptureFailedError`. A "freeze"
(expected change that never shows) is reported.
Change detection (`perception/fingerprint.py`, D-010 amended): 16×16 tiles, each an
8×8 box-filtered thumbnail. A tile changes if any thumbnail cell differs by more
than 12 levels (L∞). The same structure gives **region fingerprints** for freshness
checks.

### 5.2 ListenLoop (`listen.py`)
`AudioSource → EnergyVAD → StreamingSTT → IntentManager`. The sources are
`SoundDeviceCapture` (real microphone, optional) and `SyntheticAudioSource`
(scripted waveforms paced to absolute deadlines: C14). `EnergyVAD` uses an
adaptive noise floor, a 60 ms onset and a 400 ms end-silence. It reports the
timestamp of the last voiced chunk, not the decision time. STT is a contract.
`ScriptedSTT` is the deterministic implementation used for demos and benchmarks
(D-025).

**Intent and barge-in** (`core/intent.py`, D-007):
1. VAD onset → a synchronous `SPEECH` hold. From that instant nothing is admitted.
2. A diverging partial transcript → *superseding*: supersede hooks cancel in-flight
   inference, queued proposals are held, a `SUPERSEDE` hold is added, and the version
   is **not** bumped.
3. Final transcript → commit (`version += 1`) or, for fillers and repeats, resume.
   Holds carry deadlines, so a cough or a lost final transcript never deadlocks (the
   hold is shortened to `final_grace_s` after speech ends).

### 5.3 InferenceLoop (`infer.py`)
* **Trigger:** wakes on intent commit, screen change, action results, hold release
  and e-stop reset. `_ready()` returns a frame only if:
  * the intent is actionable and not held;
  * the task is not done;
  * no proposal of the current version is still outstanding in the executor;
  * the frame **started** capturing after the last action that touched the screen
    finished (C15). Executed and failed actions count; rejected ones never actuated
    and do not (C20);
  * the key `(version, last_change_frame_id, results_seq)` differs from the last
    request's. Otherwise the request is suppressed and counted (TEST 5).
* **One request at a time.** A commit of a newer version cancels it.
* **Streaming:** `ModelAdapter.stream()` yields `TextDelta`/`StreamDone`.
  `NdjsonActionParser` turns only complete, schema-valid lines into actions (TEST 6).
  Each action becomes an `ActionProposal` immediately (`make_proposal`), carrying:
  * the intent version;
  * the source frame id and capture time;
  * the surface identity;
  * the region fingerprint of the targeted element's bbox;
  * the expected label.

  It is submitted to the executor while the model is still generating (early
  dispatch).
* **Robustness:** first-token and total timeouts, bounded retries with backoff,
  parse issues published, and a partially delivered plan is never retried (C9).
* **Providers:** `DeterministicMockModel` (rule-based planner, latency profile,
  fault injection) and `AnthropicModel` (optional extra, D-027; needs credentials,
  not exercised against the live API here).

### 5.4 ExecutionLoop (`execute.py`)
It is the inference loop's `ProposalSink`: `submit()` deduplicates, drops stale
intent versions and bounds the queue. For each actuating proposal, in order:
1. **Gate**: wait (do not reject) while dispatch is held or the intent is
   superseding.
2. **Live risk**: hit-test the live surface at the click point (or read the focused
   element), then `safety/risk.assess`. FORBIDDEN → rejected.
3. **Approval**: needed for SENSITIVE actions, and for every action in APPROVAL
   mode. It is a broker future with a timeout; a timeout counts as a denial. After
   approval the loop re-gates.
4. **Fresh view**: a frame whose content is at most 0.6 s old (it pokes the observer
   if needed).
5. **Freshness checks** (section 6).
6. **Atomic admission**: one synchronous block with no `await`. It re-checks the
   e-stop, mode and dispatch block; the intent verdict (version, superseding, holds);
   that the frame has not moved past the validated view with a changed target region;
   and that the surface slot is free. It then takes the slot and creates the
   actuation task.
7. **Actuation**: under a timeout, awaited with `asyncio.wait` so cancellation and
   errors stay contained (C10). Outcomes: executed, timeout, adapter error, or
   cancelled (e-stop).
8. **Feedback**: state, events (`action.executed` carries the kind, expected label
   and source capture time), the audit record, and `on_actuated` → observe poke.

`emergency_stop()` is synchronous: it purges the queue and cancels the actuation
task. A command already sent to the browser may still take effect; this is bounded
by the action timeout.

### 5.4b AnnounceLoop (`announce.py`, optional)
* Speaks short status prompts through the `StreamingTTSAdapter` contract:
  "Approval needed: …", "Done." and "Emergency stop.".
* User speech (`speech.started`) cancels the prompt being spoken and drops queued
  ones. This is barge-in for the agent's own voice.
* A TTS failure is logged and never stops the agent.
* It is enabled by `RuntimeConfig.tts`. The CLI demo uses `RecordingTTS`, because
  no TTS engine is integrated (D-025). It is off in benchmarks.

### 5.5 Runtime wiring (`runtime.py`)
* The intent supersede hook → `inference.cancel_inflight`.
* The e-stop runs these handlers synchronously, in order: execute (purge and cancel
  the actuation), inference cancel, approvals denied, audit entry.
* Coordinator `before_cancel`: block dispatch. `after_cancel`: close the surface
  (browser) and the audit log.
* The executor's `on_actuated` and `request_view` → `observe.poke`.
* `RuntimeConfig.architecture = "sequential"` replaces the three agent loops with
  the benchmark baseline (`evaluation/baseline.py`), keeping everything else the
  same. The baseline bounds each capture at 2 s, like the observer, and also bounds
  each model call and action. A failed cycle retries from a new screenshot (C16, C19),
  so the baseline is not a strawman that dies on faults the concurrent loops tolerate.

---

## 6. Stale-action prevention

| # | Check (where) | Rejection |
|---|---|---|
| 1 | intent version == committed, nothing superseding (submit + admission) | `STALE_INTENT` |
| 2 | source frame age ≤ 20 s (approval waits included) | `STALE_FRAME` |
| 3 | surface identity unchanged (page id + navigation counter) | `SURFACE_CHANGED` |
| 4 | point inside the viewport | `OUT_OF_BOUNDS` |
| 5 | region fingerprint of the target bbox in the fresh view vs the source frame | `TARGET_CHANGED` |
| 6 | live hit-test finds an element with the expected label | `TARGET_NOT_FOUND` / `TARGET_OCCLUDED` |
| 7 | the element is enabled; typing has a focused editable element | `TARGET_DISABLED` / `NO_FOCUS` |
| 8 | at admission, the latest frame has not changed the region since validation; if it has (or a hold appeared), validate again, up to 3 tries | `UNSTABLE_VIEW` |

A newer frame does **not** invalidate a proposal by itself. Only a change in the
target region, the surface identity or the live hit-test does. A rejection is
recorded and becomes model feedback (history), which triggers a replan.

---

## 7. Safety model (`src/livedesk/safety/`)

* **Tools:** only registered actions exist (`actions/schemas.py`): click, type_text,
  press_key (allowlisted keys), scroll, navigate, wait (≤ 5 s), done. There is no
  shell, file or code tool.
* **Risk** (`risk.py`, D-029): it is computed from the live target. FORBIDDEN:
  typing into password or payment fields; leaving the URL allowlist; script,
  `file:` or `data:` URLs. SENSITIVE: delete, send, pay, buy and submit-like
  controls; non-search form submits; secret-looking text. SAFE: everything else.
* **Modes:** `OBSERVE_ONLY` (no actuation), `APPROVAL` (every actuating action),
  `CONTROLLED_AUTONOMOUS` (SENSITIVE only).
* **E-stop** (`controller.py`): a latched flag with synchronous handlers. Only an
  explicit reset clears it. Available from the UI button and SIGINT/SIGTERM (CLI).
* **Audit** (`audit.py`): JSONL with a SHA-256 chain and fsync per record.
  `livedesk verify-audit` checks it. Tamper-evident, not tamper-proof.
* **Browser sandbox** (`adapters/browser.py`, D-028): private origin served by
  request interception; **every other request is aborted**; no downloads; fresh
  context.
* **UI** (`ui/server.py`, D-030):
  * binds to 127.0.0.1 only and checks the Host header (anti DNS-rebinding);
  * requires a per-session token on every request, **including the page itself**
    (C22). The page reads the token from its own URL, which `livedesk ui` prints;
    the token is never logged;
  * caps bodies at 4 KiB and headers at 8 KiB. A malformed `Content-Length` gets
    400 (C23).
  * Since v0.2 (C24), page-derived text reaches the DOM only via `textContent`.
    The page carries a CSP that allows only its own inline `<script>` and
    `<style>` blocks, pinned by SHA-256 hash, with `default-src 'none'` and
    `frame-ancestors 'none'`.
* **Privacy:** frames and audio stay in memory. Nothing is persisted except the
  audit log (actions and decisions, no pixels).

---

## 8. Lifecycle and shutdown

`Coordinator.run()` starts the loops plus a watch loop (deadline or stop condition)
and optional extras (UI). A stop comes from `request_stop`, a signal, a loop
failure beyond its restart policy, or the e-stop in the sequential baseline. On
stop: block dispatch → cancel loops (bounded wait; unresponsive loops are reported)
→ close the surface (Chromium close bounded at 2 s, then the Playwright driver is
always stopped: C21) and the audit log. Integration tests assert that no task is
left behind.

---

## 9. Correctness invariants (all enforced and tested)

| Invariant | Enforced in | Tests |
|---|---|---|
| I1 action runs only if its version is committed *at admission* | `_admission` | `test_execute` race tests, `test_runtime::test_3` |
| I2 nothing runs under e-stop / OBSERVE_ONLY | `_admission`, e-stop handler | `test_execute`, `test_runtime::test_10`, UI tests |
| I3 nothing from incomplete or invalid model output | `NdjsonActionParser` | `test_parser` (Hypothesis chunking) |
| I4 SENSITIVE needs an approval for that action id | `_process` + broker | `test_execute`, `test_runtime::test_9`, browser test |
| I5 frame buffer accounting, O(1) memory | `LatestFrameBuffer` | `test_buffers` (property tests) |
| I6 one actuation per surface | slot in `_admission` | `test_execute` |
| I7 every rejection/cancel has one structured reason | `_reject`, `_failed` | `test_execute`, audit tests |
| I8 nothing admitted while held or superseding | `IntentState.admission_rejection` | `test_intent`, `test_execute` |

---

## 10. Measurement model

Every metric is computed by `evaluation/metrics.py` from the event timeline, so
both architectures are measured by the same code. Definitions (start and end
events) are printed in every report. The main ones:

| Metric | Start | End |
|---|---|---|
| speech-end → first action | `speech.ended.speech_end_ns` (end of the last voiced chunk) | first actuating `action.executed` of that version |
| frame → first action | that action's `source_captured_at_ns` | same |
| task completion | speech end of the last utterance | `task.completed` of the final version |
| interruption recovery | speech end of the correction | first actuating action of the new version |
| TTFT / completion | `inference.started` | `inference.first_token` / `inference.completed` |

---

## 11. Repository layout

```
src/livedesk/
  core/        clock, timeouts, frames, buffers, metrics, events, cells, state, intent,
               coordinator, logs, geometry
  perception/  fingerprint (tiles, regions), encode (JPEG/PNG for the model)
  adapters/    screen/ (base, desktop mss), audio/ (sources, VAD), stt/, tts/,
               computer.py (action contract), synthetic.py (in-process GUI),
               browser.py (Playwright sandbox)
  actions/     schemas (tools, ActionProposal), registry (risk catalogue)
  inference/   base (contract, prompts), parser (NDJSON), mock, anthropic_adapter
  pipelines/   observe, listen, infer, execute, announce (optional TTS prompts)
  safety/      risk (+ permissions), approvals, audit, controller (modes, e-stop)
  sandbox/     site.py (synthetic pages), static/ (HTML for the browser surface)
  evaluation/  baseline (sequential agent), scenarios, metrics, report, bench
  ui/          server.py (HTTP + SSE), page.html
  runtime.py   composition root          cli.py  livedesk demo | ui | bench | verify-audit
tests/         unit/ integration/ stress/ (opt-in) browser/ (opt-in, real Chromium)
benchmarks/results/<surface>/  REPORT.md comparison.json trials.jsonl (generated)
scripts/setup_browser.sh       Chromium + project-local libraries, no sudo
```
