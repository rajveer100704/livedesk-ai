# LiveDesk AI

[![CI](https://github.com/rajveer100704/livedesk-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/rajveer100704/livedesk-ai/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](.python-version)

**Project site:** <https://rajveer100704.github.io/livedesk-ai/>

A real-time, voice-driven computer-use agent. It acts **only inside a sandboxed
browser and a synthetic test GUI**. Its core idea: instead of a
**screenshot → model → action** cycle, it runs observation, listening, inference
and execution as **four concurrent loops**. Each action is checked against the
live screen and the user's *current* intent at the moment it is admitted for
execution, and is rejected if anything relevant has changed.

> **Status (branch `v0.2-dev`):** v0.2 adds:
> * real local speech: microphone capture, Silero VAD, faster-whisper STT and
>   Piper TTS;
> * a multi-user control plane with a web client, PostgreSQL and a persisted audit;
> * deployment artifacts (container, compose, Fly.io config);
> * observability;
> * categorised benchmarks with provenance;
> * a threat model.
>
> It is **locally runnable and cloud-deployable, but not deployed**.
>
> What has not been run:
> * a live paid model (the planner in every result is a deterministic mock, not AI);
> * a person speaking into a real microphone;
> * a container build (Docker is unavailable here).
>
> Start with the [submission package](submission/README.md); what is real and what
> is simulated is listed in [submission/05](submission/05-real-vs-simulated.md).
> The sections below describe the runtime as of v0.1.0 (the public tag) unless
> marked.

## The problem

A conventional computer-use agent runs one cycle at a time: take a screenshot,
wait for the whole model response, then execute. That causes three problems:
* **Latency piles up.** Every step waits for the previous one, including the
  part of the model's answer that isn't needed yet.
* **Interruptions are ignored.** If the user says "no, actually…" mid-plan, the
  agent finishes the obsolete plan first.
* **Actions go stale.** By the time an action runs, the screen it was planned on
  may have changed: a modal appeared, or the page navigated. The click lands on
  the wrong thing.

LiveDesk overlaps the work and makes staleness a first-class check. At admission,
every action is checked against the committed intent version, a fresh view of
the screen, its risk level and the operating mode; an action that fails a check
is rejected rather than run. This protection is strong but not absolute. Its
known gaps, all measured or documented (see [Limitations](#limitations)):
* an action admitted in the ~60 ms before the VAD recognises speech, or one
  already sent to the browser, can still run after the user starts a correction;
* the live hit-test and the click are separate browser round trips, so a page
  change in the few milliseconds between them is not caught;
* a browser command already sent before an emergency stop may still complete.

## How it works

```
 screen ─► OBSERVE ──► latest-frame buffer (capacity 1) ─┐
 audio  ─► LISTEN ──► VAD → STT → versioned intent ──────┼─► INFER (streaming) ─► proposals
                       (barge-in hold on speech start)   │                           │
                                                         └──────► EXECUTE ◄─────────┘
                       validate against a fresh view → atomic admission → actuation
```

All four loops run on one asyncio event loop, under a supervising coordinator.
CPU-heavy work (fingerprinting, JPEG encoding and decoding) is offloaded to
threads. Full design: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

| Loop | What it does |
|---|---|
| **Observe** | Captures continuously (adaptive: up to 30 FPS after a change, backing off to 2 FPS when stable) into a capacity-one buffer: the newest frame always wins, with no queue. It fingerprints the frame as a 16×16 grid of tiles to detect *where* the screen changed |
| **Listen** | Audio → energy VAD → streaming STT → intent. **Speech start pauses dispatch immediately**; partial transcripts only provisionally supersede; only a final transcript commits a new intent version |
| **Infer** | One streaming model request at a time, on the latest frame. Each complete NDJSON action line becomes a proposal **while the model is still streaming**. A newer intent version cancels the request |
| **Execute** | For each proposal: live risk check, then approval if needed, then freshness checks against a *fresh* frame. Then **atomic admission** (no `await` between the final check and dispatch), and a cancellable actuation with a timeout |

### Intent versioning and barge-in
* Every committed instruction gets a monotonically increasing **intent version**,
  and every proposal carries the version it was planned for.
* When the user starts speaking, the VAD places a **hold**: nothing new is
  admitted. A cough or a filler word releases the hold after a short deadline,
  with no change to the task.
* A final transcript that changes the task **commits version n+1**. That cancels
  the in-flight model request (if any) and rejects queued proposals of version n
  (`STALE_INTENT`). The new plan starts from the current screen.

### Action validation
A proposal is admitted only if all of these hold at admission:
* its intent version is still current;
* its source frame is recent;
* the surface identity is unchanged (same page and navigation);
* the target region is visually unchanged;
* a **live hit-test** finds the expected element on top (catching occlusion);
* the element is enabled.

A newer frame alone does not invalidate a plan; only a relevant change does. See
the [security model](#security-model) for permissions, approvals and the
emergency stop.

### Browser sandbox
The browser surface is headless Chromium (Playwright) on a **private origin**
whose pages are served from the package by request interception. **Every other
network request is aborted**, navigation off the allowlist is refused, and
downloads are disabled. A second surface, the in-process **synthetic GUI**,
gives deterministic tests ground truth about what each click hit.

---

## Quick start

Requirements: [uv](https://docs.astral.sh/uv/getting-started/installation/) (it
provides Python 3.12). Tested on WSL2 Ubuntu 24.04 (x86_64). Other Linux
distributions and macOS are expected to work but have not been verified.

```bash
git clone https://github.com/rajveer100704/livedesk-ai.git && cd livedesk-ai
make sync-all        # .venv with core + dev deps + extras: desktop (mss), anthropic, browser (playwright), otel
make setup-browser   # Playwright's Chromium; on Linux, any missing system libraries are unpacked
                     # into .local-libs/ (git-ignored) without sudo, via apt-get download
make check           # ruff + format check + mypy --strict + the full test suite
uv run livedesk demo --scenario interrupt
```

* `make sync` installs only the core (numpy, pillow, pydantic) and the dev tools.
  The tests for the missing extras are then reported as *skipped*, with a reason.
* `make setup-browser` needs no sudo on apt-based distributions and on macOS.
  Elsewhere it lists the missing libraries; install them with your package manager.

## Configuration

LiveDesk reads the **process environment**; it does not load `.env` files.
`.env.example` documents every variable:

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Credentials for `--model anthropic`. Alternatively use the Anthropic CLI's `ant auth login` |
| `LIVEDESK_MODEL` | Claude model id (default `claude-opus-5-5`) |
| `LIVEDESK_EFFORT` | `output_config.effort` (default `low`, for latency) |
| `LIVEDESK_BROWSER_LIBS` | Extra shared-library directory for Chromium (default: `.local-libs/...` from `setup-browser`) |

Shared command-line options (`demo` and `ui`):
* `--surface synthetic|browser`;
* `--model mock|anthropic`;
* `--mode observe_only|approval|controlled_autonomous`;
* `--audit PATH`: a hash-chained audit log;
* `--log-level`.

`demo` also takes `--scenario`, `--approve approve|deny|ask`,
`--approval-timeout` and `--max-seconds`. `ui` also takes `--port` and
`--instruction`.

For programmatic use, `livedesk.runtime.RuntimeConfig` holds every setting
(timeouts, observe, inference and execution configs, VAD and STT parameters,
TTS).

## Running it

### Scripted demo (no credentials)

```bash
uv run livedesk demo --scenario search      # "search for machine learning courses"
uv run livedesk demo --scenario interrupt   # correction spoken mid-plan: barge-in + new intent version
uv run livedesk demo --scenario danger      # sensitive delete click → approval requested, auto-denied
uv run livedesk demo --scenario danger --approve approve   # ...or auto-approved after 0.5 s
uv run livedesk demo --scenario cough       # a cough mid-task: brief pause, task unchanged
uv run livedesk demo --scenario search --otel-console       # print OpenTelemetry spans
uv run livedesk demo --scenario search --audit .livedesk/audit.jsonl
uv run livedesk verify-audit .livedesk/audit.jsonl          # check the hash chain
```

The demo prints the event timeline and a JSON summary. It also prints the status
prompts the agent would speak; no TTS engine is integrated, so they are recorded,
not played. The voice input is **synthetic audio with a scripted transcript**.

What to look for in `demo --scenario interrupt`:
1. The first instruction plans click → type → Enter, and the actions start running
   while the model is still streaming.
2. The correction "actually open my calendar" starts, and dispatch pauses.
3. The final transcript commits intent version 2. Queued v1 actions are rejected
   with `STALE_INTENT`, and a v1 model request still in flight would be cancelled.
4. v2 is planned from the current screen, clicks Calendar, and the task completes.

### Browser demo (real headless Chromium)

After `make setup-browser`, any scenario can run against real headless Chromium
on the sandbox site instead of the synthetic GUI:

```bash
uv run livedesk demo --scenario search --surface browser
uv run livedesk demo --scenario interrupt --surface browser
uv run livedesk demo --scenario danger --surface browser --approve approve
```

Every page comes from the package; any request to another origin is aborted and
logged. The model is still the mock and the voice is still synthetic.

### Interactive web console

```bash
uv run livedesk ui --instruction "open my calendar"   # prints http://127.0.0.1:8770/?token=…
uv run livedesk ui --surface browser --mode approval
```

Open the printed URL. The console shows:
* the live frame, the event stream and the intent and agent state;
* a typed-instruction box (the console has no voice input);
* **approve and deny** buttons for sensitive actions;
* a mode switch, and an always-available **emergency stop** with an explicit reset.

It binds to `127.0.0.1` only. Every request, including the page itself, needs the
per-session token in the printed URL.

### Real model (credentials required; not run in this project)

```bash
export ANTHROPIC_API_KEY=...         # or: ant auth login (Anthropic CLI, installed separately)
uv run livedesk demo --scenario search --model anthropic
```

`make sync-all` already installs the SDK (the `anthropic` extra). Credentials
are resolved only by the SDK and are never logged; a test checks this. The
adapter has been tested offline against a mocked HTTP transport, **never against
the live API**.

## Testing

```bash
make test        # default suite: unit + integration, offline and deterministic (FakeClock)
make test-stress # opt-in real-time stress tests
make test-browser  # opt-in real-Chromium tests (needs setup-browser)
make test-all    # everything except hardware tests
make check       # lint + format check + mypy --strict + everything
```

* Each optional-extra test module skips with a stated reason if its extra is
  missing. No test is marked xfail.
* Most defect fixes were checked by removing the fix and confirming that the
  regression test then fails. The defect log is in
  [`PROJECT_STATUS.md`](PROJECT_STATUS.md).

### Benchmark

```bash
make bench        # 30 pairs × 4 scenarios on the synthetic surface, then real Chromium (~55 min)
uv run livedesk bench --trials 30 --surface synthetic --scenario interruption
```

Output: `benchmarks/results/<surface>/{REPORT.md, comparison.json, trials.jsonl}`.
The methodology is in decision D-031 (`docs/DECISIONS.md`); profiling is in
[`docs/PERFORMANCE.md`](docs/PERFORMANCE.md).

---

## Benchmark results

v0.2 results, by category (A synthetic, B recorded speech, D local speech engines;
C, E and F are not run), are in
[submission/06-benchmarks.md](submission/06-benchmarks.md) and
`benchmarks/results/v0.2/`. The section below is the **v0.1** architecture
comparison, kept as the historical baseline.

All numbers were measured on 2026-12-19 (AMD Ryzen 5 7530U, 4 vCPUs, WSL2,
Python 3.12.3). There were 30 paired trials per scenario and surface, after 2
warm-up pairs. Arm order was randomised within each pair, and both arms in a
pair share the model seed. The figures are nearest-rank P50 / P95 in ms.

What was real and what was simulated:
* the **model is the deterministic mock**: TTFT 350 ms, 120 ms per action line,
  ±50 ms jitter;
* **audio is synthetic** waveforms through the real VAD, with a scripted STT
  (150 ms finalisation);
* the "browser" surface is **real headless Chromium** on the sandbox site.

So the results isolate the architecture. They are **not** real-model or
real-microphone latency. Full reports, with every metric and its definition:
`benchmarks/results/synthetic/REPORT.md` and `benchmarks/results/browser/REPORT.md`.

**Task success:** 100% in both arms, in every scenario, on both surfaces (480 of
480 measured trials).

**Speech end → first executed action (P50 / P95):**

| Scenario | Synthetic: sequential | Synthetic: concurrent | Chromium: sequential | Chromium: concurrent |
|---|---|---|---|---|
| single click | 912 / 954 | 906 / 947 | 996 / 1060 | **922 / 960** |
| multi-step search | 1154 / 1242 | **906 / 946** | 1241 / 1338 | **928 / 970** |
| interruption (first task) | 1154 / 1234 | **905 / 946** | 1256 / 1415 | **923 / 980** |
| stale modal | 1152 / 1235 | 1148 / 1233 | 1204 / 1318 | 1154 / 1240 |

**Interruption** ("actually open my calendar" spoken while the first plan runs):

| Metric | Synthetic: sequential | Synthetic: concurrent | Chromium: sequential | Chromium: concurrent |
|---|---|---|---|---|
| recovery: correction end → first new action, P50 / P95 | 928 / 963 | 905 / 950 | 1021 / 1416 | 921 / 965 |
| task completion after the last speech, P50 | 1659 | 1294 | 2016 | 1653 |
| obsolete actions executed after the correction began (mean) | 3.0 | 0.5 | 3.0 | 0.7 |
| model requests per task | 5.0 | 3.07 | 4.83 | 3.0 |

**Where concurrency helps:**
* **Multi-action plans: about 240–330 ms earlier.** Streaming dispatch runs the
  first action while the rest of the plan is still being generated. The paired
  median difference was 237 ms synthetic and 304 ms Chromium, and concurrent was
  faster in 30 of 30 pairs.
* **Interruptions.** The old plan stops at the correction, so fewer obsolete
  actions run, there are fewer model requests, and the task completes sooner.
* **On Chromium, single clicks are about 74 ms faster:** the screenshot is already
  there when the instruction commits.

**Where it does not help:**
* **A single-action plan on the synthetic surface** is a tie (paired median 5 ms).
  Nothing remains to overlap once the model's first line arrives.
* **The stale-modal scenario** is near a tie on latency (paired median 4 ms
  synthetic, 81 ms Chromium), but the outcomes differ in correctness:
  * the **concurrent arm rejects** the stale click (12.5% of proposals rejected
    as stale) and replans;
  * the **baseline executes it**, and the click lands on the dialog instead of
    the search box. That is an incorrect action in 16.7% of its actions on the
    synthetic surface, which records ground truth. The click does nothing, and the
    rest of that plan runs against the wrong state. Its next cycle sees the modal,
    accepts it and redoes the search: 6 actions per task against 5.

  The replan dominates the latency in both arms.
* **Frame-to-action age is often *higher* in the concurrent arm.** It acts on a
  frame captured before the commit, which is safe because every action is
  re-validated against a fresh view at execution.
* **It cannot remove the latency floor:** 400 ms VAD end-of-speech hangover,
  150 ms STT finalisation, and model TTFT.

**Sub-1-second target:** with the simulated 350 ms TTFT, the concurrent arm's
**P95** speech-end → first-action time is under 1 s in the single-click,
multi-step and interruption scenarios on both surfaces (946–980 ms). It is
**not** met in the stale-modal scenario: P50 about 1150 ms in both arms, because
of the replan. The baseline meets it only for single clicks on the synthetic
surface; on Chromium its single-click P50 is 996 ms and P95 1060 ms. With a real
model, TTFT will differ, and this is unmeasured.

**Tail note:** on Chromium, a screenshot taken across a page load sometimes
stalls. The 2 s capture timeout recovers it in both arms; this was confirmed by
tracing. It produces the ~+1.9 s completion tails in both arms: for example,
baseline multi-step P90 3752 ms and concurrent single-click P95 3488 ms.

---

## What is validated, and how

LiveDesk is **not** a validated desktop-control agent. Actuation exists only on
two surfaces: the sandboxed Chromium surface (a private local site) and the
in-process synthetic GUI.

| Category | What |
|---|---|
| Implemented and tested locally (deterministic, `FakeClock`) | Core engine; the four loops; intent versions and barge-in; freshness validation and atomic admission; risk, approvals and e-stop; audit chain; metrics; OpenTelemetry bridge; spoken prompts through the TTS contract; UI server security; sequential baseline; benchmark tooling |
| Tested through real Chromium | Capture, DOM snapshot and hit-test; network sandbox (off-origin requests aborted); search flow; stale click under a modal; dangerous-click denial; bounded close with no leaked processes; the 30-pair browser benchmark |
| Tested only with the mock model | All end-to-end runs, demos and benchmarks. The Claude adapter is tested offline only, against a mocked HTTP transport: request shape, streaming, error mapping, and no key leaks |
| Tested only with synthetic audio (v0.1) | VAD → STT → intent. The waveforms are scripted, and STT is `ScriptedSTT` |
| v0.2: real local speech engines | faster-whisper STT on recorded human speech (LibriSpeech) and on Piper speech; Silero VAD; Piper TTS to a silent sink, and to a real device at volume 0 |
| Supported in code, never run with credentials or a person | Real Claude calls (`--model anthropic`); microphone capture with a person speaking (device enumeration and silent playback were run) |
| Capture only | Desktop screen capture via `mss` (verified on a real display under WSLg) |
| Not implemented, by design | Desktop or OS actuation (D-026); shell, file or code tools; navigation outside the sandbox allowlist |
| Not implemented | Speculative planning on partial transcripts. (A real STT or TTS engine and Silero VAD, absent in v0.1, were added in v0.2: D-033 to D-035) |

## Security model

* **Closed tool set.** The only actions are click, type, press an allowlisted key,
  scroll, navigate to an allowlisted URL, wait (≤ 5 s) and done. There is no shell,
  file or code-execution tool.
* **Risk is assessed from the live target**, not from the model's description:
  * **FORBIDDEN:** typing into password or payment fields; URLs off the allowlist;
    `javascript:`, `file:` and `data:` URLs. These are always rejected.
  * **SENSITIVE:** delete, send, pay, buy and submit-like controls; non-search form
    submits; secret-looking text. These need explicit approval *for that action id*.
    An approval that times out is a denial.
* **Operating modes:**
  * `observe_only`: no actuation;
  * `approval`: every action needs approval;
  * `controlled_autonomous`: only sensitive actions need approval.
* **Emergency stop:** a latched flag with synchronous handlers. It purges the
  queue, cancels the in-flight actuation and inference, and denies pending approvals.
  A browser command already sent may still complete (bounded by the action timeout).
  Only an explicit reset clears it. Triggers: the UI button and SIGINT/SIGTERM.
  There is no global lock, so the e-stop stays responsive during execution.
* **Browser sandbox:** a private origin served by request interception. Every other
  request is aborted and recorded. There are no downloads, and each session gets a
  fresh context.
* **Audit:** a hash-chained JSONL with an fsync per record. It is tamper-evident,
  not tamper-proof.
* **Privacy:** frames and audio stay in memory and are never written to disk. The
  OpenTelemetry bridge exports instruction length, never instruction text.
* **UI hardening:**
  * loopback only, with a Host-header check against DNS rebinding;
  * a per-session token on every request, including the page; it is never logged;
  * a 4 KiB body cap and an 8 KiB header cap, plus strict `Content-Length` parsing.

## Trade-offs

* **Continuous capture costs CPU** (≈5 ms per frame synthetic; about 62 ms of mostly
  browser-side wait per Chromium grab) for frames the model never sees. Only 2–4 of
  20–30 frames per task reach the model. The rest provide change detection and the
  fresh view that every action is validated against. The observer backs off to
  2 FPS when the screen is stable.
* **Validation adds a round trip per action** (P50 ≈ 6 ms on Chromium) for the live
  hit-test. That check is what catches occlusion.
* **Streaming dispatch acts on a partially received plan.** Each action is validated
  independently, so a plan cut short leaves only complete, validated actions. A
  partially delivered plan is never retried (C9).
* **Barge-in pauses dispatch on voice activity** (with a bounded hold) and commits
  only on a final transcript. A cough can therefore pause the agent for up to the
  hold time, but it cannot change the task.
* **One event loop.** This is simple and race-free for state, but every
  CPU-heavy step must be offloaded. The Phase 7 profile found two that were not
  (C17), and fixed them.

## Limitations

* **No real-model measurement.** All latency numbers use the mock model, with
  simulated TTFT and per-action time. Real Claude latency, token use and cost are
  unmeasured. Credentials are needed.
* **No real microphone or STT.** Audio in tests and benchmarks is synthetic
  waveforms through the real VAD with a scripted STT. `SoundDeviceCapture` exists
  but is untested (PortAudio is not installed). No STT provider is integrated
  (D-025).
* **Sandbox only.** The browser surface drives a private local site. Desktop
  capture (`mss`) was verified on a real display. Desktop *actuation* is not
  implemented, by design: it would mean unrestricted host control.
* **Speculative planning on partial transcripts is not implemented.** The latency
  floor is VAD hangover (400 ms) + STT finalisation + model TTFT.
* **Barge-in residual:** the VAD needs 60 ms of voiced audio to declare speech, so
  that clicks don't trigger it. An action admitted in that window can still run
  after the correction began: 0.5–0.7 per interruption trial. A trace of 30
  synthetic trials found 14 such actions: 13 admitted inside the window, 1 already
  in flight. None was admitted after detection.
* **Check-then-act gap:** the live hit-test and the click are two browser round
  trips (a few ms apart). A page change exactly between them is not detected.
* **E-stop residual:** a browser command already sent when the e-stop fires may
  still take effect (D-008).
* **Chromium capture stalls:** a screenshot taken across a page load sometimes
  stalls in headless Chromium on WSL2. The bounded 2 s capture timeout recovers
  it in both arms, at a cost of about 2 s when it happens.
* The synthetic surface's incorrect-action metric needs ground truth that only the
  synthetic GUI records. It is reported as "None" on Chromium.
* The full list, including test-infrastructure assumptions, is in `PROJECT_STATUS.md`.

## Repository layout

```
src/livedesk/
  core/          clock, frames, buffers, events, intent, state, coordinator, timeouts, metrics
  pipelines/     observe, listen, infer, execute (the four loops), announce (spoken prompts)
  perception/    fingerprints, change detection, image encoding
  adapters/      screen (mss), audio (VAD, synthetic/sounddevice), stt, tts, synthetic GUI, Playwright browser
  inference/     model protocol, deterministic mock, NDJSON parser, Claude adapter
  actions/       action schemas and risk catalogue
  safety/        risk, permissions, approvals, e-stop controller, audit log
  evaluation/    sequential baseline, scenarios, metrics, report, bench
  observability/ OpenTelemetry bridge
  sandbox/       synthetic site + static pages for the browser sandbox
  ui/            stdlib HTTP + SSE console
  runtime.py     composition root      cli.py   livedesk command
tests/  unit/ integration/ stress/ (opt-in) browser/ (opt-in, real Chromium)
scripts/  setup_browser.sh, profile_runtime.py
benchmarks/results/  synthetic/, browser/, profile/, superseded/
```

## Documentation

| Document | Contents |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Design as built, invariants, and the test that enforces each |
| [`submission/`](submission/README.md) | v0.2 submission package: overview, architecture, real vs simulated, benchmarks, security, deployment, limitations, reproduction, owner actions, screenshots |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Decision records (D-001 onwards), assumptions, resolved questions |
| [`docs/V020_IMPLEMENTATION_PLAN.md`](docs/V020_IMPLEMENTATION_PLAN.md) | v0.2 task status, evidence and blockers |
| [`docs/API.md`](docs/API.md), [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md), [`docs/OBSERVABILITY.md`](docs/OBSERVABILITY.md) | v0.2 control plane: HTTP/WebSocket API, deployment and rollback, logs and metrics |
| [`docs/SECURITY.md`](docs/SECURITY.md), [`docs/PRIVACY.md`](docs/PRIVACY.md) | Threat model with tests per threat; data retention |
| [`docs/AUDIO_PIPELINE.md`](docs/AUDIO_PIPELINE.md), [`docs/MODEL_INTEGRATION.md`](docs/MODEL_INTEGRATION.md), [`docs/BROWSER_WORKERS.md`](docs/BROWSER_WORKERS.md) | v0.2 speech, model and browser-worker design |
| [`docs/PERFORMANCE.md`](docs/PERFORMANCE.md) | Profiling and measurement-driven fixes |
| [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md) | Phase plan and record |
| [`docs/SPECIFICATION.md`](docs/SPECIFICATION.md) | The original project specification the work answers |
| [`PROJECT_STATUS.md`](PROJECT_STATUS.md) | Status, defect log (C1–C27), test evidence, limitations |
| `benchmarks/results/` | Benchmark reports and raw trials; superseded runs kept with their reasons |

## Hosting

**v0.2:** a container image, a compose stack with PostgreSQL, and a Fly.io
configuration are prepared and statically verified. **Nothing is deployed**, and
there is no public URL ([docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)).

v0.1 (historical): LiveDesk ran locally only. The
[project site](https://rajveer100704.github.io/livedesk-ai/) is static
documentation only. A hosted version would need:
* a per-user isolated browser sandbox (a container or VM per session);
* browser-side microphone capture streamed to a real STT service;
* authenticated sessions in place of the local token;
* a validated real-model integration, with cost controls.

v0.2 added:
* authenticated sessions;
* a browser context or Chromium process per session;
* pre-call model cost caps.

Still missing:
* a container per session;
* browser-side microphone streaming;
* a live-validated model.

## Contributing

Issues and pull requests are welcome. Before opening a pull request:

```bash
make sync-all && make setup-browser
make check        # must pass: ruff, format, mypy --strict, all tests
```

* Add a regression test with every fix. Do not weaken or skip existing tests to
  get a green build.
* Keep benchmark claims tied to files in `benchmarks/results/`. Don't overwrite
  historical runs: add new ones, or move old ones to `superseded/` with a reason.
* Never commit credentials, screen captures or audio recordings.

## Licence

Licensed under the [Apache License, Version 2.0](LICENSE).
Copyright 2026 Rajveer Singh Saggu; see [`NOTICE`](NOTICE).
