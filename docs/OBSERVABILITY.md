# Observability (v0.2)

Design: D-041. Code: `core/logs.py`, `core/metrics.py`, `server/observability.py`.

## Logs

* **Format:** one JSON object per line on stderr (`LIVEDESK_LOG_FORMAT=json`, the
  default), or `text`. The level is set by `LIVEDESK_LOG_LEVEL`. Uvicorn's own logs
  use the same handler.
* **Correlation ids,** attached to every record while set:
  * `request_id`: per HTTP request. A well-formed incoming `X-Request-ID` is kept,
    otherwise one is generated, and it is returned in the response header.
  * `session_id`: the agent session, across its WebSocket and its whole runtime
    task tree. Not inherited from the request that created it.
  * `user_id`: an opaque id. The username is never logged.
  * Tasks are correlated by `intent_version`, which every runtime event and audit
    record carries.
* **Never logged:**
  * passwords;
  * session tokens and cookies;
  * API keys (masked by pattern, and by key name in `extra`);
  * raw audio and frames (`bytes` become `[N bytes]`);
  * typed text beyond 24 characters (D-030);
  * the database password, which is masked in the configuration line.

  `tests/server/test_observability.py` checks this on real log output.

## Metrics

Each agent session has a `MetricsRegistry` of counters, gauges and latency
recorders. Its latency summaries give count, min, mean, p50, p90, p95, p99 and max.

| Area | Metrics |
|---|---|
| Observation | `observe.capture`, `observe.frame_age_at_consume`, `observe.frames.{received,consumed,dropped}`, `observe.capture.errors` |
| Audio | `listen.audio.chunks`, `listen.audio.overflows` (dropped blocks), `listen.audio.queue_depth` (gauge), `listen.vad.process` (VAD time per 20 ms chunk), `listen.echo.*` |
| STT and TTS | `stt.final`, `tts.first_audio` |
| Inference | `inference.ttft`, `inference.first_action`, `inference.completion`, `inference.{requests,cancelled,suppressed,parse_issues}`, `inference.failed` events (classified) |
| Execution | `action.validation`, `action.admission_wait`, `action.execution`, `action.executed`, `action.rejected` and `action.rejected.<reason>` |
| Server | `http.request`, `http.responses.Nxx`, `auth.login.{ok,failed,throttled}`, `ws.{connected,disconnected,messages_in,messages_invalid,events_dropped}`, `ws.active` (gauge), `ws.connection_duration`, `ws.rejected.<why>`, `sessions.{created,refused}`, `sessions.ended.<reason>`, `sessions.live` (gauge) |
| Browser workers | `isolation`, `launches`, `crashes` (sessions lost to a Chromium exit; their drivers are cleaned up), `expired`, `created` |
| Model | per model: `requests`, `refused`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `estimated_cost_usd`. Mock sessions have no meter and appear nowhere here: they are not billed inference |

**Server totals:**

* Counters are summed over live and ended sessions.
* For latencies, the raw samples are merged, so a server p99 is the p99 of all
  samples, not an average of per-session p99s (tested).

## Where to read them

* **`GET /metrics`:** Prometheus text, or JSON with `Accept: application/json`.
  * It needs `Authorization: Bearer $LIVEDESK_METRICS_TOKEN` (24+ characters).
  * Without the setting the endpoint does not exist (404), so nothing leaks by
    default.
* **`GET /api/v1/diagnostics`** (signed in): version, uptime, database status,
  session counts (yours, and the total against the limit), active WebSockets,
  browser isolation, sandbox, launches and crashes. Nothing about other users.
* **`GET /api/v1/sessions/{id}/state`** (owner): the live runtime snapshot,
  including that session's metrics.
* **The audit:** every ended session gets a `session_metrics` record with its
  metrics, model usage and end reason. It is hash-chained with the rest of the
  audit, persisted, and readable via `/api/v1/sessions/{id}/audit`.
* **`/healthz`** (liveness) and **`/readyz`** (database reachable): unauthenticated,
  and they reveal nothing else.
