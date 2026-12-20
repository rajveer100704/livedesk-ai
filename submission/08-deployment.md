# 8. Deployment architecture and rollback

Full guide: [docs/DEPLOYMENT.md](../docs/DEPLOYMENT.md).

**Status: locally runnable and cloud-deployable. Not deployed, and no public URL
exists.**
* Paid hosting was not authorised (owner decision 5).
* Docker is not installed on the development machine. The container artifacts were
  checked statically: hadolint, the compose-spec schema, a replay of the build steps
  against the build context, and a replay of the container's runtime commands on a
  real PostgreSQL 16.16.

```mermaid
flowchart LR
  U[Users] -->|HTTPS| EDGE["TLS edge / proxy<br/>(Fly proxy or your own)"]
  EDGE -->|"HTTP + WebSocket<br/>fly-client-ip"| APP["app container<br/>livedesk serve (uid 10001, tini)<br/>read-only root, no capabilities"]
  APP -->|asyncpg| PG[("PostgreSQL 16<br/>internal network,<br/>persistent volume")]
  MIG["migrate (one-shot)<br/>livedesk db upgrade"] --> PG
  APP --> CHR["Chromium: a context per session,<br/>or a process each (sandbox on)"]
```

| Piece | Compose (local) | Fly.io (prepared) |
|---|---|---|
| App | `app` service, 2 GB, 2 CPUs, port on 127.0.0.1 | One `shared-cpu-1x` Machine, 1 GB, auto-stop when idle; set for the synthetic surface (use 2 GB or more for Chromium: 3 sessions add 335 MB PSS with contexts, 575 MB with processes) |
| Database | `db` service, volume `db-data`, internal network | `fly postgres create` + `attach` (`DATABASE_URL`) |
| Migrations | `migrate` service, before `app` | `release_command = "livedesk db upgrade"` |
| Health | `HEALTHCHECK /healthz`; `/readyz` checks the database | `/readyz` check |
| Shutdown | SIGTERM, 30 s grace; sessions end, audit flushed | `kill_timeout = 30` |

**Single instance:** agent sessions live in one process's memory, so run one
Machine. Scale up, not out, until the worker protocol exists.

**Rollback:**
* **App:** `fly deploy --image <previous>`, or rebuild the previous commit with
  compose.
* **Schema:** migrations are additive, so rolling back the code never needs a schema
  downgrade. A downgrade is a manual, backed-up step.
* **Data:** run `pg_dump` before each migration.

**Cost:** none incurred. A deployment would bill:
* the Machine while it is running;
* the Postgres cluster, which is billed even while the app is idle;
* traffic;
* model calls, only if enabled, capped per session by `LIVEDESK_BUDGET_USD`.

Confirm current prices with the provider.
