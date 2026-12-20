# 3. Installation and configuration

Tested on WSL2 Ubuntu 24.04 (x86_64, 4 CPUs, 4.8 GB) and in GitHub Actions on
`ubuntu-24.04`. Other platforms have not been verified.

## Local, from source

```bash
git clone https://github.com/rajveer100704/livedesk-ai.git && cd livedesk-ai
git checkout v0.2-dev
make sync-all        # uv sync --all-extras (Python 3.12 via uv)
make setup-browser   # Playwright's Chromium; missing system libraries go to .local-libs/ (no sudo)
make check           # ruff, format, mypy --strict, and the full test suite
```

Optional local speech engines:
* `make setup-stt`: faster-whisper, MIT. Models are downloaded on first use.
* `make setup-tts`: Piper, which is **GPL-3.0**, so it is installed separately and
  only after a prompt. The voice is checked against a pinned SHA-256.

## The multi-user server

```bash
uv run livedesk db upgrade                     # SQLite (livedesk-server.db) unless a database URL is set
uv run livedesk admin create-user alice        # prompts for a 12+ character password
LIVEDESK_ALLOWED_ORIGINS=http://127.0.0.1:8000 LIVEDESK_INSECURE_COOKIES=1 \
  uv run livedesk serve                        # http://127.0.0.1:8000
uv run livedesk serve --check                  # print the redacted configuration and the schema state
```

Containers: `cp .env.example .env`, set `POSTGRES_PASSWORD`, then run
`docker compose up --build`. Details: [08-deployment.md](08-deployment.md).

## Configuration

LiveDesk reads the process environment. [`.env.example`](../.env.example)
documents every variable, and a test keeps it complete. The ones that matter most:

| Variable | Default | Meaning |
|---|---|---|
| `LIVEDESK_DATABASE_URL` / `DATABASE_URL` | SQLite file | `postgresql://…` is normalised for asyncpg |
| `LIVEDESK_ALLOWED_ORIGINS` | — (required) | Exact origins allowed to change state and open WebSockets |
| `LIVEDESK_INSECURE_COOKIES` | `0` | `1` only for plain-http localhost |
| `LIVEDESK_SURFACE` | `synthetic` | `browser` for real Chromium |
| `LIVEDESK_BROWSER_ISOLATION` | `context` | `process`: one Chromium per session |
| `LIVEDESK_CHROMIUM_SANDBOX` | `1` | `0` disables Chromium's sandbox (weaker; explicit) |
| `LIVEDESK_SERVER_MODEL` | `mock` | `anthropic` bills; needs `LIVEDESK_BUDGET_USD` and a key |
| `LIVEDESK_MAX_AGENT_SESSIONS` / `_PER_USER` | 4 / 1 | Refuse, never evict |
| `LIVEDESK_INSTRUCTIONS_PER_MINUTE` | 20 | Per agent session; survives reconnects |
| `LIVEDESK_METRICS_TOKEN` | unset | Enables `GET /metrics` (24+ characters) |
| `LIVEDESK_CLIENT_IP_HEADER` | unset | A header your proxy overwrites, for example `fly-client-ip` |
| `LIVEDESK_LOG_FORMAT` / `_LEVEL` | `json` / `INFO` | Structured logs on stderr |

`livedesk serve` refuses to start with an unsafe combination, such as plain-http
origins with Secure cookies, or `anthropic` without a budget.
