# Security: threat model and assessment (v0.2)

This is the project's own assessment. **It is not an external audit or penetration
test, and LiveDesk holds no security certification.** Each mitigation below names
the test that checks it. A threat without a test says so.

Scope:
* the multi-user control plane (`livedesk serve`, the `server` extra);
* the agent runtime and its browser sandbox;
* the local voice CLI;
* the deployment artifacts.

Vulnerability reports: see [the root SECURITY.md](../SECURITY.md).

## Assets

| Asset | Where it lives |
|---|---|
| Account passwords | scrypt hashes in `users` |
| Sign-in sessions | random tokens in an `HttpOnly` cookie; only their SHA-256 in `auth_sessions` |
| What the agent sees and does | the agent session (memory), its Chromium context, the audit trail (`audit_events`) |
| The right to act | approvals of sensitive actions; the emergency stop |
| Model spending | `ANTHROPIC_API_KEY` (environment only); per-session budget |
| Microphone audio | local CLI only: an in-memory ring buffer, never persisted |
| The host | the server process and Chromium, one uid |

## Trust boundaries

```
 operator's browser ──HTTPS + cookie──▶ control plane ──SQL──▶ PostgreSQL / SQLite
 (web client, untrusted input)          │  one Runtime per agent session
                                        ├──▶ Chromium (sandbox pages only, request routing)
                                        └──▶ Anthropic API (only with --model anthropic)
 local CLI ◀── microphone (explicit flag and consent), speaker (explicit flag)
```

Untrusted inputs:
* everything a client sends;
* everything on a web page, which reaches the model as data and the operator as
  text;
* everything the model returns;
* everything the microphone hears.

## Threats, mitigations, evidence

Each entry gives the mitigation, the tests that check it, and the residual risk.

### Identity and sessions

**S1: Password guessing, credential stuffing.**
* **Mitigation:**
  * a 5-failure throttle per username and per client address in 15 minutes (429);
  * scrypt (N=2^15, r=8, p=1, about 0.1 s per attempt);
  * unknown users still cost one scrypt run, so timing doesn't reveal which names
    exist;
  * the address comes from `LIVEDESK_CLIENT_IP_HEADER`, a header the edge proxy
    overwrites, never from a trusted-everything `X-Forwarded-For`.
* **Evidence:**
  * `test_wrong_password_unknown_user_and_throttling`;
  * `test_the_throttle_keys_on_the_trusted_client_ip_header`;
  * a mutation removing the throttle fails a test.
* **Residual:** the throttle is per process. More than one instance needs
  rate-limiting at the proxy.

**S2: Password storage and reset.**
* **Mitigation:**
  * scrypt with a per-user salt;
  * at least 12 characters;
  * `admin set-password` ends all of that user's sign-ins;
  * no self-service sign-up.
* **Evidence:** `test_login_sets_a_hardened_cookie_and_stores_only_a_token_hash`,
  and the auth unit tests.
* **Residual:** no MFA, and no breached-password check.

**S3: Session theft or replay.**
* **Mitigation:**
  * 256-bit random tokens;
  * the cookie is `HttpOnly; Secure; SameSite=Strict`, so no JavaScript, including
    the operator UI, can read it;
  * only the token's hash is stored;
  * absolute lifetime of 12 h, idle expiry of 2 h;
  * logout is server-side;
  * HSTS.
* **Evidence:**
  * `test_logout_invalidates_the_session_server_side`;
  * `test_idle_sessions_expire`;
  * the replayed-cookie assertion.
* **Residual:** a stolen cookie works until it expires or the user signs out.

**S4: Cross-site request forgery.**
* **Mitigation:**
  * an `Origin` allowlist on every state-changing request and every WebSocket
    upgrade;
  * a mandatory JSON content type;
  * `SameSite=Strict`.
* **Evidence:**
  * `test_state_changing_requests_need_an_allowed_origin_and_json`;
  * `test_websocket_handshake_rules`;
  * mutation-checked.

**S5: Cross-origin reads (CORS).**
* **Mitigation:** no CORS headers are ever sent, so another origin's script cannot
  read responses.
* **Evidence:** `test_no_cross_origin_reads_are_granted`.

**S6: Another user's sessions (IDOR).**
* **Mitigation:** every session route checks ownership, and another user's id
  answers exactly as a missing one.
* **Evidence:**
  * `test_another_owners_session_is_indistinguishable_from_a_missing_one`;
  * two-user isolation over REST and WebSocket;
  * mutation-checked.

### Operator UI

**U1: Script injection into the operator UI: defect C24, found in v0.1.**
* **The v0.1 defect:**
  * The local approval UI inserted the model's target label into `innerHTML`, and
    the page had no CSP.
  * In real Chromium against the original page, a 75-character label approved its
    own action when the operator opened the UI, and the audit recorded it as the
    user's.
  * It was not reachable in v0.1 as shipped: the model was a rule-based planner and
    only our own pages were reachable. A real model with page-derived labels would
    have made it reachable.
* **Mitigation:**
  * both UIs build the DOM with `textContent` only;
  * a CSP without `unsafe-inline`: hashes for the local page, `'self'` for the web
    client;
  * `frame-ancestors 'none'`, `X-Frame-Options: DENY` and `nosniff` on every
    response.
* **Evidence:**
  * `tests/browser/test_ui_xss.py` (the real payload);
  * `test_page_text_in_an_approval_is_shown_inert_and_cannot_approve`;
  * `test_page_has_a_strict_csp_pinning_its_own_inline_blocks`;
  * `test_every_response_carries_the_hardening_headers`;
  * these are regression tests and must not be removed (D-039).

### The agent and its browser

**A1: Prompt injection from page content.**
* **Mitigation:**
  * page-derived text is JSON-encoded, angle brackets are escaped, and it is fenced
    as untrusted data (D-036);
  * **safety does not depend on the model obeying**:
    * risk is computed from the live hit-tested target, never from the model's
      label;
    * FORBIDDEN actions cannot be approved;
    * SENSITIVE actions always need a human (D-029).
* **Evidence:**
  * `test_sign_in_drive_a_session_deny_danger_resist_injection_audit_sign_out`;
  * `test_forbidden_action_cannot_be_approved_even_in_approval_mode`;
  * the context-builder tests.
* **Residual:** how often a real model follows injected text is unmeasured, because
  there have been no live model calls (owner decision 3). Its effect is bounded by
  the policy above.

**A2: Dangerous actions and approval bypass.**
* **Mitigation:**
  * an approval names one action id, and only the session owner can send it;
  * an approval timeout is a denial;
  * approvals are given only in the UI (a click), never by voice, so the agent's
    own spoken prompt cannot approve anything (D-035);
  * purchases, payments, messages, account changes and deletions are never
    auto-submitted.
* **Evidence:**
  * `test_an_approval_applies_only_to_its_own_action_id`;
  * `test_dangerous_click_requires_approval`;
  * `test_approval_mode_gates_every_action_and_observe_only_blocks_all`.

**A3: The emergency stop.**
* **Mitigation:**
  * a latching e-stop, re-checked inside the atomic admission step;
  * in-flight actuation is cancelled and the queue purged;
  * reset is explicit.
* **Evidence:**
  * `test_emergency_stop_cancels_actuation_and_purges_queue`;
  * `test_estop_latches_runs_handlers_in_order_and_requires_reset`;
  * `test_10_emergency_stop_halts_everything`.

**A4: Server-side request forgery and data exfiltration through the browser.**
* **Mitigation:** two independent layers, plus the agent's own checks (D-042):
  * **in Chromium's network service** (launch flags on every agent browser):
    * every connection goes to a dead SOCKS proxy at `127.0.0.1:1`, loopback
      included;
    * WebRTC may use only proxied TCP, so no UDP;
    * every host name maps to NOTFOUND;
    * DNS prefetching and background networking are off;
  * **in Playwright routing:**
    * HTTP(S) to any origin but the sandbox is aborted (D-028);
    * every WebSocket is closed before it connects;
  * the agent's `navigate` refuses any other origin;
  * there is no server endpoint that fetches a URL.
* **Evidence:** `tests/browser/test_sandbox_egress.py`, real Chromium. Page
  script tries fetch, no-cors fetch, XHR, an image, `sendBeacon`, EventSource,
  WebSocket, WebRTC STUN, script navigation and the agent's `navigate` against a
  local listener that counts raw TCP connections and UDP datagrams.
  * **Before the fix (v0.2 at commit 526396d):** 1 TCP connection (the WebSocket)
    and 3 UDP datagrams (WebRTC STUN) reached the listener. Routing alone did not
    stop them.
  * **After, both layers:** 0 TCP, 0 UDP.
  * **Each layer alone,** checked by disabling the other:
    * flags only: 0 / 0;
    * routing only: 0 TCP, but 3 UDP;
    * neither: 1 / 3.

    So the flags are required for WebRTC. Routing alone stopping WebSockets has
    its own test.
  * Static-file path traversal returns 404.
* **Residual:**
  * The lockdown is inside Chromium, not at the OS. A compromise of Chromium's
    network service, or a bug in how it applies its flags, would have the host's
    network. A per-worker network namespace or a container egress policy is the
    stronger boundary; it is not implemented.
  * The DNS rule is configured and pinned by a unit test. No test observes DNS
    packets directly.
  * `LIVEDESK_BROWSER_EGRESS_LOCKDOWN=0` turns the flags off. This is explicit and
    not recommended.

**A5: Cross-user leakage in a shared browser.**
* **Mitigation:**
  * one browser context per session (cookies, storage, cache);
  * optionally one Chromium per session (`LIVEDESK_BROWSER_ISOLATION=process`).
* **Evidence:**
  * `test_two_sessions_share_chromium_but_not_cookies_storage_or_navigation`, in
    both modes;
  * `test_process_isolation_a_crash_loses_only_that_users_session`.
* **Residual:** this is not a container boundary (docs/DEPLOYMENT.md).

**A6: Chromium compromise.**
* **Mitigation:**
  * Chromium's own sandbox, on by default since v0.2 (v0.1 always ran with
    `--no-sandbox`, Playwright's default);
  * a failed sandboxed launch is an error, never a silent fallback;
  * process isolation as above.
* **Evidence:** `test_chromium_sandbox_real.py`, which reads `/proc` command lines;
  a mutation turning the default off fails it.
* **Residual:**
  * an escape from Chromium's sandbox runs as the server's uid;
  * a container or VM per user is future work;
  * for mutually untrusted users, deploy one instance per trust domain.

### Data

**D1: Audit integrity.**
* **Mitigation:** every record is hash-chained to the previous one, and the chain
  is persisted record by record.
* **Evidence:**
  * `test_audit_chain_detects_tampering` (file);
  * `test_tampering_with_the_persisted_audit_is_detected` (a modified database row
    breaks verification);
  * `test_websocket_drives_the_agent_and_the_audit_is_persisted`.
* **Residual:**
  * the chain proves *consistency*, not *origin*: anyone who can write the database
    can rewrite a whole chain consistently;
  * it is not cryptographically signed, and there is no external anchoring;
  * protect database write access accordingly.

**D2: Secrets.**
* **Mitigation:**
  * keys only from the environment;
  * redaction by key name and by pattern in logs;
  * the database password is masked in the startup configuration line;
  * `.env.example` holds no values;
  * the image's build context is an allowlist;
  * benchmark provenance records only *whether* a key was present;
  * the metrics token is compared in constant time.
* **Evidence:**
  * `test_logs_carry_correlation_ids_and_no_secrets`;
  * `test_the_password_never_appears_in_the_logged_summary`;
  * `test_env_example_documents_every_variable_and_holds_no_secret`;
  * `test_dockerignore_is_an_allowlist_that_cannot_ship_secrets`;
  * `test_provenance_names_variables_but_never_records_their_values`.

**D3: Audio privacy.**
* **Mitigation:**
  * the microphone exists only in the local CLI, behind an explicit flag and a
    consent prompt;
  * audio is held in a bounded in-memory ring and never written;
  * screenshots are never stored;
  * instruction text is not persisted; the audit holds actions (typed text cut to
    24 characters), approvals and outcomes;
  * the web client does not capture audio.
* **Evidence:**
  * `test_session_writes_only_the_audit_log_and_it_holds_no_pixels_or_audio`;
  * hardware tests are opt-in (`LIVEDESK_ALLOW_MIC=1`).
* See [PRIVACY.md](PRIVACY.md).

**D4: Retention.**
* **Mitigation:** `livedesk admin purge --older-than-days N` deletes ended sessions
  and their audit trails, and expired sign-ins. Live sessions are never touched.
* **Evidence:** `test_purge_deletes_only_old_ended_sessions_and_their_audit`.
* **Residual:** purging is manual (schedule it); there is no automatic expiry.

### Availability and cost

**R1: Denial of service.**
* **Mitigation:**
  * WebSocket messages are capped at 16 KiB; more than 20 invalid messages close the
    socket;
  * at most `LIVEDESK_INSTRUCTIONS_PER_MINUTE` instructions per agent session (a
    token bucket that survives reconnects);
  * session limits are global and per user, and refuse rather than evict;
  * a maximum session duration;
  * the screenshot stream is capped at 2 fps;
  * request bodies are size-bounded by their schemas.
* **Evidence:**
  * `test_oversized_and_repeated_invalid_messages_are_bounded`;
  * `test_instruction_floods_are_rate_limited_across_reconnects`;
  * `test_limits_refuse_instead_of_evicting`;
  * `test_sessions_are_labelled_limited_and_owned`.
* **Residual:**
  * no global HTTP rate limit (put one at the proxy);
  * Chromium memory bounds the session count (docs/DEPLOYMENT.md, sizing).

**R2: Model spending abuse** (only with `LIVEDESK_SERVER_MODEL=anthropic`).
* **Mitigation:**
  * a USD and request cap per agent session, checked *before* each call;
  * the instruction rate limit;
  * no fallback to another model;
  * startup refuses `anthropic` without an explicit `LIVEDESK_BUDGET_USD`.
* **Evidence:** the usage-meter tests and the settings tests.
* **Residual:**
  * no cumulative per-user or per-day budget: a user can start new sessions one
    after another;
  * accounts are admin-created only;
  * set a spending limit in the provider console too.

### Supply chain and deployment

**P1: Dependencies and images.**
* **Mitigation:**
  * `uv.lock` with hashes; `--locked` installs;
  * base images pinned by digest;
  * Chromium pinned by Playwright's version.
* **Evidence:**
  * `pip-audit` 2.9.0 over the locked dependencies (all extras): no known
    vulnerabilities, 2026-12-20;
  * `bandit` 1.8.6 over `src/`: no medium or high findings;
  * hadolint: clean.
* **Residual:** these are point-in-time scans. The CI does not run them on a
  schedule.

**P2: Misconfiguration.**
* **Mitigation:** `livedesk serve` refuses unsafe settings, such as plain-http
  origins with Secure cookies, insecure cookies on a non-local origin, a short
  metrics token, or a paid model without a budget.
* **Evidence:** `tests/server/test_settings.py`, and
  `test_fly_config_passes_the_servers_own_startup_validation`.

## WebSocket and WebRTC from page script (found and fixed in v0.2)

Playwright's request routing intercepts HTTP(S), but not WebSocket handshakes or
WebRTC UDP. Before the fix, page script reached a local listener over both. v0.1
had the same gap. It was less exposed there, because the sandbox served only
LiveDesk's own pages, but a page-injected script could have used it. A4 records the
fix and the measurements.

## Not covered

**Stated plainly:**
* **Process isolation is not container isolation.** `LIVEDESK_BROWSER_ISOLATION=
  process` gives each session its own Chromium process tree. All of them still run
  as the same OS user, on the same filesystem and network namespace as the server.
* **The audit chain is not cryptographically signed.** It is a SHA-256 hash chain.
  It detects edits to individual records (tested on the persisted database), but
  anyone with write access to the database can rewrite a whole chain consistently.
* **The login throttle is process-local.** It lives in one server process's memory,
  so several replicas each throttle separately, and a restart resets it.
* **There is no per-user cumulative model budget.** Budgets are per agent session.
  A user can open sessions one after another, bounded only by the session limits
  and the instruction rate.
* **No live model calls have been made.** The Anthropic planner is implemented and
  tested offline only, through the real SDK with a mocked HTTP transport. Every
  result in this repository uses the deterministic mock planner.

**Also not covered:**

* No external penetration test, and no fuzzing of the WebSocket protocol beyond
  schema validation.
* No live-model red-teaming (no paid calls, by decision).
* No container-level isolation per user.
* No MFA, no account lockout notification, no admin audit of account changes.
