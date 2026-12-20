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

## Evidence
| Claim | Evidence | Category |
|---|---|---|
| Real devices enumerated on WSLg (`RDPSource`, `RDPSink`, monitor flagged) | `livedesk devices`; `test_real_devices_are_enumerated…` (hardware marker) | Real hardware |
| Real speaker path works; cancel stops playback in < 250 ms (30 ms measured) | `test_silent_playback_completes_and_cancel_is_fast…` (silent samples) | Real hardware, inaudible |
| Real microphone delivers continuous, timestamped audio with no overflow | `LIVEDESK_ALLOW_MIC=1 make test-hardware` | **Pending: needs the owner's consent and presence** |
| Speech is detected in real microphone input | `livedesk mic-test` run by a person | **Pending: owner** |
| Restart, stall, overflow, consent gate, cancel and reopen logic | `tests/unit/test_microphone.py`, `tests/unit/test_audio_tools.py` | Fakes |
