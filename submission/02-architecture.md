# 2. Architecture and data flow

Full design: [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md). Decisions: [docs/DECISIONS.md](../docs/DECISIONS.md).

## System

```mermaid
flowchart LR
  subgraph Client["Operator's browser"]
    WC["Web client<br/>(static ES modules, strict CSP)"]
  end
  subgraph CP["Control plane (livedesk serve, one process)"]
    API["REST API<br/>auth, sessions, audit, diagnostics"]
    WS["WebSocket livedesk.v1<br/>events, state, frames, instruct, approve, stop"]
    AM["AgentManager<br/>limits, ownership, session_metrics"]
    subgraph RT["Runtime per agent session"]
      OBS[Observe] --> INF[Infer]
      LIS[Listen] --> INF
      INF --> EXE[Execute]
      OBS --> EXE
      SAF["Safety: risk, approvals, e-stop, audit chain"] --- EXE
    end
    BSM["BrowserSessionManager<br/>context or process per session"]
    MET["Metrics, /metrics, structured logs"]
  end
  DB[("PostgreSQL / SQLite<br/>users, auth_sessions,<br/>agent_sessions, audit_events")]
  CHR["Headless Chromium<br/>(sandboxed; sandbox origin only)"]
  ANT["Anthropic API<br/>(only with --model anthropic;<br/>not run in this project)"]
  WC -- "HTTPS + HttpOnly cookie" --> API
  WC -- "WSS (Origin-checked)" --> WS
  API --> AM --> RT
  WS --> RT
  RT --> BSM --> CHR
  INF -. optional .-> ANT
  AM --> DB
  API --> DB
  RT --> MET
```

## Data flow: one spoken instruction (local voice CLI)

```mermaid
sequenceDiagram
  participant U as User
  participant L as Listen (VAD → STT)
  participant I as Intent manager
  participant M as Infer (streaming model)
  participant O as Observe (latest frame)
  participant E as Execute (validate → admit → act)
  participant B as Browser (sandbox)
  U->>L: speech starts
  L->>I: hold (dispatch paused)
  U->>L: "search for flights"
  L->>I: final transcript → commit intent v1
  I->>M: plan v1 on the latest frame
  O-->>M: frame n
  M-->>E: action 1 (NDJSON line, while still streaming)
  E->>O: fresh frame, fingerprint, live hit-test
  E->>E: risk, approval if sensitive, atomic admission
  E->>B: click
  U->>L: "actually open my calendar" (barge-in)
  L->>I: hold, then commit v2
  I-->>M: cancel v1 request
  I-->>E: reject queued v1 actions (STALE_INTENT)
  I->>M: plan v2 from the current screen
```

## Data flow: the web client

1. The client signs in (`POST /api/v1/auth/login`) and receives an
   `HttpOnly; Secure; SameSite=Strict` cookie. Only the token's SHA-256 is stored.
2. `POST /api/v1/sessions` creates an agent session: a Runtime, plus a browser
   context or process when `LIVEDESK_SURFACE=browser`.
3. The client opens `wss://…/api/v1/sessions/{id}/ws` (Origin-checked), sends
   `hello`, and receives:
   * a `welcome`, then
   * streamed `event`, `state` and, on request, `frame` messages (≤ 2 fps).
4. `instruct` commits a typed instruction (rate-limited). `approve`, `stop` and
   `mode` drive safety.
5. Every audit record is persisted in hash-chain order, and
   `GET /api/v1/sessions/{id}/audit` returns it.

## Trust boundaries

See [docs/SECURITY.md](../docs/SECURITY.md).
* Client input, page content, model output and microphone input are untrusted.
* The browser can reach only the sandbox origin.
* Approvals come only from the session owner's UI.
