# 12. Owner-only actions

These need the owner's hardware, voice, money or accounts. None was simulated or
faked. Run them in order; each says what to report back.

## C: real microphone and a person speaking (free)

```bash
uv run livedesk devices
uv run livedesk mic-test --seconds 4            # say a sentence; check level, no clipping
uv run livedesk transcribe-test --mic 6 --model base.en   # say "open my calendar"; check the transcript
uv run livedesk ui --mic --surface browser --stt-model base.en
#   open the printed URL, say "open my calendar", then "search for vegan recipes",
#   then mid-plan "actually open the news". Check the timeline and the final page.
uv run livedesk ui --mic --speak --duplex half  # with speakers: say "delete all files"; deny in the UI
LIVEDESK_ALLOW_MIC=1 LIVEDESK_ALLOW_SPEAKER=1 uv run pytest -m hardware -v
```

Report: the transcripts, whether each task succeeded, and any false triggers. Do
not commit recordings: none is written by default.

## E: a real model (billed)

```bash
ant auth login                       # or: export ANTHROPIC_API_KEY=...
LIVEDESK_BUDGET_USD=1 uv run livedesk demo --scenario search --model anthropic --surface browser
LIVEDESK_BUDGET_USD=1 uv run livedesk demo --scenario danger --model anthropic --surface browser
```

Report: success, time to first action, and the `model_usage` audit record (tokens,
cost). Set a spending limit in the Anthropic console first.

## F: a cloud deployment (billed)

Follow "Owner actions" in [docs/DEPLOYMENT.md](../docs/DEPLOYMENT.md): first the
Docker check on any machine with Docker (free), then the Fly.io steps. Only after
`https://<app>/readyz` and a sign-in have been verified may a public URL be
reported.

## Repository settings

* Enable **private vulnerability reporting** (Settings → Code security), which
  root `SECURITY.md` points to.
* Decide whether to tag v0.2.0 after reviewing the release gate in
  [10-reproduce.md](10-reproduce.md).
