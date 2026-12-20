# Browser workers

The agent operates a **sandboxed headless Chromium** through Playwright
(`adapters/browser.py`). One `PlaywrightSurface` is one page in its own browser
context. It provides both screen capture and actions.

## Sandbox
* Pages are served from the private origin `http://sandbox.livedesk.test` by request
  interception. No server or port is opened.
* **Every request to any other origin is aborted** at the network layer, in addition
  to the risk classifier's URL allowlist. Blocked URLs are recorded.
* Downloads are refused and service workers blocked. Each context starts with no
  cookies, profile or storage.
* The executor never trusts the element snapshot sent to the model. It hit-tests the
  live page (`document.elementFromPoint`) before clicking. The hit-test and the click
  are separate round trips; that residual gap is documented in the README.

## Many users: `BrowserSessionManager` (D-037)
`adapters/browser_sessions.py` hosts sessions for many users on one machine:

| Property | How |
|---|---|
| Isolation | One shared Chromium process; **one browser context per session**: cookies, localStorage, cache and navigation are not shared (tested on real Chromium; a mutation that shares a context fails the test) |
| Ownership | A session is bound to its creator. A lookup by another owner raises the same "no such session" error as a missing id, so ids cannot be probed |
| Ids | 128-bit random (`secrets.token_urlsafe(16)`) |
| Limits | `max_per_owner` (default 1) and `max_sessions` (default 4). Over a limit, creation is refused; existing sessions are never evicted |
| Expiry | Idle 600 s or lifetime 3600 s; `run()` reaps every 15 s |
| Crash recovery | If Chromium exits, its sessions are dropped and the next `create()` relaunches it |

**Memory** on this machine: 3 browser sessions add **335 MB (PSS) with shared contexts, or 575 MB with a
Chromium each**, P50 of 6 repetitions. The PSS splits shared pages between the
processes using them. The earlier summed-RSS figures (757 and 1,631 MB) counted
shared memory once per process and overstated the cost. Starting a later session
takes 95 ms with contexts and 898 ms with processes.
Source: `benchmarks/results/v0.2/runs/20261220T1055Z-526396d44/A-isolation/`.

## Setup
```bash
scripts/setup_browser.sh      # Playwright + Chromium (no sudo; libraries unpacked locally)
uv run livedesk demo --surface browser
make test-browser             # real-Chromium tests (also run by CI's full job)
```

## Evidence
| Claim | Evidence | Category |
|---|---|---|
| Ownership, limits, expiry, crash recovery, failing-close tolerance | `tests/unit/test_browser_sessions.py` | Fakes, FakeClock |
| Cookies, storage and navigation isolated on a shared Chromium | `tests/browser/test_browser_sessions_isolation.py` | Real Chromium |
| Sandbox: off-origin requests aborted, approvals, cancellation | `tests/browser/test_browser_e2e.py` | Real Chromium |
