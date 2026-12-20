# v0.2.0 implementation plan and log

**Status values.** Implementation: `todo`, `wip`, `done` or `blocked`. Tests: `none`,
`unit`, `integration` or `hardware`/`live` (run against real devices or services).
"Evidence" names the test, command output or artifact that proves the row. A row is
`done` only with evidence.

**Owner decisions (2026-12-20):**
* no live model calls until a key and a budget are supplied;
* local, free STT and TTS (faster-whisper, Piper);
* hosting deploy-ready only, with no paid resources;
* milestones pushed to `v0.2-dev`.

## Tasks
| ID | Pri | Task | Impl | Tests | Evidence | Outstanding dependency |
|---|---|---|---|---|---|---|
| P1.1 | P0 | Repository and architecture audit | done | n/a | `docs/V020_IMPLEMENTATION_AUDIT.md` | — |
| P2.1 | P0 | Audio backends: PulseAudio (libpulse, works on WSLg/PipeWire) and sounddevice (PortAudio) behind one interface | done | unit, hardware | `livedesk devices` lists the real RDPSource/RDPSink; `test_real_devices_are_enumerated…`; silent real playback with a 30 ms cancel | Real capture: owner consent |
| P2.2 | P0 | `AudioDeviceManager`, `AudioDeviceInfo`, `AudioCaptureConfig`, `AudioCaptureMetrics`, `MicrophoneSource` (bounded, recovers from errors, disconnect-aware) | done | unit (12) | `tests/unit/test_microphone.py`; the stale-stream guard is mutation-checked | Real capture: owner consent |
| P2.3 | P0 | `livedesk devices`, `livedesk mic-test` (explicit start, level, silence and clipping; the sample is kept in memory only) | done | unit (9) | `tests/unit/test_audio_tools.py` (consent gate: no stream opened without `--yes`/TTY) | **Owner must run `livedesk mic-test` once** |
| P2.4 | P1 | VAD provider interface; Silero VAD (onnxruntime); comparison on synthetic and consented recordings | done | unit (6), eval | `SileroVAD`, `make_vad`; D-034; `benchmarks/results/v0.2/vad/vad_compare.json` (recorded speech + generated noise) | Consented mic recordings: owner |
| P2.5 | P1 | Microphone diagnostics page with an explicit permission flow | todo | | | — |
| P3.1 | P0 | faster-whisper streaming adapter (partials, finals, cancel, timeout, bounded queues) | done | unit (12), integration | `tests/unit/test_whisper_stt.py` (two guards mutation-checked); `test_microphone_runtime.py`; `livedesk ui --mic` | Live mic run: owner |
| P3.2 | P0 | `livedesk transcribe-test`; WER on a legally usable or generated corpus | done | eval | LibriSpeech 73 clips: `tiny.en` WER 11.5%, P50 865 ms; `base.en` 9.1%, 1670 ms (D-033) | — |
| P4.1 | P0 | Context manager with token budget; prompt-injection policy; usage and cost accounting; budget guard; no silent fallback | done | unit (17), integration (3) | `inference/context.py`, `inference/usage.py`; D-036; docs/MODEL_INTEGRATION.md; fixed a v0.1 bug where unexpected adapter errors stopped inference silently | — |
| P4.2 | P0 | Live Claude evaluation | blocked | | | API key and budget (owner) |
| P5.1 | P0 | Piper TTS plus audio output (interruptible, device selection, volume) | done | unit (7), hardware (2) | `PiperTTS`; real device at volume 0: first audio 68 ms, cancel 18 ms; `livedesk tts-test`; GPL engine user-installed (`scripts/setup_tts.sh`) | Audible check: owner (`LIVEDESK_ALLOW_SPEAKER=1`) |
| P5.2 | P0 | Full duplex: mic → … → speaker, barge-in cancels playback | done (software) | unit (9), integration (2), eval | `EchoGuard` (D-035): half/full duplex, transcript echo filter; 4 mutations caught; echo eval with real Piper and Whisper over a simulated room path (`benchmarks/results/v0.2/echo`) | Real-room run: owner |
| P6.1 | P1 | `BrowserSessionManager` (ownership, expiry, limits, isolation tests) | done | unit (8), real Chromium (1) | `adapters/browser_sessions.py`; D-037; docs/BROWSER_WORKERS.md; context-sharing mutation caught; 3 sessions use 757 MB shared vs 1,631 MB separate | — |
| P6.2 | P1 | Extra actions (select, read text) and allowlisted multi-page navigation | todo | | | — |
| P7 | P1 | FastAPI control plane: cookie auth, Origin/CSRF checks, login throttle, ownership, versioned WebSocket protocol `livedesk.v1`, CLI `serve`/`admin`/`db` | done | server API (11 tests × SQLite and PostgreSQL) | `livedesk/server/`; D-038; docs/API.md; ownership, Origin, throttle and logout mutations caught; real `livedesk serve` smoke-tested with curl | — |
| P8 | P1 | PostgreSQL schema, Alembic migrations, audit persisted to the DB | done | migration drift and up/down test (SQLite and PostgreSQL 16.16) | `server/db.py`, `server/migrations/`; CI job `postgres` runs on a service container | — |
| P9 | P1 | Production web client (sign-in, sessions, live session view, approvals, e-stop, audit) | done | real Chromium + real uvicorn end to end (1); v0.1 UI XSS (1) | `server/static/`; D-039 (no Next.js: strict CSP); C24 fixed in the v0.1 UI; innerHTML mutation caught; 6/6 repeated runs pass | — |
| P10 | P1 | Containers, compose, Fly.io config, startup validation, worker boundary | done (not deployed) | deploy-config invariants (5), settings (13), SIGTERM (1), sandbox (unit 2, real 1), process isolation (unit 4, real 1) | Dockerfile, compose.yaml, fly.toml, .env.example; D-040; docs/DEPLOYMENT.md; hadolint clean; compose-spec valid; allowlisted build replay; runtime replay on PostgreSQL 16.16 (healthcheck, migrate, SIGTERM 143, JSON logs, no password); Chromium sandbox now on | Docker not installed: image build, container sandbox, `compose up` untested; Fly deploy needs owner + billing |
| P11 | P1 | Observability: correlation ids, server and runtime metrics, /metrics, diagnostics, session_metrics audit | done | observability (6), metrics (2) | server/observability.py; D-041; docs/OBSERVABILITY.md; p99 and gauges; VAD time and audio queue depth; action executed/rejected counted; mutations caught | — |
| P12–P13 | P1 | Categorised v0.2 benchmarks and ablations | done for A, B, D | harness (6), claims (4 per committed run; 3 mutations caught) | `benchmarks/results/v0.2/runs/20261220T1055Z-526396d44/`: commit 526396d, clean tree, 8/8 steps exit 0, 400/400 end-to-end trials; SUMMARY.json (244 values traced to raw files), MANIFEST SHA-256, REPORT.md; `submission/06-benchmarks.md`. RSS memory figures corrected to PSS (D-037 note). Per-step CPU in that run is invalid (child CPU omitted; sampler fixed, noted in REPORT) | C: owner with a microphone. E: API key and budget. F: deployment and billing |
| P14 | P1 | Threat model, security tests, privacy and retention policies | done | security (6 × SQLite/PostgreSQL), egress (3, real Chromium), flags (1), mock summary (4) | docs/SECURITY.md, docs/PRIVACY.md, SECURITY.md; instruction rate limit and `admin purge` (both mutation-checked); D-042: WebSocket + WebRTC egress found and closed with Chromium network flags + WebSocket routing, each layer verified alone | Egress is a browser-level boundary: no OS network namespace; no external pen test |
| P15–P18 | P2 | Test strategy, docs set, submission package, CI/CD | done (submission); CI unchanged | full suite 444 passed, 1 skipped (expected) with PostgreSQL; ruff, mypy, pip-audit 2.9.0, bandit 1.8.6 clean | `submission/` (12 sections, 8 real screenshots from the running client, mock labelled); the screenshots found the mock's false "clicked" summary after a denial (fixed) | Real-microphone and live-model journeys are owner actions |
| P21 | P2 | Release (v0.2.0, or an rc if blockers remain) | todo | | | — |

## Log
* 2026-12-20: created `v0.2-dev` from `v0.1.0`. Audit written. Owner decisions recorded.
* 2026-12-20: P2.1–P2.3. Added the `audio` extra (sounddevice and pulsectl, both MIT)
  and `scripts/setup_audio.sh` (project-local libpulse, no sudo). Added a `hardware`
  pytest marker, excluded from the default suite and from `test-all`. Suite: 287
  passed. Hardware: 2 passed, 1 skipped (microphone consent).
* 2026-12-20: P2.4, P3.1 and P3.2.
  * Added the `stt` extra (faster-whisper; pins `av<19` for a PyAV 19 incompatibility).
  * STT is evaluated on real LibriSpeech speech; the VAD comparison found Silero
    robust where the energy VAD fails (≤ 10 dB SNR, non-speech).
  * Wired `mic=True` to `MicrophoneSource`, the VAD and `WhisperSTT`. This fixes a
    v0.1 gap: `mic=True` used to pair capture with an empty scripted STT.
  * Added `livedesk ui --mic`. A first VAD metric (onset delay against Whisper word
    timestamps) was rejected as an unreliable reference and replaced by
    constructed-ground-truth metrics.
  * Suite: 306 passed.
* 2026-12-20: P5.1 and P5.2.
  * Piper TTS through `AudioOutput`; spoken prompts no longer say coordinates or
    typed text.
  * The echo guard is the safety fix for full duplex: without it, the microphone
    would transcribe "Approval needed: click Delete all files" as a user
    instruction.
  * The echo evaluation shows the transcript filter alone fails on garbled
    distant-speaker echo, so half duplex is the default (D-035).
  * Suite: 317 passed.
* 2026-12-20: P4.1.
  * Added the trust boundary for page content, the context budget, usage and cost
    metering, the spending and request guard, and `--budget-usd`.
  * Found and fixed by running the no-credentials path: the SDK raises a plain
    `TypeError`, which used to kill the in-flight inference with no
    `inference.failed` event. It is now fatal and actionable, and any other
    unexpected adapter error is reported without stopping the loop.
  * P4.2 (live evaluation) remains blocked on an API key and a budget.
  * Suite: 343 passed.
* 2026-12-20: P6.1.
* 2026-12-20: P7 and P8.
* 2026-12-20: C24 (v0.1 UI approval bypass) found and fixed; P9.
* 2026-12-20: P10 (deployment-ready, not deployed; Chromium sandbox enabled) and P11.
  * Added `BrowserSessionManager`: one shared Chromium, one context per session,
    with owner-bound unguessable ids, limits that refuse rather than evict, idle
    and lifetime expiry, and crash recovery.
  * `PlaywrightSurface` accepts a shared browser and then closes only its own
    context.
  * P6.2 (extra actions) is deferred until after the control plane.
* 2026-12-20: P12–P13, P14, P15–P18.
  * The benchmark suite at commit 526396d ran to completion (63 min, 8 steps, all
    exit 0). No rerun was needed. Raw data is untouched: the claims test mutations
    ran on a copy.
  * Found: the resource sampler omitted the CPU of exited child processes, so that
    run's per-step CPU is invalid. The sampler is fixed, and the report says so.
  * Found: Piper synthesis is non-deterministic, so category D varies between
    runs. Documented, with the earlier runs' differing values.
  * Found and fixed, D-042: page script could reach other hosts by WebSocket and
    WebRTC UDP, because request routing does not see either. Chromium network
    flags (a dead proxy, no non-proxied UDP, no DNS) and WebSocket routing now
    stop both.
  * Found and fixed: after a denied approval, the mock planner summarised the task
    as done ("Delete all files clicked").
  * Added the instruction rate limit (`LIVEDESK_INSTRUCTIONS_PER_MINUTE`) and
    `livedesk admin purge`.
  * Memory figures are now PSS: 335 MB (contexts) and 575 MB (processes) for 3
    sessions, replacing the 757 / 1,631 MB RSS sums.
  * v0.2.0 is not released: the live-model, real-microphone and cloud categories
    remain owner actions.
