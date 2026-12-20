# Model integration (Claude)

> **Status:** the Claude adapter is implemented and tested **offline only**. Tests
> drive the real `anthropic` SDK through a mocked HTTP transport. No live request has
> been made, so there are no real-model results yet. A live evaluation needs an API
> key and a spending budget from the owner (plan item P4.2).

## Using it
```bash
uv sync --inexact --extra anthropic
ant auth login            # or: export ANTHROPIC_API_KEY=...
uv run livedesk ui --model anthropic --budget-usd 0.50
```
On start, the CLI prints that real, billed calls will be made, and the session cap.
At the end it prints tokens and the estimated cost. The `model_usage` record also
goes to the audit log.

| Setting | Default | Override |
|---|---|---|
| Model | `claude-opus-5-5` | `LIVEDESK_MODEL` |
| Effort | `low` (a few UI actions per request; time to first action dominates) | `LIVEDESK_EFFORT` |
| Session spending cap | $0.50 | `--budget-usd`, `LIVEDESK_BUDGET_USD` |
| Session request cap | 100 | `LIVEDESK_MAX_REQUESTS` |
| Refusal fallback | server-side, `fallbacks: "default"` | none |

## Request
* **System prompt:** the NDJSON output contract, the trust boundary and the tool
  catalogue. It is marked `cache_control` because it is identical on every request.
* **User turn:** the screenshot (base64 JPEG, scaled), then text built by
  `inference/context.py`.
* **Streaming:** text deltas are parsed into actions as they arrive. The first action
  can run before the response ends. The SDK's own retries are off; the inference
  loop owns retries and timeouts.

## Trust boundary (prompt injection)
Only the user instruction is from the user. Element labels, the URL, labels quoted in
the action history, and all text in the screenshot come from the page. They are
**untrusted data**:

* **Encoded:** JSON-encoded, with `<` and `>` escaped, so page text cannot close
  the block or start a new line that looks like an instruction (tested, and
  mutation-checked).
* **Capped:** labels at 80 characters, the URL at 200, history entries at 120.
* **Declared:** fenced in one `<page_content>` block, which the system prompt says
  must never be followed. If the page asks for credentials, payment, personal data
  or an unrequested action, the model is told to stop with `done` and explain.

This lowers the risk; it cannot remove it. Admission control, risk classification and
approvals apply to every proposed action, whatever the model says.

## Context budget
The element list grows with the page. Elements are ranked: enabled and on screen
first, then the rest, each in page order. They are dropped from the end until the
text fits 3,000 estimated tokens, and the prompt states how many were omitted.
History keeps the last 8 entries. Estimates use about 3.5 characters per token, and
width × height / 750 for images. The real counts come back in the response usage.

## Cost and budget (D-036)
* **Cost** is estimated from reported tokens (input, output, cache reads, cache writes)
  and a dated price table (`inference/usage.py`, as of 2026-11-03). A model missing
  from the table cannot run: the cap could not be enforced.
* **Before each request**, the guard refuses if the request cap is reached, or if
  the amount spent plus the estimated input cost plus a 4,000-token output reserve
  would exceed the cap. Nothing is sent, and the inference fails loudly
  (`inference.failed`, "budget: ...").
* **Overshoot** is at most one request's output beyond its reserve.
* **Partial streams:** a stream abandoned midway (barge-in) is charged its estimated
  input, because it may be billed. A request that never left the machine (missing
  credentials) is not counted.

## Failure behaviour, and no fallback
| Failure | Classified as | Effect |
|---|---|---|
| 429, 529, 5xx, connection, timeout | transient | bounded retries with backoff |
| 400, 401, 403, 404 | fatal | `inference.failed`; the user sees the error |
| Missing credentials | fatal | "no Anthropic credentials: run `ant auth login` or set ANTHROPIC_API_KEY" |
| Budget exhausted | fatal | `inference.failed`; nothing sent |
| `refusal` stop reason (after the server-side fallback) | fatal | `inference.failed`, with the refusal category |
| Any other adapter exception | fatal for that request | logged with traceback; `inference.failed`; the loop keeps running |

The session **never** switches to the mock model. The model is chosen once, by the
user. Mock results are labelled `mock` everywhere and never mixed with real results.

## Evidence
| Claim | Evidence | Category |
|---|---|---|
| Request shape, streaming, error classes, refusal | `tests/unit/test_anthropic_adapter.py` | Real SDK, mocked transport |
| Trust boundary cannot be broken by page text | `tests/unit/test_model_context.py` (2 mutations caught) | Unit |
| Usage and cache tokens metered; a refused request sends nothing; partial streams charged | `tests/unit/test_anthropic_adapter.py` | Real SDK, mocked transport |
| A real-adapter session plans, executes and audits usage; an exhausted budget fails loudly with no fallback | `tests/integration/test_claude_runtime.py` | Real SDK, mocked transport |
| Unexpected adapter errors no longer kill inference silently (a v0.1 bug) | `tests/integration/test_model_failures.py` (mutation-checked) | Integration |
| Task success, latency and cost with the real model | — | **Blocked: API key and budget (owner)** |
| Resistance to prompt injection with the real model | — | **Blocked: API key and budget (owner)** |
