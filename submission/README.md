# LiveDesk AI v0.2: submission package

A real-time, voice-driven computer-use agent:
* four concurrent loops (observe, listen, infer, execute);
* admission-time validation of every action;
* barge-in through versioned intent;
* a sandboxed browser;
* in v0.2, a multi-user control plane.

**Status: locally runnable and cloud-deployable. Not publicly deployed: there is
no public URL.** Every measured result uses a deterministic mock planner, which is
not AI. Real local speech engines were run on recorded and synthetic speech. A
person at a real microphone, a live paid model and a cloud deployment are owner
actions that have not been run.

| # | Document |
|---|---|
| 1 | [Overview, problem, what is novel](01-overview.md) |
| 2 | [Architecture and data-flow diagrams](02-architecture.md) |
| 3 | [Installation and configuration](03-install-configure.md) |
| 4 | [User journeys](04-user-journey.md) |
| 5 | [**What is real and what is simulated**](05-real-vs-simulated.md) |
| 6 | [Benchmarks: methodology, results, statistics, raw data](06-benchmarks.md) |
| 7 | [Security report](07-security.md), with the full [threat model](../docs/SECURITY.md) and [privacy](../docs/PRIVACY.md) |
| 8 | [Deployment architecture and rollback](08-deployment.md) |
| 9 | [Limitations](09-limitations.md) |
| 10 | [Reproduction commands and the release gate](10-reproduce.md) |
| 11 | [Demonstration script](11-demo-script.md) |
| 12 | [Owner-only actions](12-owner-actions.md) |
| — | [Screenshots](screenshots/) of the running application (captured by `scripts/capture_screenshots.py`) |

Source: https://github.com/rajveer100704/livedesk-ai (branch `v0.2-dev`;
`v0.1.0` is the public baseline tag). Licence: Apache-2.0. Piper TTS is GPL and
installed separately, never bundled.
