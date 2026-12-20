# Privacy and data retention (v0.2)

What LiveDesk collects, where it keeps it, and for how long. This describes the
software. Whoever operates a deployment is responsible for their own notices and
legal basis.

## What is stored

| Data | Stored? | Where | How long |
|---|---|---|---|
| Microphone audio | **never** | an in-memory ring buffer in the local CLI only | seconds, while it is processed |
| Screenshots | **never** | in memory; streamed to the session owner's browser on request (≤ 2 fps) | until replaced by the next frame |
| Spoken or typed instructions (text) | **not persisted** | in memory for the session; sent to the model provider in real-model sessions | the session |
| Actions (with the target's label), approvals, outcomes, the model's task summary | yes | the agent session's audit trail (`audit_events`) | until purged |
| Typed text in actions | first 24 characters only (`actions/schemas.py`, `describe`) | the audit trail | until purged |
| Session metrics (timings, counts) | yes | the `session_metrics` audit record | until purged |
| Model token usage and estimated cost | yes, for real-model sessions | the audit trail | until purged |
| Username and password hash | yes | `users` | until the account is deleted |
| Sign-in tokens | only their SHA-256 | `auth_sessions` | until expiry (12 h, or 2 h idle), then purgeable |
| Logs | stdout/stderr JSON | wherever the operator ships them | the operator's policy |

**Logs never contain:**
* passwords or tokens;
* API keys;
* usernames: an opaque user id is used instead;
* audio or image bytes;
* typed text beyond 24 characters.

## Microphone

* **Where:** the microphone is used only by the local CLI (`livedesk ui --mic`,
  `mic-test`, `transcribe-test --mic`). It is never opened silently: it needs an
  explicit flag, and the test commands ask first.
* **Web client:** it does not capture audio.
* **Processing:** speech recognition runs locally (faster-whisper on CPU). Audio
  never leaves the machine.
* **Real-model sessions:** only screenshots and text go to the model provider,
  never audio.
* **Recordings:** none are ever written to disk by LiveDesk.
* **Tests:** hardware tests need `LIVEDESK_ALLOW_MIC=1`. Recordings must never be
  committed (`.gitignore`).

## Model provider

With `--model anthropic` (or `LIVEDESK_SERVER_MODEL=anthropic`), each inference
request sends the current screenshot, the page's element labels, the instruction
and recent action history to Anthropic's API. The provider's own terms and
retention apply. The default is the local mock planner, which sends nothing anywhere.

## Retention and deletion

* **Purge ended sessions** and their audit trails, plus expired sign-ins:

  ```bash
  livedesk admin purge --older-than-days 30     # schedule it, e.g. daily
  ```

  Live sessions are never purged.
* **Delete an account:** delete the user row. Its sign-ins and sessions cascade on
  PostgreSQL; on SQLite, purge first.
* **Backups** keep data past a purge. Align backup retention with the purge window.

## Not provided

* No self-service export or deletion for end users: an operator runs it.
* No automatic purge schedule inside the server.
* No encryption at rest beyond what the database or disk provides.
