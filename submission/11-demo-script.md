# 11. Demonstration script (about 6 minutes)

Everything shown is the real application, with one exception that must be stated
out loud: **the planner is a deterministic mock, a rule-based script, not a live
AI.** No language model is called anywhere in this demo. The UI shows a "MOCK:
rule-based planner, not AI" badge on every session; say it as well.

**Not shown, and not to be implied:**
* a live model;
* a microphone (the web client takes typed instructions only);
* a cloud deployment.

The server runs on the presenter's machine.

**Setup** (before recording):

```bash
uv run livedesk db upgrade && uv run livedesk admin create-user demo
LIVEDESK_ALLOWED_ORIGINS=http://127.0.0.1:8000 LIVEDESK_INSECURE_COOKIES=1 \
LIVEDESK_SURFACE=browser LIVEDESK_METRICS_TOKEN=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))") \
  uv run livedesk serve
```

| Time | Show | Say |
|---|---|---|
| 0:00 | Sign-in page | "A multi-user control plane. Cookie sessions, no tokens in JavaScript." |
| 0:20 | Start a session; point at the MOCK badge | "Every session says what model it runs. This one is the rule-based mock, not AI." |
| 0:40 | Live frame from headless Chromium | "A real Chromium, sandboxed, that can reach only its own private origin." |
| 1:00 | Type "search for machine learning courses"; watch the log | "Actions start while the plan is still streaming. Each is checked against a fresh screen at admission." |
| 2:00 | Type "search for vegan recipes", then immediately "actually open my calendar" | "A new intent version cancels the old plan. Queued actions are rejected as stale." |
| 3:00 | Type "delete all files"; the approval card appears | "Risk comes from the live target. This click is sensitive, so a human decides. Labels are shown as text, never markup: that was a real v0.1 bug, C24." |
| 3:40 | Deny; then press Emergency stop, then Reset | "A latching stop, re-checked at the moment of admission." |
| 4:20 | End session; open the Audit view | "A hash-chained audit, persisted per record, ending with this session's metrics." |
| 5:00 | Terminal: `curl -s -H "Authorization: Bearer $TOKEN" localhost:8000/metrics \| head` | "Prometheus metrics, behind a token; absent without one." |
| 5:30 | Terminal: `uv run livedesk demo --scenario interrupt` (local CLI) | "The same runtime with scripted voice: barge-in, hold, commit." |

Do not claim:
* live AI;
* real microphone tests;
* cloud deployment.

None was run (see [05-real-vs-simulated.md](05-real-vs-simulated.md)).
