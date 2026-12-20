# Design Decisions (ADR log)

Format: context → decision → consequences. Status values: `proposed`, `accepted`
(after user review), `superseded`.

**2026-12-19:** The user approved Phase 0. All decisions below are **accepted**.
D-007, D-008 and D-014 were revised per the user's refinements. D-019–D-021 were
added during Phase 1, and D-014/D-020 were amended by the Phase 1 audit.

**Accepted ≠ implemented.** Implemented so far: D-002, D-004, D-005, D-014 (metrics
part only), D-019, D-020 and D-021. Every other decision is an accepted design that
has no code yet. Unverified assumptions and open questions are listed at the end
of this file.

---

### D-001 — `src/` layout with one `livedesk` package
**Status:** accepted
**Context:** Spec section 13 proposes top-level `core/`, `pipelines/`, `actions/`, ...
packages. Generic top-level names like `core` clash easily, and a flat layout lets
tests import uninstalled code by accident.
**Decision:** Use `src/livedesk/<subpackage>` with the same subpackages as the spec.
Rename `apps/desktop/` to `cli.py` plus `adapters/` (capture and audio are adapters).
Add `perception/` for fingerprinting and change detection, which has no home in the spec.
**Consequences:** Tests run against the installed package. The structure maps one to
one onto the spec for reviewers.

### D-002 — Python 3.12 managed by `uv`
**Status:** accepted (amended in Phase 1)
**Context:** WSL has system Python 3.12.3 without pip. `uv 0.10.9` is installed.
**Decision:** Use a project-local `.venv` created by uv, `requires-python >=3.12`, and
a committed `uv.lock`. Do not touch system Python. Amended from `>=3.11` to `>=3.12`
so the code can use PEP 695 generics (`class Frame[P]`), matching the user's
"compatible with Python 3.12" constraint.
**Consequences:** Installs are reproducible. 3.12 gives `TaskGroup`,
`asyncio.timeout` and a faster `asyncio`.

### D-003 — Primary surface: a Playwright-controlled sandbox browser
**Status:** accepted
**Context:** The dev environment is WSL2 (WSLg). An X11/Wayland grab (MSS) inside WSL
can see at most WSLg-hosted Linux windows, **not** the Windows desktop. This is
unverified on this machine and will be tested in Phase 2. The spec also requires
initial actions to be confined to a local sandbox.
**Decision:** The canonical observe and act surface is a Chromium page driven by
Playwright that serves local `sandbox/` pages. The primary `ScreenCaptureAdapter` for
it uses Playwright/CDP screenshots, so frames and actions share one coordinate system
and one `SurfaceIdentity`. `MssScreenCapture` is a second adapter for native
desktops. DXcam (Windows-only) and the desktop action adapter come later and are
disabled by default.
**Consequences:** The demo and benchmarks are reproducible inside WSL. Window
identity, occlusion hit-testing and semantic locators become reliable. CDP screenshot
latency must be measured (Phase 2). If it is too slow, use screencast frames
(`Page.startScreencast`, to be verified against current CDP docs).

### D-004 — Injectable clock; deterministic async tests
**Status:** accepted
**Decision:** Use a `Clock` protocol with `MonotonicClock` and `FakeClock`. Tests
synchronise on events and fake time, never on wall-clock `sleep`. Stress tests that
need real time live in `tests/stress` behind a marker.
**Consequences:** No flaky timing assertions in the default test run. One
deliberate exception: `test_monotonic_clock_is_non_decreasing_and_sleeps` performs a
real 10 ms sleep to test `MonotonicClock` itself, asserting ≥ 9 ms.

### D-005 — Custom `LatestFrameBuffer`, not `asyncio.Queue`
**Status:** accepted
**Status note:** implemented in Phase 1 (`core/buffers.py`).
**Decision:** Use a capacity-one mailbox. `put` replaces and never blocks; `get()`
waits for an unconsumed frame and takes the newest; `get_nowait()` and
`peek_latest()` never wait; `close()` wakes waiters. It counts received, consumed
and dropped frames, and `received == consumed + dropped + pending` always holds.
(The Phase 0 sketch named a `get_newer_than(id)` method. The implemented `get()`
replaces it, because ids strictly increase, so the pending frame is always newer
than the last consumed one.)
**Consequences:** The producer is never blocked, memory is O(1), and dropped-frame
accounting is exact (TEST 2).

### D-006 — Audio: bounded ring, overflow is a visible fault
**Status:** accepted
**Decision:** The PortAudio callback writes to a bounded ring (10 s initially). On
overflow it counts the loss and emits an `AudioOverflow` event. Silent dropping is
not allowed.

### D-007 — Barge-in: pause on VAD, provisional update on partials, commit on final
**Status:** accepted (revised per user refinement 1)
**Context:** Cancelling on every VAD onset would make coughs and "um"s abort valid
plans. Never pausing would let an action execute while the user is saying "stop".
Waiting for the final transcript before cancelling wastes the time the partial
transcripts already give us.
**Decision:** There are three levels (ARCHITECTURE section 4.7):
1. A VAD onset **immediately** holds new dispatch admission (synchronous, before any await).
2. A diverging **partial transcript** marks a provisional supersession: obsolete
   inference is cancelled and the queue is purged, but the committed intent version
   is unchanged.
3. The **final transcript** commits `intent_version += 1` if the instruction changed.
   Otherwise it clears the provisional state, releases the hold and re-plans if
   needed. A max-hold timeout guards against a lost final transcript.
Admission requires the action's version to equal the committed version, no pending
supersession, and no hold (I1, I8). An outdated instruction therefore can never
execute.
**Trade-off:** a false-positive divergence costs one cancelled model call and a replan.
Never a wrong action.

### D-008 — Correctness enforced at an atomic admission step; no global execution lock
**Status:** accepted (revised per user refinement 3)
**Decision:** Safety checks are split by cost:
* Slow, I/O-bound checks (approval wait, browser hit-test revalidation) run **with no
  lock held**.
* The final **admission** (e-stop, mode, gate, committed version, pending supersession,
  revalidation still current, per-surface slot free → mark `DISPATCHING`) is one
  synchronous block with no `await`. Under asyncio that is atomic without a lock.
* Actuation holds only a **per-surface actuation slot**, which serialises conflicting
  UI actions on one surface. Nothing global.
* E-stop is synchronous (latch, hold, purge) and then cancels the actuation and
  inference tasks. It never waits for a lock, so it stays responsive during
  long-running actions.
Task cancellation and queue purging remain optimisations. Admission is the safety
mechanism.
**Consequences:** I1, I2, I4, I6 and I8 hold even if cancellations race. A residual
window remains: a browser command already sent before an e-stop may complete. It is
bounded by the per-action timeout and documented as a known limitation.

### D-009 — Streamed actions framed as NDJSON + Pydantic
**Status:** accepted
**Decision:** The model contract is one JSON action object per line. The parser emits
an action only for a complete line that validates against the registered schema. A
malformed line produces a `ParseError` event and is never executed. Providers with
native tool-call streaming may skip the text parser by yielding `ActionComplete`.
**Consequences:** The parser is simple and property-testable (Hypothesis: arbitrary
chunking of a valid stream yields identical actions, and truncation never yields a
partial action).

### D-010 — Change detection: tiled thumbnails with Pillow + NumPy; OpenCV not by default
**Status:** accepted, implemented (Phase 2), **amended**
**Decision:** Downscale to grayscale and split into a G×G tile grid (G = 16). Each
tile keeps an 8×8 area-averaged thumbnail. A tile has changed if any thumbnail cell
moved by more than 12 grey levels (L∞). A global change score and per-region
fingerprints come from one computation. OpenCV is added only if profiling shows a
need.
**Amendment (Phase 2):** The original design used a 64-bit dHash per tile plus a
mean check. Tests showed two defects:
* flat tiles with ±2 noise flipped hash bits at random (false change);
* ten characters typed into a search box kept every gradient sign (missed change).

The L∞ thumbnail rule fixes both. Regression tests cover them
(`tests/unit/test_perception.py`).
**Consequences:** The install stays light (spec section 12). One mechanism serves
TEST 4 and TEST 5.

### D-011 — Freshness = region fingerprint + hit-test, not frame age alone
**Status:** accepted
**Decision:** See ARCHITECTURE section 6. A newer frame invalidates a proposal only
if the target region changed or the target is occluded or missing.

### D-012 — Safety: registered tools only; default `OBSERVE_ONLY`; hash-chained audit
**Status:** accepted
**Decision:** There is no generic "run code/shell" tool. The allowlist defaults to
the sandbox origin. The desktop adapter is off by default. The audit log is
tamper-evident (hash chain). We do not claim it is immutable.

### D-013 — UI: FastAPI + Server-Sent Events single-page dashboard
**Status:** superseded by D-030 (the UI was built on the standard library, with no FastAPI)
**Context:** A native overlay is awkward from WSL. A web page opens in the Windows
browser through localhost forwarding.
**Decision:** The UI is a FastAPI app with an SSE state stream, an e-stop button
(POST), approval buttons and a mode switch. It shows the status fields from spec
section 9. It binds to 127.0.0.1 only.

### D-014 — Observability built into core interfaces from Phase 1; OpenTelemetry later
**Status:** accepted (revised per user refinement 2)
**Decision:** Phase 1 ships `core/metrics.py` with no dependencies: counters, raw-sample
latency recorders with exact nearest-rank percentiles, and a clock-injected
`stage()` timer. It also fixes the canonical `Stage` / `Count` names for observe,
inference, action and end-to-end metrics, so later phases plug in rather than invent
names. Frame metadata carries capture start and end timestamps, and the frame
buffer reports received, consumed and dropped counts plus frame age at consume. The
event timeline (`EventRecorder`, Phase 1.4) and logging follow.
**Amended (Phase 7):** logging uses the standard library (`core/logs.py`: a JSON
formatter plus secret redaction). structlog added no benefit that justified a
dependency. The OpenTelemetry exporter is D-032.
Only stages that complete normally become latency samples. Failed and cancelled
stages are counted in `<name>.failed` and `<name>.cancelled`, so failures can never
make latency look better.
**Why raw samples, not histograms:** benchmark P50/P90/P95 must be exact and
reproducible. Percentiles are nearest-rank values computed with exact rational
arithmetic. Storage is bounded (`max_samples`). Beyond the cap the statistics
describe only the first N samples, and `truncated=True` reports that. It is never
hidden.

### D-015 — Benchmark inputs are scripted timelines; mock and real results reported separately
**Status:** accepted
**Decision:** Scenarios are declarative: a sandbox page, a transcript timeline
(with optional recorded audio), UI mutations at set offsets and a success oracle. The
baseline and the concurrent agent use the same `ModelAdapter` instance config. With
the mock model, latency comes from **configured** distributions. Mock results show
architectural overlap only and are labelled "mock-model functional results". They
are never presented as real-world speedups.

### D-016 — VAD and STT: lightweight defaults, heavy options optional
**Status:** accepted — verify in Phase 2
**Decision:** The default VAD is energy/threshold based with no ML dependency. Silero
VAD is an optional extra, using ONNX runtime if available rather than PyTorch, to be
verified. Streaming STT goes through the adapter. The concrete provider is chosen in
Phase 2/5 after reading current official docs. A scripted STT fake comes first.

### D-017 — Real model provider chosen in Phase 3, after reading official docs
**Status:** accepted
**Decision:** No provider-specific code until Phase 3. For each candidate, verify
image input, streaming, structured or tool output, cancellation behaviour and
current model ids from official docs. Record the findings here before writing the adapter.

### D-018 — No Docker for core
**Status:** accepted
**Context:** The Docker CLI is reachable from WSL but no daemon answered during
inspection (Docker Desktop not running).
**Decision:** Nothing in the core or test path needs containers.

### D-019 — Frame metadata as frozen slotted dataclasses; Pydantic deferred
**Status:** accepted (Phase 1)
**Context:** Frames are created at up to 30 FPS by our own code. They are not parsed
from untrusted input.
**Decision:** `FrameMeta`, `Frame[P]` and `SurfaceIdentity` are `@dataclass(frozen=True,
slots=True)` with `__post_init__` validation. The image payload is excluded from
`repr`, equality and hashing (`field(repr=False, compare=False)`), so logging a frame
never dumps pixels and unhashable payloads never break hashing. This was found and
fixed in the Phase 1 audit. Pydantic will be added in Phase 3 for
model, action and tool schemas, where untrusted model output is parsed. It was not
installed in Phase 1 because nothing used it.

### D-020 — FakeClock: deadline-stepping advance with bounded settle
**Status:** accepted (Phase 1)
**Decision:** `advance()` jumps to each pending deadline in order, wakes those sleepers
(each observes `now == deadline`), then yields `settle_iterations` (default 32) times
before the next step. asyncio runs ready callbacks FIFO and there is no real I/O, so
runs are deterministic. The settle depth is an explicit, adjustable assumption, not
idle detection, because asyncio exposes no public "loop is idle" API.
Overlapping `advance` calls raise `RuntimeError`. Without that guard, a shorter
advance finishing last moved time backwards (found and fixed in the Phase 1 audit).
**Consequences:** Tests such as the 30 FPS → 2 FPS scenario can assert **exact** frame
ids, take times and drop counts.
**Limitations:** (1) If a woken task needs more ready-callback hops than the settle
depth before it sleeps again, it sees later timestamps. The result is deterministic
but different from a real loop. (2) `asyncio.timeout`, `wait_for` and `call_later`
use the real loop clock and are **not** virtualised. Components from task 1.4 onward
that need testable timeouts must implement them on the injected `Clock`.

### D-021 — Tooling and test policy
**Status:** accepted (Phase 1), implemented
**Decision:** ruff with rule sets E, F, W, I, B, UP, ASYNC, RUF, SIM and PT, except
PT018 (compound asserts are allowed; pytest shows both operands on failure).
mypy `--strict` over `src` and `tests`. pytest runs with `--strict-markers`,
`--strict-config` and `filterwarnings = error`, so leaked tasks, unawaited coroutines
and resource warnings fail the run. pytest-asyncio is in strict mode. Real-time
tests carry the `stress` marker and are excluded by default (`make test-stress`,
`make test-all`). Test layers are directories (`tests/unit`, `tests/stress`). No
`unit` or `integration` markers exist yet.

### D-022 — Coordinator supervises plain tasks, not a `TaskGroup`
**Status:** accepted, implemented (task 1.7)
**Decision:** The coordinator creates one task per loop and supervises them itself.
On stop it cancels each loop and waits at most `loop_cancel_timeout_s` per loop. A
loop that ignores cancellation is *abandoned* and reported as `unresponsive` in
`RunOutcome`. Shutdown hooks also have timeouts.
**Why not TaskGroup:** `TaskGroup.__aexit__` waits for every child forever. One
loop that swallows `CancelledError`, or blocks in a non-cancellable await, would
hang shutdown, and with it the emergency stop. A test covers this case.
**Consequence:** An abandoned task may keep running until the process exits. This
is reported, never hidden. Loops with internal children (e.g. `ListenLoop`) still
use a `TaskGroup` internally, because their children are cooperative and owned.

### D-023 — Real desktop capture via `mss`, as an optional extra
**Status:** accepted, implemented (Phase 2)
**Decision:** `DesktopCapture` uses `mss` (`uv sync --extra desktop`). It is not a
core dependency, because the safe default surface is the sandbox browser (D-003).
All grabs, the handle's creation and its close run on one dedicated thread, because
X11 handles are thread-bound.
**Evidence (A1 resolved):** In this WSL2 environment, `mss` grabs the WSLg/RDP
display at 1920×1080: p50 3.6 ms, p90 12.3 ms over 30 grabs. It sees the WSLg
display, not the Windows desktop.

### D-024 — VAD: energy-based default; Silero not implemented
**Status:** accepted, implemented (Phase 2)
**Decision:** `EnergyVAD` uses an RMS threshold with an adaptive noise floor. It
debounces with `start_ms = 60` and a hangover of `end_silence_ms = 400`. The reported
end of speech is the end of the last voiced chunk, not the detection time. Silero VAD
(A3) is **not** implemented: it needs onnxruntime and a model download, and with no
microphone here its accuracy could not be validated. The `VAD` protocol is the seam
for adding it.
**Known limitation:** A cough of 60 ms or more starts "speech" (a test documents
this). The barge-in hold deadlines (D-007, Q3) bound the cost to one short pause.

### D-025 — STT/TTS: contracts plus deterministic implementations; no real provider
**Status:** accepted, implemented (Phase 2)
**Decision:** `StreamingSTTAdapter` mirrors real streaming STT: audio in, partial
and final events out asynchronously. `ScriptedSTT` reveals a scripted utterance word
by word in proportion to the speech audio received, then emits the final a fixed
latency after end of utterance. An utterance scripted as `None` (a cough) yields no
transcript. No real STT or TTS provider is integrated, because every candidate needs
credentials or a large local model. Everything that claims "voice" in tests and
benchmarks therefore means **synthetic audio + scripted STT**.
TTS prompts are spoken through the contract by `pipelines/announce.AnnounceLoop`,
added in the final audit, when the module was found unused. Here they go to
`RecordingTTS`, which records them; no audio is played.

### D-026 — No desktop *actions*
**Status:** accepted
**Decision:** Only the sandbox browser (and the synthetic surface) accepts actions.
Desktop control would mean unrestricted host modification, which the brief forbids.
Desktop capture (observe only) is allowed.

### D-027 — Inference: NDJSON over plain text, Pydantic validation, Claude adapter as an extra
**Status:** accepted, implemented (Phase 3)
**Decision:**
* The model writes one JSON action per line, as plain text. This is not native tool
  use, because tool-call inputs arrive only when a block completes (or, with eager
  streaming, unvalidated). A line can be validated and dispatched the moment its
  newline arrives, even while the model is still writing the next one.
* `pydantic>=2.9` (core dependency) validates each line against a strict
  discriminated union (`extra="forbid"`, bounded values, an allowlist of keys, no
  control characters). It also generates the tool catalogue for the prompt. The
  stdlib alternative would need a hand-written validator and schema generator.
* Runtime metadata (intent version, source frame, surface, target-region
  fingerprint) lives in `ActionProposal`. The model never supplies it.
* Real provider: `AnthropicModel` (extra `anthropic`, SDK 1.17). Settings:
  `claude-opus-5-5` by default; `output_config.effort="low"`, because short plans
  make latency dominate; adaptive thinking left at the model default; server-side
  refusal fallbacks (`fallbacks: "default"`); a cached system prompt. SDK retries
  are disabled, so the inference loop is the only place retries happen. It was
  tested offline through the real SDK with a mocked HTTP transport. **It has never
  made a real call: no credentials were available.**
* The mock model (`DeterministicMockModel`) plans from the element list sent with
  the frame, which is the same list a real model receives as text. It does not read
  pixels. It never sees the live surface, so stale-UI conditions arise as they would
  with a real model.
* A plan that was partly delivered is **never retried**. Its actions are already
  queued, so a retry would duplicate them; the next cycle re-plans from the screen
  after they ran (defect C9).

### D-028 — Browser sandbox: Playwright, request-intercepted private origin, project-local libraries
**Status:** accepted, implemented (Phase 4)
**Decision:**
* `PlaywrightSurface` (extra `browser`) serves `livedesk/sandbox/static` from
  `http://sandbox.livedesk.test` by request interception, with no server and no port.
* It **aborts every request to any other origin**. That is defence in depth behind
  the risk allowlist: even page JavaScript cannot reach the network.
* Settings: a fresh context, no downloads, service workers blocked, and
  `device_scale_factor=1`, so screenshot pixels equal CSS pixels.
* Each capture also returns an element snapshot of id-bearing elements (role,
  label, bbox, state) for the model.
* The executor hit-tests the live page with `elementFromPoint` and never trusts that
  snapshot.
* Chromium's missing system libraries (NSS, NSPR, ALSA) were not installed with
  sudo. They came from the official Ubuntu packages, via `apt-get download` plus
  `dpkg -x` (no maintainer scripts), into the git-ignored `.local-libs/`. The adapter
  passes them to Chromium alone through `LD_LIBRARY_PATH`
  (`scripts/setup_browser.sh`).

### D-029 — Risk and approval policy; atomic admission as implemented
**Status:** accepted, implemented (Phase 4)
**Decision:**
* **Risk is computed from the live target.** For clicks that is the element the
  surface hit-tests; for typing, the focused element; for navigation, the allowlist.
  The model's claimed label is used only for the freshness match, never for safety.
* **Classes:**
  * FORBIDDEN (never runs, cannot be approved): typing into password or payment
    fields; leaving the allowlist; `javascript:`, `file:` and similar URLs; a link
    off the allowlist.
  * SENSITIVE (always needs approval): controls labelled delete, send, pay, buy,
    submit and the like; submitting a non-search form; secret- or card-like text.
  * SAFE: everything else.
* **Modes:** `OBSERVE_ONLY` rejects all actuation. `APPROVAL` asks for approval of
  every actuating action. `CONTROLLED_AUTONOMOUS` asks only for SENSITIVE actions.
  An approval timeout is a denial.
* **Holds and supersession make the executor wait, not reject:** the intent may
  resume. A stale version, a stop or an abandonment rejects or purges.
* **Atomic admission:** after the async validation, one synchronous block
  re-checks the e-stop and mode, intent admission, the latest frame against the
  validated region, the surface slot and duplicates, then creates the actuation
  task. There is no `await` in between. Race tests change the intent inside the
  validation's hit test; removing the re-check makes them fail.
* **Actuation** is awaited with `asyncio.wait`, never through `shield`, so the
  outcome of a cancelled or failed actuation cannot propagate into the loop (defect
  C10).

### D-030 — UI on the standard library (asyncio HTTP + Server-Sent Events)
**Status:** accepted, implemented (Phase 5); supersedes D-013
**Decision:** `ui/server.py` is a small HTTP/1.1 server on `asyncio.start_server`.
It runs as one more coordinator loop. Routes: the page, state, frame (JPEG), SSE
events, and POST instruct / approve / estop / reset / mode / stop.
**Why no FastAPI:** the UI needs about eight routes and one SSE stream. FastAPI
would add FastAPI, Starlette, uvicorn and their dependencies for no functional
gain. A hand-written server also keeps the security checks in plain sight and
tested (`tests/integration/test_ui.py`):
* binds to 127.0.0.1 only;
* the Host header must be the loopback address (anti DNS-rebinding);
* a per-session random token on every API call: a custom header for POSTs, which a
  cross-site page cannot send without a CORS preflight that is never granted;
* the token on the page request too (`/?token=…`). The page does not embed it.
  Amended after the final audit found C22: a page that embedded the token gave it
  to any local process;
* a 4 KiB body cap, an 8 KiB header cap, `Content-Length` validation (C23), input
  validation, and one request per connection.

**Trade-off:** no HTTP keep-alive or HTTP/2, and no production hardening. It is a
local single-user console, not a web service.

### D-031 — Benchmark design: same runtime, swapped agent loops; mock model, synthetic audio
**Status:** accepted, implemented (Phase 6)
**Decision:**
* **Baseline:** `evaluation/baseline.py` is a separate sequential agent: wait for an
  instruction → capture → full model response → validate → execute each action →
  repeat. `RuntimeConfig.architecture="sequential"` swaps it in for the three agent
  loops. Everything else stays identical: surface, model and seed, prompt and
  request format, audio → VAD → STT → intent front end, allowlist, risk classifier,
  approval broker and event vocabulary.
* **Trial protocol:** 30 measured pairs per scenario after 2 warm-up pairs. Within
  each pair the two architectures run in random order with a fixed seed; both share
  one model seed. Every trial is a fresh runtime in real monotonic time.
* **Statistics:** nearest-rank P50/P90/P95. Latency statistics cover successful
  trials; rates cover all trials.
* **Outputs:** `benchmarks/results/<surface>/{REPORT.md, comparison.json,
  trials.jsonl}`.
* **What is real and what is not:**
  * The model is the deterministic mock: simulated TTFT 350 ms, 120 ms per action
    line, ±50 ms jitter; fixed synthetic token counts.
  * Audio is synthetic waveforms through the real VAD, with a scripted STT.
  * Rendering, fingerprinting, encoding, validation, scheduling and, on the
    browser surface, Chromium are real.

  The numbers therefore isolate the architecture. They are not real-model or
  real-microphone latency, and every report says so.
* **Fairness choices:** the baseline gets the same live risk check and the same
  per-cycle history. It does not get freshness checks, barge-in holds or
  cancellation, because those are what the architecture adds. It reads a new
  instruction only at the top of a cycle, as the spec's loop describes.
  It gets the concurrent loops' fault tolerance:
  * a capture bounded at 2 s, like `ObserveConfig.capture_timeout_s`;
  * bounded model and action calls;
  * a failed cycle that retries instead of killing the agent.

  The first full run showed why this matters. Without the capture bound (C19),
  Chromium stalls failed 28 of 90 multi-step browser baseline trials. That run was
  an artefact, not an architectural result. It is kept, marked superseded, in
  `benchmarks/results/superseded/` and is not cited.

### D-032 — OpenTelemetry: optional exporter from the event timeline
**Status:** accepted, implemented (Phase 7)
**Decision:** `observability/otel.py` (extra `otel`: `opentelemetry-sdk`) turns
bus events into spans after the fact, with explicit start and end timestamps:
* one span per inference request (`inference.started` → completed, failed or
  cancelled), with TTFT, token and action counts as attributes;
* one span per action, from proposal to its outcome (executed, rejected, failed or
  cancelled), with the reason;
* one span per intent version.

It is a bus listener, so nothing in the hot path depends on OpenTelemetry. Monotonic
event times are converted to epoch nanoseconds with one offset taken at start.
The exporter (OTLP, console, in-memory) is the caller's choice. The default
runtime installs nothing.
**Why optional:** the spec lists OpenTelemetry for observability. But the core
(counters, raw-sample latencies, the event timeline) is dependency-free, and most
runs need no collector.

---

## Assumptions and unresolved decisions

These are stated honestly so reviewers can challenge them. None blocks Phase 1.

**Unverified environment assumptions**
* A1 (**resolved**, D-023): MSS inside WSLg grabs the WSLg display, not the Windows
  desktop. Measured p50 3.6 ms at 1920×1080.
* A2 (**resolved**): Playwright screenshot latency is acceptable. Measured in the
  browser benchmark (`benchmarks/results/browser/`, observe.capture) and in the
  Phase 7 profile (`docs/PERFORMANCE.md`).
* A3: Silero VAD can run through ONNX runtime without PyTorch (D-016). Not verified;
  Silero not implemented (D-024).
* A4: The WSLg PulseAudio RDP source works as a microphone through PortAudio. Not
  tested. PortAudio is not installed.

**Open design questions (to resolve in the named task)**
* Q1 (**resolved**, task 1.5): `RuleBasedInterruptClassifier`. It returns FILLER,
  UNDECIDED, SAME, DIVERGE, STOP or NEW. A partial diverges if it has interrupt cues
  ("actually", "instead", "no", "wait"...) or, from 3 tokens on, Jaccard overlap
  with the committed text < 0.34. Stop words win (conservatively, even in "the stop
  button colour is wrong").
* Q2 (**resolved**): `max_hold_s = 8`. If a pending supersession times out, the intent
  is **abandoned**: version + 1 is committed with no text. Nothing is executed until
  the user speaks or types again. Executing a half-heard change of mind would be worse.
* Q3 (**resolved**): VAD end without a transcript shortens the SPEECH hold to
  `final_grace_s = 1.5` s. A cough therefore pauses dispatch for about 1.5 s, not the
  full 8 s (`tests/unit/test_listen.py`).
* Q4 (**resolved**): `core/timeouts.with_timeout(clock, aw, s)` races the work against
  `clock.sleep`. Under `FakeClock` it is fully deterministic.
* Q5 (**resolved**, D-029): the source frame age limit is 20 s (approval waits are
  included); the view used for validation must be ≤ 0.6 s old, otherwise the observer
  is poked; target change is judged by the 8×8 L∞ > 12 rule. No action spans two
  surfaces, so there is one slot per surface.
* Q6 (**resolved**, D-027): Claude via the official SDK, optional extra; offline-tested only.

**Accepted residual risks**
* R-a: a browser command already sent before an e-stop may still take effect (D-008).
* R-b: thread affinity of `LatestFrameBuffer` and `MetricsRegistry` is documented,
  not enforced.

### D-033: Local STT is faster-whisper `tiny.en` by default; `base.en` is optional
**Status:** accepted, implemented (v0.2, P3)
**Decision:** `adapters/stt/whisper.py` adapts faster-whisper (extra `stt`) to the
streaming STT contract: pre-roll, periodic partials (skipped, not queued, while the
engine is busy), one FINAL per utterance with a timeout, and no transcript for empty,
no-speech or low-confidence results. The default model is `tiny.en` (int8, 2 CPU
threads). `livedesk transcribe-test --model base.en` is the accuracy option.
**Evidence** (`benchmarks/results/v0.2/stt/`: 73 LibriSpeech dev-clean clips, real
engine on recorded speech, not microphone input; this WSL2 machine):

| Model | WER | Latency P50 (all clips) | Latency P50 (clips < 4 s) | RTF | RSS |
|---|---|---|---|---|---|
| `tiny.en` | 11.5% | 865 ms | 822 ms | 0.14 | ~430 MB |
| `base.en` | 9.1% | 1670 ms | 1522 ms | 0.28 | ~620 MB |

**Why `tiny.en`:** Whisper encodes a padded 30 s window, so short commands do not
transcribe proportionally faster. There is a fixed floor of ~0.8 s (`tiny.en`) or
~1.5 s (`base.en`) after end of speech, on top of the VAD hangover. For a real-time
agent that floor dominates; `tiny.en` halves it for about 2 points of WER. Four engine
threads saved only ~70 ms, so 2 threads leave headroom for Chromium and the event loop.
**Known limits:**
* The WER uses a simple normaliser (case, punctuation). "Mr." vs "MISTER" and US vs
  UK spellings count as errors, so the figure is pessimistic against Whisper's own
  normaliser.
* The corpus is read speech, not commands.
* The latency floor makes STT the largest real contributor to speech-end → action.
  Candidates for P20: a variable-length encoder model, or acting on stable partials.
* faster-whisper 1.2.1 is incompatible with PyAV 19, so the extra pins `av<19`.

### D-034: Silero VAD for real audio, the energy VAD for synthetic audio
**Status:** accepted, implemented (v0.2, P2.4)
**Decision:** `adapters/audio/silero.py` streams Silero VAD v6 (ONNX, bundled with
faster-whisper, onnxruntime on one thread) behind the existing `VAD` protocol, with
hysteresis (0.5 on, 0.35 off) and the same debounce as `EnergyVAD`.
`RuntimeConfig.vad="auto"` picks Silero for the microphone, when installed, and the
energy VAD for synthetic voice.
**Evidence** (`benchmarks/results/v0.2/vad/vad_compare.json`; the ground truth comes
from noise-only lead-ins built into each clip):
* clean speech: both detect 73/73 with no false starts. Silero splits utterances less
  (1.23 segments per clip vs 1.88);
* 10 dB SNR: energy false-starts on noise in 67/73 clips and detects only 6. At
  5 dB it never leaves "speech". Silero: 73/73 detected, 0 false starts;
* non-speech (white or pink noise, hum, coughs, the v0.1 synthetic tone): energy
  triggers on 5 of 6 signals; Silero triggers on none;
* cost: 7.4 ms of CPU per second of audio for Silero, vs 0.7 ms for energy.

**Consequence:** the v0.1 synthetic scenarios (tone "speech", noise "cough") are only
meaningful with the energy VAD, and they keep it. Coughs no longer pause the agent
with Silero, which removes a v0.1 limitation on real audio.

### D-035: Spoken prompts with Piper; half duplex by default; echo never becomes intent
**Status:** accepted, implemented (v0.2, P5)

**Decision:**
* `adapters/tts/piper.py` speaks the announce loop's prompts through `AudioOutput`.
  Synthesis runs sentence by sentence on one worker thread, with a per-sentence
  timeout; cancelling flushes the device.
* Prompts are cleaned and capped, and they say *what* without coordinates or typed
  text (`spoken_description`).
* With the microphone and spoken prompts both on, `core/echo.EchoGuard` applies two
  defences:
  1. **Duplex policy.** `half` (the default) ignores any utterance that starts while
     a prompt plays or within 0.3 s after it. Its audio is not even buffered for STT.
     `full` allows barge-in on prompts.
  2. **Transcript echo filter**, in both modes. A partial or final that matches a
     prompt from the last 6 s (≥ 0.8 by in-order words, or by character alignment)
     is discarded: `IntentManager.discard` releases or resumes, never commits.
     Single words are never treated as echo, so "stop", "yes" and "no" get through.

**Licence:** Piper (`piper-tts`) is GPL-3.0-or-later. It is not declared, locked or
installed by CI. `scripts/setup_tts.sh` installs it into the local `.venv` after the
user accepts the licence. The voice, `en_US-ljspeech-medium`, comes from the
public-domain LJ Speech dataset. It is pinned by revision and SHA-256 and kept in the
user cache. Voices trained on non-commercial or all-rights-reserved data were rejected.

**Evidence:**
* Integration: `tests/integration/test_duplex_runtime.py` covers both modes with a
  perfectly transcribed echo of the approval prompt. Nothing from the echo is
  committed, nothing is clicked, and the user's "Stop." afterwards is committed.
  Four mutations (filter off, suppression off, one-word guard off, muted audio sent
  to STT) each fail a test.
* `benchmarks/results/v0.2/echo/echo_eval.json`: real Piper speech, real `tiny.en`,
  over a **simulated** acoustic path. Of 11 prompts per path, the filter caught:
  * near the speaker: 10 (the miss: "Done." heard as "Don't.", one word);
  * room reverb at 20 dB: 10 (the same miss);
  * a distant speaker at 10 dB: 4. The 7 misses were garbled beyond recognition
    ("a plable mule couch"), and each would have been committed.

  False rejections: 0 of 242 reply/prompt pairs, and 0 of 73 LibriSpeech utterances.
* Real speaker device at volume 0 (hardware test): first audio 68 ms after
  `speak()`; barge-in returned 18 ms after cancel.

**Why half by default:** no text filter can recognise echo that STT has turned into
different words. Half duplex does not depend on transcription. `full` is for
headphones or OS echo cancellation (e.g. PulseAudio `module-echo-cancel`).
**Cost of half:** the user cannot interrupt a prompt by voice. Prompts are at most
about 3 s; the stop button and e-stop still work.

### D-036: Page content is untrusted; real model spending is capped before each call
**Status:** accepted, implemented (v0.2, P4). **Live validation: blocked** (no API key).

**Decision:**
* The user turn is built by `inference/context.py`. Page-derived text (labels, URL,
  history) is JSON-encoded with angle brackets escaped, capped, and fenced in
  `<page_content>`. The system prompt declares that block, and screenshot text,
  to be untrusted data.
* Elements are pruned to a 3,000-token text estimate, keeping enabled, on-screen
  elements first. The prompt states how many were omitted.
* `inference/usage.py` meters reported tokens, including cache reads and writes,
  and prices them from a dated table.
* `UsageMeter.check` refuses a request **before sending** if the session's request
  cap is reached, or if the amount spent plus the estimated input plus a 4,000-token
  output reserve would exceed the USD cap (default $0.50). An unpriced model cannot
  run.
* Refusals are `FatalModelError`s, and there is no fallback to another model.

**Why:**
* Escaping and fencing make it impossible for page text to impersonate the
  instruction line. Whether the model *obeys* injected text can only be measured
  live, so the safety layer, not the prompt, remains the enforcement point.
* A pre-call check bounds overshoot to one request's output above its reserve; a
  post-call check would let a loop overspend.

**Found while building it:** a non-`ModelError` exception from an adapter (the SDK's
`TypeError` when no credentials resolve) ended in-flight inference with no event and
left the agent inert. That was a v0.1 bug. The inference loop now reports such errors
as `inference.failed` and keeps running.

### D-037: One shared Chromium, one browser context per user session
**Status:** accepted, implemented (v0.2, P6.1)
**Decision:** `BrowserSessionManager` runs one headless Chromium and gives each
session its own browser context.
* Sessions are bound to their creator. Another owner's id gets the same "no such
  session" error as a missing id.
* Ids are 128-bit random.
* Per-owner and global limits refuse new sessions rather than evict live ones.
* Idle and lifetime expiry run on the injected clock.
* A crashed browser drops its sessions and is relaunched on the next create.

**Why:**
* Browser contexts are Chromium's isolation unit for cookies, storage, cache and
  permissions. A real-Chromium test shows that a cookie and a localStorage token set
  in one session are invisible in another, and that test fails if contexts are
  shared.
* Memory: 3 sessions measured 757 MB shared against 1,631 MB as separate processes,
  which decides how many users fit on a small VM. *Corrected 2026-12-20:* those
  were summed RSS, which counts shared pages once per process. Measured as PSS, the
  figures are 335 MB and 575 MB (submission/06-benchmarks.md).

**Not covered:** process-level isolation between users. A Chromium renderer exploit
could cross contexts in the same process. For mutually untrusted users, run one
manager per container (see the deployment docs).

### D-038: Control plane: FastAPI, cookie sessions, one Runtime per agent session
**Status:** accepted, implemented (v0.2, P7 and P8)
**Decision:** an optional `server` extra (`livedesk.server`) serves many users from one
process.
* Each agent session is a full v0.1 `Runtime` owned by one user. A browser surface
  comes from the shared `BrowserSessionManager` (D-037).
* Clients talk to a session over a versioned WebSocket protocol, `livedesk.v1`.
* State lives in PostgreSQL in production and SQLite locally, through SQLAlchemy Core
  and Alembic migrations. The tables are users, auth sessions, agent sessions and
  audit events.
* Authentication uses server-side sessions in an `HttpOnly; Secure; SameSite=Strict`
  cookie. The database stores only the SHA-256 of each token. Passwords are hashed
  with scrypt (standard library).
* CSRF defence: an `Origin` allowlist on every state-changing request and on every
  WebSocket upgrade, plus a mandatory JSON content type.
* Throttling: 5 failed logins per username or address in 15 minutes gives 429.
* Every session route checks ownership. Another user's session id is
  indistinguishable from a missing one.

**Why:**
* The v0.1 runtime is already session-shaped: one bus, one audit chain, one safety
  manager. Running one per user reuses the tested safety model unchanged instead of
  building a second, multi-tenant agent.
* Cookie sessions rather than bearer tokens (JWT): logout and password reset take
  effect server-side immediately (tested), and the token is never readable by page
  JavaScript.
* scrypt is in the standard library, so it adds no dependency. Its parameters are
  N=2^15, r=8, p=1.
* asyncpg (Apache-2.0) rather than psycopg (LGPL), keeping the dependency licences
  permissive.

**Verified:**
* 12 tests, run on SQLite and on a real PostgreSQL 16.16. Locally that server is
  unpacked to user space; CI runs it as a service container. The tests cover:
  * hardened cookie flags, and that only the token hash is stored;
  * throttling;
  * Origin and content-type rejection;
  * two-user isolation over REST and WebSocket;
  * per-user limits;
  * the WebSocket handshake rules;
  * the full instruct → done flow;
  * that the persisted audit is an intact hash chain;
  * server-side logout and idle expiry;
  * that migrations match the code exactly.
* Mutation checks: removing the ownership check, the Origin check, the throttle or the
  server-side logout each fails a test.

**Limits:**
* Login throttling is per process. Run more than one instance only behind a proxy
  that rate-limits.
* There is no self-service sign-up: accounts are created with `livedesk admin
  create-user`.
* Mock sessions are labelled `mock (rule-based planner, not AI)` in every response.

### D-039: Untrusted text is never markup in an operator UI (defect C24)
**Status:** accepted, implemented (v0.2)
**Defect C24, found in v0.1:**
* The local UI (D-030) inserted each pending approval's description into
  `innerHTML`, and the page sent no CSP.
* The description contains the model's click `target` label (up to 120 characters),
  which a hostile page can steer through prompt injection.
* Demonstrated in real Chromium against the original v0.1 page: a 75-character
  label approved its own action as soon as the operator opened the UI, and it was
  recorded as `by="user"`. The label was
  `<img src=x onerror="post(`approve`,{action_id:…,approved:true})">`.
  Backticks are needed because `describe()` passes the label through `repr()`,
  which escapes single quotes; a payload with single quotes failed.
* It was not reachable in practice in v0.1, which had a rule-based model and only
  our own sandbox pages. v0.2's real model and wider browsing would make it
  reachable.

**Decision:**
* Every operator UI (the v0.1 local page and the v0.2 web client) builds the DOM
  with `createElement` and `textContent`, and wires events with `addEventListener`.
  There is no `innerHTML`, no inline handler and no `style` attribute.
* Every operator UI sends a CSP without `'unsafe-inline'`:
  * the local page, which must stay one tokenised document, pins its inline
    `<script>` and `<style>` by SHA-256, computed at server start;
  * the web client serves its scripts from `'self'`.

**Verified:**
* A real-Chromium test runs the same exploit against the fixed page. The payload
  shows as text, no element is created, the approval stays pending until the test
  clicks Deny, and the CSP blocks nothing of ours.
* A static test checks the CSP hash and the absence of HTML sinks.
* Mutations:
  * restoring `innerHTML` with the CSP on fails both tests, because the injected
    `<img>` is still created;
  * the original v0.1 page without the CSP fails the browser test.

**Why Next.js is not used for the v0.2 web client (P9):** its hydration emits
inline scripts. A strict CSP would then need per-request nonces, which means
dynamic rendering and a Node server in production next to the Python one. That
reasoning comes from Next.js's documented CSP guidance; it was not measured here.
The client is instead plain ES modules served by the control plane from its own
origin. That keeps one origin, `SameSite=Strict` cookies, `script-src 'self'`, and
no npm dependency tree in the runtime.

### D-040: Deployment: one image, migrations as a release step, sandboxed Chromium
**Status:** accepted, implemented (v0.2, P10). Not deployed.
**Decision:**
* **Image:** a two-stage image. Base images are pinned by digest, Python packages
  come from `uv.lock`, and Chromium is the build pinned by Playwright. It runs as a
  non-root user with tini as PID 1.
* **Compose:** PostgreSQL on an internal network, a one-shot `migrate` service, and
  a hardened app (read-only root, no capabilities, `no-new-privileges`, resource
  limits).
* **Fly.io:** `release_command` migrations and a single auto-stopping Machine.
* **Startup validation:** `livedesk serve` refuses unsafe configurations, such as
  plain-http origins with Secure cookies, insecure cookies on a non-local origin,
  `anthropic` without an explicit budget, or a short metrics token. It logs a
  redacted configuration line at startup.
* **Database URLs:** provider forms (`postgres://`, `sslmode`) are normalised.
* **Throttle address:** taken from `LIVEDESK_CLIENT_IP_HEADER`, a header the edge
  proxy overwrites, never from a trusted-everything `X-Forwarded-For`.
* **Chromium's sandbox is on by default** (`LIVEDESK_CHROMIUM_SANDBOX`). Playwright
  defaults it off, and all v0.1 launches ran with `--no-sandbox`. A failed sandboxed
  launch is an error that names the explicit opt-out; it never silently falls back.
* **Browser isolation:** `LIVEDESK_BROWSER_ISOLATION=process` gives each session its
  own Chromium. The default stays `context`.

**Why:** reproducible, least-privilege artifacts. A worker boundary that is honest
about what it does not isolate. Configuration mistakes caught before they serve
traffic.

**Verified:** see docs/DEPLOYMENT.md, which lists what was not verified without
Docker. The checks were:
* hadolint;
* compose-spec schema validation;
* an allowlisted build replay;
* a runtime replay on PostgreSQL 16.16 using the image's commands and healthcheck;
* real-Chromium tests for the sandbox (fails if the default is off) and for process
  isolation;
* a SIGTERM test that fails without the shutdown hook.

**Not covered:** a container or VM per user (future worker protocol), and the
sandbox under Docker's default seccomp profile.

### D-041: Observability: context-variable correlation, merged-sample quantiles, gated metrics
**Status:** accepted, implemented (v0.2, P11)
**Decision:**
* **Correlation ids:** `request_id`, `session_id` and `user_id` are context
  variables, added to every log record by a filter. Each session's runtime task tree
  runs in a copied context.
* **Server metrics:** they fold in every session's runtime metrics. Counters are
  summed and latency samples merged, so quantiles are correct. Latency summaries
  gain p99, and the registry gains gauges.
* **Exposition:** Prometheus text or JSON at `/metrics`, behind a bearer token; the
  endpoint is absent without one.
* **Per-session record:** a `session_metrics` audit record for every ended session.
* **Execution counters:** `action.executed` and `action.rejected` are now counted.
  They were defined in v0.1 but never incremented.

**Why:** per-stage timings and failure counts must be readable per session and
across sessions, without logging secrets or exposing an unauthenticated
information endpoint.

**Verified:** tests cover:
* correlation on real log records, including the runtime's own loggers;
* the absence of the password, token and username from log output;
* metrics access control;
* the quantile merge;
* the persisted record.

Mutations removing the session context or the token check each fail a test.

### D-042: Close browser egress inside Chromium's network service, not only by routing
**Status:** accepted, implemented (v0.2, P14)
**Found:**
* An adversarial real-Chromium test (`tests/browser/test_sandbox_egress.py`) runs
  script on a sandbox page against a local listener that counts raw TCP connections
  and UDP datagrams.
* At commit 526396d, **a WebSocket (1 TCP connection) and WebRTC STUN (3 UDP
  datagrams) got out**.
* Playwright request routing, the only egress control since D-028, handles HTTP(S)
  only. Those channels were already blocked: fetch, XHR, images, beacons and
  EventSource.

**Decision:** two layers on agent browsers.
1. **Launch flags** (`EGRESS_ARGS` in `adapters/browser.py`, used by
   `PlaywrightSurface` and `launch_chromium`):
   * `--proxy-server=socks5://127.0.0.1:1` with `--proxy-bypass-list=<-loopback>`:
     every connection, loopback included, goes to a proxy on a privileged port that
     no unprivileged process can serve;
   * `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`: WebRTC may use
     only proxied TCP, so it fails;
   * `--host-resolver-rules=MAP * ~NOTFOUND`;
   * `--dns-prefetch-disable`;
   * `--disable-background-networking`.

   The sandbox origin still works, because routing fulfils it before any
   connection. The flags are on by default. `LIVEDESK_BROWSER_EGRESS_LOCKDOWN=0`
   turns them off explicitly. `launch_chromium(egress_lockdown=False)` exists only
   for tests whose operator browser must reach the local server.
2. **Routing:** `context.route_web_socket("**/*")` closes every WebSocket (code 1008)
   without connecting.

**Verified (each layer disabled in turn, TCP / UDP reaching the listener):**

| Layers | TCP | UDP |
|---|---|---|
| both | 0 | 0 |
| flags only | 0 | 0 |
| routing only | 0 | 3 |
| neither | 1 | 3 |

**Also checked:**
* the full browser test suite passes with the lockdown (13 tests);
* a short browser benchmark (2 trials × 4 scenarios × 2 arms) completed 16 of 16;
* the v0.2 benchmark run predates this change, and its browser timings were not
  re-measured with the flags.

**Not covered:**
* This is a browser-level boundary, not an OS one. A per-worker network namespace
  or a container egress policy would be stronger; it is not implemented.
* DNS blocking is configured and unit-tested, but not observed on the wire.
