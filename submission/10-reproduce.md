# 10. Reproduction commands

Everything here is free and runs on one Linux machine with no credentials.

## Build and test

```bash
make sync-all && make setup-browser && make setup-stt   # setup-tts too, for categories D (Piper is GPL; it asks)
make check                                               # lint, format, mypy --strict, test-all
LIVEDESK_TEST_POSTGRES_URL=postgresql+asyncpg://USER:PASS@127.0.0.1:5432/livedesk_test \
  uv run pytest tests/server -v                          # the server suite on PostgreSQL too
```

## Benchmarks

```bash
uv run --with pyarrow python scripts/fetch_stt_corpus.py      # LibriSpeech dev-clean, 73 clips, sha256-pinned
uv run python -m livedesk.evaluation.suite                    # all of A, B, D; about 55 min on 4 CPUs
uv run python -m livedesk.evaluation.summary benchmarks/results/v0.2/runs/<run>
uv run pytest tests/unit/test_benchmark_claims.py -v          # every claim against its raw data
```

* Single steps: `--only A-e2e-synthetic,B-stt-base`.
* A harness check: `--quick`.
* The suite refuses a dirty tree, because results must name their commit.

## Screenshots

```bash
uv run python scripts/capture_screenshots.py --out submission/screenshots
```

## Deployment checks without Docker

See "What was verified, and how" in [docs/DEPLOYMENT.md](../docs/DEPLOYMENT.md).
With Docker: `docker compose up --build`.

## Release gate (v0.2.0 is not tagged until all of these hold)

1. `git status` is clean; `v0.1.0` and `main` are unchanged; no force-push.
2. CI is green on the exact commit, **and its logs show the intended tests ran**:
   * real-Chromium tests;
   * `[postgres]` ids;
   * the core-only skip reasons.
3. The full suite passes locally with PostgreSQL.
4. `test_benchmark_claims.py` passes on the committed run, which comes from a clean
   commit.
5. The docs separate tested, simulated and blocked
   ([05-real-vs-simulated.md](05-real-vs-simulated.md)); the limitations are
   current.
6. The owner decides whether open owner actions block the tag, or whether to
   publish an rc ([12-owner-actions.md](12-owner-actions.md)).
