# Deployment (v0.2)

LiveDesk is **locally runnable and cloud-deployable. It is not publicly deployed.**
A real deployment creates billable resources and needs the owner's account, so none
has been made (see "Owner actions" at the end).

The deployable unit is the control plane: the `server` extra, the web client and
the agent runtimes. Design: D-038, D-040. API and configuration: [API.md](API.md).

## What was verified, and how

No container could be built here: Docker is not installed in this WSL distribution.

| Check | Result | Method |
|---|---|---|
| Dockerfile lint | pass, no findings | hadolint 2.12.0, checksum verified |
| `compose.yaml` structure | valid | the official compose-spec JSON schema, after Compose-style interpolation; the `${POSTGRES_PASSWORD:?}` guard fires when unset |
| Build context and build steps | pass | the Dockerfile's two `uv sync` steps replayed against only the `.dockerignore` allowlist: dependencies resolve from `pyproject.toml` and `uv.lock` alone (layer cache), the project installs non-editable, no dev tools in the venv (357 MB) |
| Chromium build | headless shell v1260 | `playwright install --dry-run --only-shell` from the image venv: the same build the browser tests use |
| Runtime replay | pass | from that venv, against a real PostgreSQL 16.16, using compose's environment. Steps: `livedesk db upgrade` (the `migrate` service), `serve --check`, `admin create-user`, `serve`, the image's exact HEALTHCHECK command (exit 0), `/readyz`, sign-in, a session, a `/metrics` scrape, then SIGTERM (exit 143 after graceful shutdown; the session was recorded as ended by `server shutdown`). All 25 log lines were JSON, and the database password appeared in none |
| Security properties | enforced in CI | `tests/unit/test_deploy_config.py`: digest pins, non-root user, tini, allowlist, compose hardening, the Fly env passing the server's own startup validation, `.env.example` completeness |
| Graceful shutdown | enforced in CI | `tests/server/test_graceful_shutdown.py`: a real SIGTERM to `livedesk serve` with a live session. Removing the shutdown hook fails it |

**Not verified, because Docker was unavailable:**

* the image actually building, including the `apt` and Playwright `--with-deps` layer;
* its size;
* the read-only root with tmpfs at runtime;
* Chromium's sandbox inside a container (see the worker boundary section);
* `docker compose up` end to end.

The first command on a machine with Docker is in "Owner actions".

## Local stack (Docker Compose)

```bash
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(24))"   # paste as POSTGRES_PASSWORD in .env
docker compose up --build -d          # db → migrate (one-shot) → app
docker compose run --rm app livedesk admin create-user alice
open http://localhost:8000
docker compose down                   # data stays in the db-data volume
```

What the stack does:

* **PostgreSQL 16**, pinned by digest. It has a persistent `db-data` volume and is
  only on an `internal: true` network, so it is never reachable from outside.
* **`migrate`** runs `livedesk db upgrade` once. The app starts only after it
  succeeds.
* **`app`** is hardened:
  * a non-root user (uid 10001) and a read-only root filesystem, with tmpfs for
    `/tmp` and home;
  * `cap_drop: ALL` and `no-new-privileges`;
  * the port is published on loopback only;
  * resource limits: 2 GB of memory, 2 CPUs, 512 pids;
  * `stop_grace_period: 30s`, so live sessions stop and flush their audit
    (uvicorn's graceful timeout is 20 s).

To publish beyond localhost, put a TLS-terminating proxy in front, then set
`LIVEDESK_INSECURE_COOKIES=0` and `LIVEDESK_ALLOWED_ORIGINS=https://your.host`.
`livedesk serve` refuses to start on unsafe combinations, such as plain-http
origins with Secure cookies, or insecure cookies with a non-local origin.

## Image

`Dockerfile`, two stages:

* **build:** `uv sync --locked --no-dev`, with the extras from the `EXTRAS` build
  argument (default `server browser anthropic`).
  * Add `stt` for local speech models. The web client does not stream audio yet,
    so it is off by default.
  * `WITH_PIPER=1` adds Piper TTS. It is GPL-3.0-or-later, so such an image is a
    GPL distribution; it is off by default.
* **runtime:** the same base image (`python:3.12-slim-bookworm`, pinned by digest),
  plus:
  * `tini` as PID 1, so Chromium's child processes are reaped;
  * Chromium's headless shell, the build pinned by the locked Playwright, with
    exactly its system libraries;
  * a non-root user;
  * `HEALTHCHECK /healthz`;
  * `STOPSIGNAL SIGTERM`.
* **No migrations at start-up:** schema changes run as a separate step (compose's
  `migrate`, or Fly's `release_command`), never concurrently from several replicas.

To refresh the digests, re-resolve the tags, then rebuild and run the tests. The
lookup date is in the Dockerfile.

## Fly.io (prepared, not deployed)

`fly.toml` targets one `shared-cpu-1x` Machine with 1 GB for the synthetic surface;
`LIVEDESK_SURFACE=browser` needs 2 GB or more.

* **One Machine:** agent sessions live in one process's memory, so a second Machine
  would receive WebSockets for sessions it does not hold.
* **Cost when idle:** `auto_stop_machines = "stop"` with `min_machines_running = 0`
  stops the Machine when idle, so an unused app costs nothing for compute. It does
  not stop under an open WebSocket.
* **Migrations:** `release_command = "livedesk db upgrade"` runs before each
  release.
* **Client address:** `LIVEDESK_CLIENT_IP_HEADER=fly-client-ip`, which Fly's proxy
  overwrites, so the login throttle sees real client addresses. Trusting
  `X-Forwarded-For` from `*` would let clients choose their own address.
* **Database:** `fly postgres attach` sets `DATABASE_URL`. Its `postgres://...?sslmode=`
  form is converted for asyncpg automatically.
* **Default model:** `LIVEDESK_SERVER_MODEL=mock`. Switching to `anthropic` makes
  every session bill, and needs `LIVEDESK_BUDGET_USD` and an `ANTHROPIC_API_KEY`
  secret.

**Cost implications** (owner to confirm against Fly's current pricing; none incurred):

* one small Machine while in use;
* a Postgres cluster: Fly's managed Postgres is billed even when the app is idle;
* traffic;
* real-model calls, if enabled, at the per-token prices in D-036, capped per
  session by `LIVEDESK_BUDGET_USD`.

### Rollback

* **App:** `fly releases`, then `fly deploy --image <previous image ref>`. With
  compose, rebuild from the previous commit and run `docker compose up -d`.
* **Schema:** migrations are additive, and the only one so far is `0001`. Rolling
  back the code never requires rolling back the schema. `livedesk db downgrade` is
  deliberately not a CLI command: a schema downgrade is a manual, reviewed,
  backed-up operation (`alembic downgrade` via `livedesk.server.migrate.downgrade`).
* **Data:** back up before every migration, with `pg_dump`, or Fly's snapshots for
  its Postgres.

## Browser worker boundary (read before exposing to untrusted users)

How strongly users are separated depends on deployment choices:

| Layer | What it separates | Status |
|---|---|---|
| Browser context per session (D-037) | cookies, storage, cache, permissions | default (`LIVEDESK_BROWSER_ISOLATION=context`); tested in real Chromium |
| Chromium process per session | renderer, GPU and network processes, and crash blast radius | `LIVEDESK_BROWSER_ISOLATION=process`; tested in real Chromium, and set in `fly.toml` |
| Chromium's own sandbox | a compromised renderer from the OS | **on by default since v0.2**. Playwright turns it off; LiveDesk turns it on, and a failed launch stops with a clear error instead of silently running unsandboxed. Verified: no `--no-sandbox` on the real process. Needs unprivileged user namespaces |
| Container or VM per user | everything, including the uid, the filesystem and the kernel attack surface | **not implemented**. All sessions run as one uid in one container |

**What this means:**

* Contexts and processes protect users from each other's web state and from
  crashes.
* They are not a security boundary against an attacker who exploits Chromium. A
  renderer exploit that escapes Chromium's sandbox runs as the container's user,
  next to the other users' sessions and the server process.
* Separate browser contexts are not equivalent to separate containers.

For mutually untrusted users, the intended design is one worker Machine or
container per session, behind the control plane, with no credentials of its own.
That worker protocol is future work.

Until it exists:

* run one deployment per trust domain (a team, or a single user);
* keep Chromium's sandbox on;
* keep the agent on the sandbox site, which is the only origin the browser surface
  permits (D-028).

**Chromium's sandbox on Ubuntu 23.10 and later hosts** (including GitHub's
`ubuntu-24.04` runners): AppArmor restricts unprivileged user namespaces, so a
sandboxed launch fails with the hint above. Fix it on the host with
`sysctl kernel.apparmor_restrict_unprivileged_userns=0`, or with an AppArmor profile
for the Chromium binary. CI does the former, so the sandbox stays on and its test
stays meaningful there.

**Chromium's sandbox in containers:**

* Docker's default seccomp profile blocks the user namespaces the sandbox needs, so
  `LIVEDESK_SURFACE=browser` under plain Docker will likely fail at launch with an
  error naming `LIVEDESK_CHROMIUM_SANDBOX`. The fix is a seccomp profile that
  allows them.
* `LIVEDESK_CHROMIUM_SANDBOX=0` is the explicit, weaker alternative.
* On Fly.io, each Machine is a Firecracker microVM, and the sandbox is expected to
  work. Neither case has been tested here.

## Sizing

Measured locally:

* 3 browser sessions add **335 MB (PSS) with shared contexts, or 575 MB with a
  Chromium each**, P50 of 6 repetitions. The PSS splits shared pages between the
  processes using them. The earlier summed-RSS figures (757 and 1,631 MB) counted
  shared memory once per process and overstated the cost. Starting a later session
  takes 95 ms with contexts and 898 ms with processes.
  Source: `benchmarks/results/v0.2/runs/20261220T1055Z-526396d44/A-isolation/`.;
* a synthetic-surface session adds little beyond the server's base footprint.

Set `LIVEDESK_MAX_AGENT_SESSIONS` so that sessions × per-session memory fits the
container limit with headroom. Over the limit, new sessions are refused (429);
existing ones are never evicted.

## Owner actions

1. **Docker check** (on a machine with Docker; free):

   ```bash
   docker compose build && docker compose up -d
   docker compose ps
   curl -s localhost:8000/readyz
   ```

   Report the image size, and any failure in the `apt` or Playwright layer.
2. **Browser mode in a container:**

   ```bash
   LIVEDESK_SURFACE=browser docker compose up -d
   ```

   Then start a session. If launch fails on the sandbox, choose between a seccomp
   profile and `LIVEDESK_CHROMIUM_SANDBOX=0`.
3. **Fly.io (billable):**

   ```bash
   fly launch --no-deploy --copy-config
   # set app and LIVEDESK_ALLOWED_ORIGINS in fly.toml
   fly postgres create
   fly postgres attach
   fly deploy
   fly ssh console -C "livedesk admin create-user <name>"
   ```

   Only after that, and after independently checking `https://<app>.fly.dev/readyz`
   and a sign-in, may the URL be reported as deployed.
