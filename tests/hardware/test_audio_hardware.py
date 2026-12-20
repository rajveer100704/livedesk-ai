"""Real audio devices on this machine (opt-in: ``make test-hardware``).

* Enumeration and silent playback need no consent: they never open a microphone and
  never make sound.
* Capture opens the real microphone, so it runs only with ``LIVEDESK_ALLOW_MIC=1``.
  The captured audio stays in memory and is checked for liveness only (blocks
  arrive, timestamps advance, nothing overflows). These tests do **not** judge
  speech; that needs a person speaking (``livedesk mic-test``).
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import time

import numpy as np
import pytest

from livedesk.adapters.audio.base import AudioDeviceUnavailableError
from livedesk.adapters.audio.devices import AudioCaptureConfig, AudioDeviceManager
from livedesk.adapters.audio.microphone import MicrophoneSource
from livedesk.adapters.audio.output import AudioOutput, AudioOutputConfig
from livedesk.adapters.tts.piper import default_voice_path
from livedesk.core.clock import MonotonicClock

pytestmark = pytest.mark.hardware


def _manager() -> AudioDeviceManager:
    mgr = AudioDeviceManager()
    try:
        mgr.backend()
    except AudioDeviceUnavailableError as exc:
        pytest.fail(f"no usable audio backend (run `make setup-audio`): {exc}")
    return mgr


def test_real_devices_are_enumerated_with_a_default_input_and_output() -> None:
    mgr = _manager()
    devices = mgr.list_devices()
    assert any(d.is_input and not d.is_monitor for d in devices), devices
    assert any(d.is_output for d in devices), devices
    _, mic = mgr.resolve(None, kind="input")
    assert not mic.is_monitor


@pytest.mark.asyncio
async def test_silent_playback_completes_and_cancel_is_fast_on_the_real_output() -> None:
    out = AudioOutput(AudioOutputConfig(sample_rate=22_050), manager=_manager())
    try:
        assert await out.play(np.zeros(2_205, np.float32), 22_050) is True
        task = asyncio.create_task(out.play(np.zeros(22_050 * 3, np.float32), 22_050))
        await asyncio.sleep(0.3)
        t = time.perf_counter()
        out.cancel()
        assert await asyncio.wait_for(task, 2.0) is False
        assert time.perf_counter() - t < 0.25  # barge-in budget for stopping speech
    finally:
        await out.close()


@pytest.mark.skipif(
    os.environ.get("LIVEDESK_ALLOW_MIC") != "1",
    reason="opens the real microphone: set LIVEDESK_ALLOW_MIC=1 to consent",
)
@pytest.mark.asyncio
async def test_real_microphone_delivers_continuous_timestamped_audio() -> None:
    src = MicrophoneSource(MonotonicClock(), AudioCaptureConfig(), manager=_manager())
    await src.start()
    try:
        chunks = [await asyncio.wait_for(src.read(), 3.0) for _ in range(50)]  # ~1 s
    finally:
        await src.close()
    assert all(c is not None and len(c.samples) == 320 for c in chunks)
    starts = [c.t_start_ns for c in chunks if c]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)
    assert src.metrics.overflows == 0 and src.metrics.errors == 0


_PIPER = pytest.mark.skipif(
    importlib.util.find_spec("piper_tts") is None or not default_voice_path().exists(),
    reason="Piper (GPL, user-installed via scripts/setup_tts.sh) or its voice is not present",
)


@_PIPER
@pytest.mark.asyncio
async def test_piper_prompt_reaches_the_real_output_and_barge_in_is_fast() -> None:
    """Real Piper voice → AudioOutput → the real speaker device, at volume 0 (silent)."""
    from livedesk.adapters.tts.piper import PiperSynthesizer, PiperTTS
    from livedesk.core.metrics import MetricsRegistry

    clock = MonotonicClock()
    metrics = MetricsRegistry(clock)
    out = AudioOutput(AudioOutputConfig(sample_rate=22_050, volume=0.0), manager=_manager())
    tts = PiperTTS(PiperSynthesizer(), out, clock=clock, metrics=metrics)
    try:
        await tts.prepare()
        t = time.perf_counter()
        await tts.speak("Done.")
        assert out.played >= 1 and tts.spoken == ["Done."]
        assert time.perf_counter() - t < 3.0
        task = asyncio.create_task(tts.speak("Approval needed. Click delete all files. Now."))
        await asyncio.sleep(0.8)
        c = time.perf_counter()
        task.cancel("barge-in")
        with pytest.raises(asyncio.CancelledError):
            await task
        cancel_ms = 1000 * (time.perf_counter() - c)
        first = metrics.latency("tts.first_audio").summary()
        print(
            f"\ntext→first audio p50 {first.p50_ms:.0f} ms; cancel returned in {cancel_ms:.0f} ms"
        )
        assert cancel_ms < 250
    finally:
        await tts.close()


@pytest.mark.skipif(
    os.environ.get("LIVEDESK_ALLOW_SPEAKER") != "1",
    reason="audible: set LIVEDESK_ALLOW_SPEAKER=1 to hear a spoken prompt",
)
@_PIPER
@pytest.mark.asyncio
async def test_piper_prompt_is_audible_on_the_real_speaker() -> None:
    from livedesk.adapters.tts.piper import PiperSynthesizer, PiperTTS

    tts = PiperTTS(PiperSynthesizer(), AudioOutput(manager=_manager()))
    try:
        await tts.speak("This is LiveDesk. If you can hear this, spoken prompts work.")
        assert tts.spoken
    finally:
        await tts.close()
