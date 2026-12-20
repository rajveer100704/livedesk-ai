# Audio pipeline

Status at v0.2-dev. "Validated" means run on real hardware; everything else is tested
against fakes.

```
microphone ─► backend thread ─► MicrophoneSource (bounded queue, supervisor)
           ─► ListenLoop: VAD ─► STT ─► IntentManager (barge-in, versions)
TTS ─► AudioOutput (interruptible) ─► speaker
```

## Backends
| Backend | Platforms | Capture | Playback | Notes |
|---|---|---|---|---|
| `pulse` | Linux (PulseAudio or PipeWire-pulse), **WSL2/WSLg** | `libpulse-simple` via ctypes; the server converts to 16 kHz mono s16 | same | Enumeration through `pulsectl`. On WSLg the Windows default devices appear as `RDPSource` and `RDPSink` |
| `sounddevice` | macOS, Windows, Linux with `libportaudio2` | PortAudio; resamples if the device refuses the rate | same | Ubuntu's PortAudio 19.6 has no PulseAudio host API, so it cannot reach WSLg |

`backend="auto"` tries `pulse` and then `sounddevice` on Linux, and `sounddevice`
elsewhere.

## Setup
```bash
make setup-audio     # installs the 'audio' extra; on Linux without libpulse, unpacks
                     # libpulse0 + deps into .local-libs/audio (no sudo, git-ignored)
uv run livedesk devices
uv run livedesk mic-test            # asks before opening the microphone
uv run livedesk mic-test --playback # ...and plays the sample back on the speaker
```

## Internal format and bounds
* Mono float32 in [-1, 1], 16 kHz, in 20 ms blocks (`AudioChunk`). `AudioCaptureConfig`
  sets the rate (8–48 kHz) and the block length (5–200 ms).
* The device-to-event-loop queue holds `buffer_s` (10 s by default). On overflow the
  **oldest** block is dropped and counted (`overflows`, the `audio.overflow` event).
  Nothing grows without bound.
* Timestamps are monotonic and gap-free, anchored to the injected clock.

## Failure handling (`MicrophoneSource`)
| Condition | Behaviour |
|---|---|
| Device error (unplugged, permission revoked, server gone) | Stream closed; reopened with linear backoff (`restart_backoff_s × attempt`) |
| Stall: no audio for `stall_timeout_s` (2 s) | Treated as a device error |
| `max_restarts` (5) consecutive failed reopens | `read()` raises `AudioDeviceUnavailableError` after buffered audio is consumed, so the coordinator sees the fault |
| Explicitly chosen device disappears | Never replaced by another device; fails as above |
| Late callbacks from a closed stream | Ignored (generation counter) |

## Privacy
* The microphone opens only on an explicit action: `mic-test` asks first (or needs
  `--yes`), and the hardware capture test needs `LIVEDESK_ALLOW_MIC=1`.
* Audio exists only in the bounded in-memory queue. `mic-test` keeps its sample in
  memory and discards it on exit; nothing is written to disk.

## Output (`AudioOutput`)
Playback writes 40 ms pieces from a worker thread, over a ~100 ms server buffer.
`cancel()` or cancelling the task flushes the device. A playback error reopens the
device once, then raises.

## VAD (D-034)
| Provider | Use | Notes |
|---|---|---|
| `SileroVAD` | Microphone default (`vad="auto"`, needs the `stt` extra) | Bundled ONNX model; 512-sample windows; hysteresis 0.5/0.35; 64 ms start debounce, 400 ms end |
| `EnergyVAD` | Synthetic voice and fallback | Fails below about 10 dB SNR and triggers on noise ([comparison](../benchmarks/results/v0.2/vad/vad_compare.json)) |

Reproduce with `uv run python -m livedesk.evaluation.vad_compare --out FILE`.

## STT (D-033)
`WhisperSTT` over `FasterWhisperTranscriber` (default `tiny.en`).
* Partials are re-transcribed every 0.8 s of speech, and skipped while the engine is busy.
* There is one FINAL per utterance, with a 10 s timeout. Empty, no-speech and
  low-confidence results produce nothing.
* Utterances are capped at 30 s, and the event queue is bounded.

```bash
make setup-stt                                  # 'stt' extra + evaluation corpus
uv run livedesk transcribe-test --model tiny.en --out FILE   # corpus WER and latency
uv run livedesk transcribe-test --mic 5         # your own speech (asks first)
```

## Spoken prompts and duplex (D-035)
`livedesk ui --mic --speak [--duplex half|full]` speaks approval requests, "Done." and
"Emergency stop." with Piper, through the output device.

* **Install:** `scripts/setup_tts.sh` (or `make setup-tts`). It asks first: Piper is
  GPL-3.0-or-later, and LiveDesk does not bundle it. The voice
  (`en_US-ljspeech-medium`, public-domain training data) is downloaded to
  `~/.cache/livedesk/voices` and checked against a pinned SHA-256.
* **Try it:** `uv run livedesk tts-test "Hello."` (audible). Add
  `--cancel-after 0.5` to check barge-in.
* **Echo.** With speakers, the microphone hears the agent's own prompts.
  * `half` (default): speech that starts during a prompt, or in the 0.3 s after
    it, is ignored entirely.
  * `full`: you can interrupt prompts. Use it only with headphones or OS echo
    cancellation, because garbled echo can slip past the transcript filter
    ([evaluation](../benchmarks/results/v0.2/echo/echo_eval.json)).
* In both modes, transcripts that repeat a recent prompt are discarded, never
  committed. Single words ("stop", "yes", "no") always get through.
* Prompts never read out coordinates or typed text.

## Evidence
| Claim | Evidence | Category |
|---|---|---|
| Real devices enumerated on WSLg (`RDPSource`, `RDPSink`, monitor flagged) | `livedesk devices`; `test_real_devices_are_enumerated…` (hardware marker) | Real hardware |
| Real speaker path works; cancel stops playback in < 250 ms (30 ms measured) | `test_silent_playback_completes_and_cancel_is_fast…` (silent samples) | Real hardware, inaudible |
| Real microphone delivers continuous, timestamped audio with no overflow | `LIVEDESK_ALLOW_MIC=1 make test-hardware` | **Pending: needs the owner's consent and presence** |
| Speech is detected in real microphone input | `livedesk mic-test` run by a person | **Pending: owner** |
| STT accuracy and latency on recorded human speech: `tiny.en` WER 11.5%, P50 865 ms; `base.en` 9.1%, 1670 ms | `benchmarks/results/v0.2/stt/*.json` | Real engine, recorded speech (not mic) |
| Silero beats energy VAD in noise, with no triggers on non-speech | `benchmarks/results/v0.2/vad/vad_compare.json` | Recorded speech plus generated noise |
| Microphone path wired end to end in the runtime (device → … → click) | `tests/integration/test_microphone_runtime.py` | Fake device and fake engine; real pipeline |
| Piper prompt on the real output device (volume 0): first audio 68 ms, barge-in returned in 18 ms | `test_piper_prompt_reaches_the_real_output…` (hardware marker) | Real hardware, inaudible |
| Echo of the agent's own prompt never becomes an instruction (half and full duplex) | `tests/integration/test_duplex_runtime.py` | Fake device and engine; real pipeline |
| Transcript echo filter vs real Piper and Whisper: caught 10/11 near, 10/11 room, 4/11 far and noisy; 0 false rejections | `benchmarks/results/v0.2/echo/echo_eval.json` | Real engines, **simulated** acoustic path |
| Spoken prompt is audible | `LIVEDESK_ALLOW_SPEAKER=1 make test-hardware` | **Pending: owner** |
| Restart, stall, overflow, consent gate, cancel and reopen logic | `tests/unit/test_microphone.py`, `tests/unit/test_audio_tools.py` | Fakes |
