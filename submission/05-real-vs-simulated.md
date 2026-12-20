# 5. What is real and what is simulated

The categories never mix. Every benchmark file says which category it belongs to.

| Component | Status in this project | Evidence |
|---|---|---|
| Concurrent runtime, admission checks, safety policy | **Real code, run** (unit, integration, stress tests) | `make test-all`; CI |
| Headless Chromium sandbox | **Real**: real Chromium, real screenshots, DOM hit-tests and input events on local sandbox pages | `tests/browser/`; category A browser runs |
| Chromium's OS sandbox, process isolation | **Real**, verified on this host and in CI | `test_chromium_sandbox_real.py` |
| Control plane, auth, WebSocket, web client | **Real**: real uvicorn and real Chromium end to end | `test_web_client.py`, `tests/server/` |
| PostgreSQL | **Real** PostgreSQL 16.16 locally, and PostgreSQL 16 in CI | `[postgres]` test ids in CI logs |
| Speech recognition | **Real local inference** (faster-whisper on CPU) on **recorded human speech** (LibriSpeech) and on **synthetic Piper speech** | categories B, D |
| Voice activity detection | **Real** Silero and energy VADs on recorded speech, plus generated noise | category B |
| Text to speech | **Real** Piper synthesis; played to a **silent** sink in benchmarks; a real device only at volume 0 in hardware tests | category D; hardware test |
| Planner / "model" | **Simulated**: a deterministic rule-based planner (`mock`) with a latency profile. **It is not AI**, and every result and UI label says so | all categories |
| Anthropic model | **Code only.** Tested offline against a mocked HTTP transport; **never called live** (owner decision 3) | `tests/integration/test_claude_runtime.py` and the adapter unit tests; category E not run |
| Microphone with a person speaking | **Not run.** Device enumeration and silent playback ran; no human speech was captured | category C not run |
| Acoustic echo (speaker to microphone) | **Simulated**: delay, gain, reverb and noise in code | `echo_eval.json` disclosure |
| Container image, compose | **Statically checked only** (hadolint, the compose schema, a build replay, a runtime replay): Docker is not installed here | docs/DEPLOYMENT.md |
| Cloud deployment | **Not done**: no public URL (owner decision 5) | category F not run |

What this means for the numbers:
* Latency figures for the agent loop use the mock planner's *configured* model
  latency (TTFT 350 ms, 120 ms per action, 50 ms jitter). They measure LiveDesk's
  own pipeline around a model, not any real model's speed.
* No accuracy figure describes a language model.
