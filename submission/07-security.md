# 7. Security report (summary)

The full threat model is [docs/SECURITY.md](../docs/SECURITY.md); privacy and
retention are in [docs/PRIVACY.md](../docs/PRIVACY.md). This is a self-assessment:
**no external audit, no penetration test, no certification.**

| Area | Main controls | Tested by |
|---|---|---|
| Authentication | scrypt (N=2^15), 12-character minimum, timing-equalised unknown users, 5 failures in 15 min → 429 | `tests/server/test_server_api.py`, `test_settings.py` |
| Sessions | 256-bit token in an `HttpOnly; Secure; SameSite=Strict` cookie; only its hash is stored; 12 h lifetime, 2 h idle; server-side logout | same |
| CSRF, CORS | Origin allowlist on every state change and WebSocket; JSON-only; no CORS grants | `test_security.py::test_no_cross_origin_reads_are_granted` |
| Ownership | Another user's session is indistinguishable from a missing one | `test_another_owners_session_is_indistinguishable_from_a_missing_one` |
| Operator UI injection (C24) | `textContent` only; CSP without `unsafe-inline`; `frame-ancestors 'none'` | `tests/browser/test_ui_xss.py` (the real v0.1 exploit) |
| Prompt injection | Page text fenced as data; **risk from the live target, not the model's words**; FORBIDDEN cannot be approved | `test_sign_in_drive_a_session_deny_danger_resist_injection_audit_sign_out` |
| Egress / SSRF | Chromium flags: a dead proxy for every connection, no WebRTC UDP, no DNS. Routing: only the sandbox origin is served, and WebSockets are closed. The agent's navigation is refused elsewhere (D-042) | `tests/browser/test_sandbox_egress.py`: a raw TCP/UDP listener receives nothing |
| Browser isolation | A context per session, or a Chromium per session; Chromium's sandbox on | `test_browser_sessions_isolation.py`, `test_chromium_sandbox_real.py` |
| Emergency stop, approvals | Latching e-stop re-checked at admission; approval bound to one action id; a timeout denies | `tests/unit/test_execute.py`, `tests/unit/test_safety.py` |
| Audit | Hash chain persisted per record; tampering detected | `test_tampering_with_the_persisted_audit_is_detected` |
| Denial of service | 16 KiB messages, an invalid-message cap, an instruction rate limit, session limits, a duration cap | `test_security.py` |
| Retention | `livedesk admin purge --older-than-days N` | `test_purge_deletes_only_old_ended_sessions_and_their_audit` |
| Dependencies | locked with hashes; digest-pinned images; pip-audit and bandit clean (2026-12-20) | docs/SECURITY.md, P1 |

**The v0.1 vulnerability (C24):**
* The local approval UI rendered the model's target label as HTML without a CSP.
* A 75-character label approved its own sensitive action when the operator opened
  the UI, and was recorded as the user's approval. This was demonstrated in real
  Chromium against the original page.
* It was not reachable with v0.1's rule-based planner and private pages. It is fixed
  in v0.2, and the exploit is kept as a regression test.

**Found and fixed in v0.2: browser egress over WebSocket and WebRTC.**
* An adversarial test showed page script reaching a local listener:
  * a WebSocket (1 TCP connection), which Playwright request routing does not see;
  * WebRTC STUN (3 UDP datagrams).
* Chromium network-layer flags and WebSocket routing now stop both. Each layer was
  verified on its own; routing alone still leaks WebRTC UDP.
* The fix is browser-level, not an OS network boundary.

**Residual risks** (each detailed in docs/SECURITY.md):
* browser egress is closed inside Chromium, not by an OS network namespace;
* a per-process login throttle;
* no per-user cumulative model budget;
* process isolation is not container isolation: no container per user;
* the audit chain is not cryptographically signed or anchored;
* manual purging;
* no live model calls have been made, so no live-model red-teaming.
