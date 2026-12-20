# 1. Overview, problem and what is new

## The problem

Computer-use agents usually work in a strict cycle: take a screenshot, wait for
the whole model response, then execute it. That cycle causes three failures when
a person is talking to the agent:
* **Latency accumulates.** Every step waits for the previous one, including the
  part of the model's answer that isn't needed yet.
* **Interruptions are ignored.** "No, actually…" said mid-plan is heard only
  after the obsolete plan has finished.
* **Actions go stale.** The screen the plan was made on has changed by the time
  the click lands: a modal opened, or the page navigated.

## What LiveDesk does

LiveDesk runs **observation, listening, inference and execution as four
concurrent loops**. Each proposed action is re-checked at admission, in one
synchronous step, against:
* the user's *current* intent version;
* a fresh view of the screen (region fingerprint and a live hit-test);
* its risk class;
* the operating mode.

A spoken correction commits a new intent version: in-flight inference is cancelled
and queued actions of the old version are rejected. The agent acts only inside a
sandboxed browser (private origin, all other network requests aborted) or a
synthetic test GUI. It never controls the desktop.

## What is new in v0.2

v0.1 (tagged, public) was a single-user prototype with a deterministic mock model
and synthetic audio. v0.2 turns it into a deployable multi-user service with real
local speech:

| Area | v0.2 |
|---|---|
| Speech | Real microphone capture (PulseAudio/PortAudio); Silero VAD; faster-whisper streaming STT; Piper TTS with barge-in; half or full duplex with an echo filter so the agent never obeys its own voice |
| Model | Anthropic adapter with a prompt-injection policy, a token budget, and spending caps checked *before* each call. **Not run live** (owner decision) |
| Service | FastAPI control plane: cookie auth, CSRF/Origin checks, throttling, ownership, versioned WebSocket protocol, PostgreSQL with migrations, a persisted hash-chained audit |
| Web client | Sign-in, live session view, approvals, emergency stop, audit. Strict CSP, no `innerHTML` |
| Browser workers | One context or one Chromium per session; Chromium's sandbox **on** (v0.1 ran `--no-sandbox`) |
| Operations | Container image, compose stack, Fly.io config (not deployed), startup validation, graceful shutdown, structured logs with correlation ids, Prometheus metrics |
| Evidence | Categorised benchmarks with provenance, ablations, a threat model with tests, and a test that re-checks every benchmark claim against the raw data |

## What is novel

* **Admission-time validation, not plan-time.** Staleness is checked when an
  action is admitted, with no `await` between the last check and dispatch. A
  newer frame alone does not invalidate a plan; only a *relevant* change does:
  the target region changed, or the hit-test finds a different element.
* **Intent versioning for barge-in.** Speech start places a hold; partial
  transcripts supersede provisionally; only a final transcript commits a version.
  A cough releases the hold without changing the task.
* **Streaming actions.** Each complete NDJSON action line from the model becomes a
  proposal while the model is still streaming, so the first action does not wait
  for the whole plan.
* **Safety independent of the model.** Risk is computed from the live target,
  never from the model's claimed label. That is why prompt injection can mislead
  the planner but cannot unlock a forbidden action or skip an approval.

## Status

**Locally runnable and cloud-deployable. It is not publicly deployed**, and no
public URL exists (see [08-deployment.md](08-deployment.md)). What was run for
real, and what was simulated, is listed in
[05-real-vs-simulated.md](05-real-vs-simulated.md).
