# v0.2.0 implementation audit

Audited 2026-12-20 on branch `v0.2-dev`, from `v0.1.0` (`a5def34`). The baseline is
266 tests passing locally, and green CI and Pages. Every statement below was checked
against the code; nothing is inferred from documentation alone.

## Environment facts that shape v0.2.0
| Fact | Evidence | Consequence |
|---|---|---|
| WSL2, 4 CPUs, **4 GB RAM** | `nproc`, `free -g` | A local STT model must be small (Whisper `base.en`, int8). Chromium, the API and the STT model cannot all be large at once |
| A real microphone and speaker are reachable | `pactl list short sources` → `RDPSource` (1 ch, 44.1 kHz); sinks → `RDPSink` (WSLg bridge to the Windows default devices) | Real capture is possible through PulseAudio without PortAudio |
| PortAudio is not installed; Ubuntu's `libportaudio2` 19.6 has no PulseAudio host API | `ldconfig -p` | `sounddevice` alone cannot reach the WSLg microphone, so a PulseAudio backend is needed |
| Docker daemon not running (the Docker Desktop CLI exists) | `docker info` fails | Container builds can only be verified once Docker Desktop is started |
| No Anthropic credentials, by owner decision | `ANTHROPIC_API_KEY` unset | Real-model calls and benchmarks are **blocked**; everything else is built offline |
| No hosting account, by owner decision ("deploy-ready, hold billing") | none | No public application URL until billing is approved |

## Capability audit
| Area | Exists in v0.1.0 | Location | Tests | Missing or unvalidated | Risk | Planned change (task) |
|---|---|---|---|---|---|---|
| Event bus | Typed events, listeners, bounded history | `core/events.py` | `test_events` | No external, versioned wire protocol | Low | Versioned wire protocol (P7) |
| Coordinator | Supervised tasks, shutdown | `core/coordinator.py` | `test_coordinator` | — | Low | Reuse |
| Observe loop | Adaptive capture, fingerprints, freeze detection | `pipelines/observe.py` | unit, integration, stress | — | Low | Reuse |
| Listen loop | VAD → STT → intent, barge-in on VAD start | `pipelines/listen.py` | `test_listen`, runtime tests | Never fed by real audio | Medium | Real sources plug into the existing contract (P2, P3) |
| Inference loop | Streaming, first-token and total timeouts, retries, cancel on supersede | `pipelines/infer.py` | `test_infer` | Context is only the last N actions; no token budget; prompt has no injection policy | Medium | Context manager and injection policy (P4) |
| Execute loop | Risk, approvals, freshness, live hit-test, atomic admission | `pipelines/execute.py` | `test_execute` and others | Hit-test and click are separate round trips (documented) | Medium | Keep; evaluate a combined check-and-click (P6) |
| Announce loop | Spoken prompts, cancelled by speech | `pipelines/announce.py` | `test_announce` | Only `RecordingTTS` and `NullTTS` exist | Medium | Real TTS backend (P5) |
| Audio buffers | Bounded chunk FIFO, overflow counted | `adapters/audio/base.py` | `test_audio` | — | Low | Reuse |
| Microphone | `SoundDeviceCapture` (injectable stream factory) | `adapters/audio/base.py` | thread hand-off only | No device enumeration or selection, no disconnect handling or metrics, no PulseAudio path, never run on hardware | **High** | `MicrophoneSource`, `AudioDeviceManager`, backends, `livedesk devices` and `mic-test` (P2) |
| VAD | `EnergyVAD` with debounce and adaptive floor | `adapters/audio/vad.py` | `test_vad` | No Silero; only synthetic signals | Medium | VAD provider choice, Silero via onnxruntime, comparison (P2) |
| STT | Contract and `ScriptedSTT` | `adapters/stt/base.py` | `test_listen` | No real engine | **High** | faster-whisper streaming adapter, `transcribe-test` (P3) |
| TTS | Contract, `RecordingTTS`, `NullTTS` | `adapters/tts/base.py` | `test_announce` | No real engine or audio output | **High** | Piper adapter and audio output (P5) |
| Model | Mock (deterministic) and Claude adapter, offline-tested | `inference/` | `test_mock`, `test_anthropic_adapter` | Never called live; no cost accounting; model ID fixed by default | **High** (blocked) | Usage and cost accounting, budget guard, live tests behind credentials (P4) |
| Browser surface | One Playwright context on a private origin; requests intercepted | `adapters/browser.py` | 5 real-Chromium tests | No session manager, ownership, idle expiry or concurrency limit; no form-select/read actions | Medium | `BrowserSessionManager` and more actions (P6) |
| Safety | Risk catalogue, modes, approvals per action ID, e-stop, audit chain | `safety/` | many | Approvals do not expire per action in the UI; prompt-injection handling is implicit | Medium | Approval TTL, injection tests (P6, P14) |
| UI server | stdlib HTTP + SSE, token, loopback only | `ui/server.py` | `test_ui` | Single user, no accounts, not hostable | **High** for a public app | New FastAPI control plane (P7); keep the local console |
| CLI | `demo`, `ui`, `bench`, `verify-audit` | `cli.py` | `test_cli`, UI test | No `devices`, `mic-test` or `transcribe-test` | Medium | Add them (P2, P3) |
| Benchmarks | Paired sequential vs concurrent, mock model, synthetic audio | `evaluation/` | integration | Only the synthetic category exists | Medium | Categorised v0.2 benchmark system; v0.1 kept as history (P12) |
| Observability | Metrics registry, OpenTelemetry span bridge | `core/metrics.py`, `observability/otel.py` | `test_otel` | No audio, STT or TTS latency metrics | Low | Add per-stage metrics (P11) |
| Deployment | None (GitHub Pages hosts docs only) | `site/`, `.github/` | CI | No API, auth, database, containers or workers | **High** | P7–P10, P18 |

## Not duplicating existing work
* Intent versioning, admission, freshness, approvals, the e-stop and the audit chain
  are correct and tested. v0.2.0 adds inputs and outputs *around* them; it does not
  replace them.
* The real microphone, STT and TTS components implement the existing
  `AudioCaptureAdapter`, `StreamingSTTAdapter` and `StreamingTTSAdapter` contracts,
  so the listen and announce loops do not change.
* The mock model stays the default and the only provider used by the default test
  suite.
