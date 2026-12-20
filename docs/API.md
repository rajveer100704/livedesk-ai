# Control-plane API (v0.2)

The `server` extra runs LiveDesk for several users from one process: each signed-in
user starts their own agent session and drives it from a browser. Design and
rationale: D-038 in [DECISIONS.md](DECISIONS.md).

```bash
uv sync --extra server
export LIVEDESK_DATABASE_URL=postgresql+asyncpg://USER@HOST/DB   # default: local SQLite file
livedesk db upgrade                                 # apply the schema migrations
livedesk admin create-user alice                    # prompts for the password (12+ chars)
livedesk serve --host 127.0.0.1 --port 8000
```

Passwords are never passed on the command line. Use the prompt, or pipe the password
in with `--password-stdin`.

Open the server's address in a browser to use the web client.

## Web client

The server ships a small client at `/`. It is plain ES modules from `/static`, with
no build step and no npm dependencies (D-039). It provides:

* sign-in and sign-out;
* your sessions, live and ended, with the reason each one ended;
* a new session, opened in a session view.

The session view shows:

* a model badge. Mock sessions read **MOCK: rule-based planner, not AI**;
* the emergency stop and its reset;
* the operating mode;
* a 1 fps live view, which you can switch off;
* an instruction box;
* the approvals panel, with Approve and Deny for each pending action;
* a state summary;
* the event log.

Each session's audit record has its own page. If the connection drops, the client
reconnects with backoff.

All text from the server is shown with `textContent`, never as HTML, because it can
contain text from web pages. The CSP is `script-src 'self'` with no
`'unsafe-inline'` and no `'unsafe-eval'`.

A real-Chromium test (`tests/browser/test_web_client.py`) drives the whole flow
against a real uvicorn server:

* sign-in, including a wrong password;
* starting a session, and the mock label;
* the live view;
* a completed task;
* denying a destructive action;
* resisting a hostile label that tries to approve itself;
* ending the session;
* the audit record;
* sign-out surviving a reload.

The test also fails on any CSP violation.

## Configuration (environment only)

| Variable | Default | Meaning |
|---|---|---|
| `LIVEDESK_DATABASE_URL` | `sqlite+aiosqlite:///./livedesk-server.db` | `postgresql+asyncpg://…` in production |
| `LIVEDESK_ALLOWED_ORIGINS` | `http://localhost:8000,http://127.0.0.1:8000` | Comma-separated browser origins allowed to change state and open WebSockets |
| `LIVEDESK_INSECURE_COOKIES` | off | Drop the cookie `Secure` flag and HSTS. Only for plain-http local development |
| `LIVEDESK_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Reverse proxies trusted for `X-Forwarded-For` (the login throttle keys on the client address) |
| `LIVEDESK_SURFACE` | `synthetic` | `browser` gives each session its own Chromium context |
| `LIVEDESK_SERVER_MODEL` | `mock` | `anthropic` makes **billed** calls. The budget comes from `LIVEDESK_BUDGET_USD` and `LIVEDESK_MAX_REQUESTS` |
| `LIVEDESK_MAX_AGENT_SESSIONS` | 4 | Live sessions on the server |
| `LIVEDESK_MAX_SESSIONS_PER_USER` | 1 | Live sessions per user |
| `LIVEDESK_AGENT_MAX_DURATION_S` | 1800 | A session ends after this long |
| `LIVEDESK_SESSION_TTL_S` / `LIVEDESK_SESSION_IDLE_S` | 43200 / 7200 | Sign-in lifetime and idle timeout |

## Security model

Every request passes these checks in order:

1. **Origin.** `POST` and `DELETE` requests, and WebSocket upgrades, must send an
   `Origin` header listed in `LIVEDESK_ALLOWED_ORIGINS`; otherwise the server answers
   403, or closes the WebSocket with 4403. Together with `SameSite=Strict` this is
   the CSRF defence.
2. **Content type.** `POST` bodies must be `application/json` (otherwise 415). A
   cross-site HTML form cannot send that type.
3. **Authentication.** The session cookie `livedesk_session` is `HttpOnly`, `Secure`
   and `SameSite=Strict`. It holds a 256-bit random token, and the database stores
   only its SHA-256. Signing out or resetting a password ends the session on the
   server at once.
4. **Ownership.** Every session route checks that the session belongs to the caller.
   Another user's session id gets the same 404 as one that does not exist.

Other protections:

* **Login throttling.** After 5 failed attempts for a username, or from one client
  address, within 15 minutes, further attempts get 429. This holds even with the
  right password.
* **Response headers.** Every response carries a strict CSP (`frame-ancestors
  'none'`), `X-Frame-Options: DENY`, `nosniff` and `Referrer-Policy: no-referrer`.
  HSTS is sent unless insecure cookies are enabled, and API responses are
  `Cache-Control: no-store`.

## REST endpoints

| Method and path | Auth | Result |
|---|---|---|
| `GET /healthz` | — | `{"status":"ok"}` (liveness) |
| `GET /readyz` | — | 200 `{"status":"ready"}`, or 503 if the database is unreachable |
| `POST /api/v1/auth/login` `{"username","password"}` | — | 200 and the cookie; 401 for wrong credentials; 429 when throttled |
| `POST /api/v1/auth/logout` | cookie | `{"ok":true}`; the session is deleted on the server |
| `GET /api/v1/me` | cookie | `{"username"}` |
| `POST /api/v1/sessions` | cookie | 201 `{"id","surface","model","model_kind","live"}`; 429 at a limit |
| `GET /api/v1/sessions` | cookie | Your sessions (live and ended), newest first, each with its `end_reason` |
| `GET /api/v1/sessions/{id}/state` | cookie | The live state snapshot (agent, intent, safety, approvals, metrics) |
| `GET /api/v1/sessions/{id}/audit` | cookie | The session's audit records: a SHA-256 hash chain, checkable with `livedesk verify-audit` |
| `DELETE /api/v1/sessions/{id}` | cookie | Stops a live session |

Every session response states `model_kind`. For the default model it reads
`mock (rule-based planner, not AI)`.

## WebSocket protocol `livedesk.v1`

`GET /api/v1/sessions/{id}/ws` needs the cookie and an allowed `Origin`. Every message
is a single JSON object with a `type` field.

1. The client's **first** message must be `{"type":"hello","protocol":"livedesk.v1"}`,
   sent within 5 s.
2. The server replies with `welcome`.

| Client → server | Fields | Effect |
|---|---|---|
| `hello` | `protocol` | Handshake (first message only) |
| `instruct` | `text` (1–500 chars) | Gives the agent an instruction |
| `approve` | `action_id`, `approved` | Answers a pending approval |
| `estop` / `reset` | — | Triggers or clears the emergency stop |
| `mode` | `mode` | Changes the operating mode |
| `frames` | `fps` (0–2) | Starts or stops the JPEG screen stream |
| `stop` | — | Ends the session |
| `ping` | `nonce` | The server replies with `pong` |

| Server → client | Meaning |
|---|---|
| `welcome` | Handshake accepted; includes the session description |
| `event` | One runtime event (`seq`, `kind`, `data`, …) |
| `state` | A state snapshot, every 0.5 s |
| `frame` | A JPEG screenshot (base64), when frames are on |
| `gap` | The client fell behind, and `dropped` events were skipped |
| `ack` / `pong` / `error` | Replies to client messages |
| `closed` | The session ended |

**Validation.** Messages are checked strictly:

* unknown fields are rejected, not ignored;
* a message is at most 16 KiB;
* an invalid message gets an `error` reply and the connection stays open;
* more than 20 invalid messages close the connection.

**Close codes:**

| Code | Reason |
|---|---|
| 4400 | Too many invalid messages |
| 4401 | Not signed in |
| 4403 | Origin not allowed |
| 4404 | No such session (also for another user's session) |
| 4406 | Unsupported protocol |
| 4408 | No `hello` received |
| 4410 | Session ended |

## Data stored

| Table | Contents |
|---|---|
| `users` | Username and scrypt hash; never the password |
| `auth_sessions` | SHA-256 of the token, expiry and last-seen time; never the token |
| `agent_sessions` | Owner, surface, model, start and end times, end reason |
| `audit_events` | The session's hash-chained audit records (actions, approvals, safety events), keyed by session and sequence number |

No audio, screenshots or website credentials are stored. Screenshots are streamed to
the session's owner and never written to disk.
