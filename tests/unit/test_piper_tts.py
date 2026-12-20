"""PiperTTS: pipelined synthesis, barge-in, timeouts, text cleaning; the real engine
when it is installed (GPL, user-installed: never in CI)."""

from __future__ import annotations

import asyncio
import importlib.util
import threading
from collections.abc import Iterator

import numpy as np
import pytest
from numpy.typing import NDArray

from livedesk.adapters.tts.piper import PiperSynthesizer, PiperTTS, clean_text, default_voice_path
from livedesk.core.clock import FakeClock
from livedesk.core.metrics import MetricsRegistry


class FakeSynth:
    sample_rate = 22_050

    def __init__(self, gate: threading.Event | None = None) -> None:
        self.log: list[str] = []
        self.loaded = 0
        self.gate = gate

    def load(self) -> None:
        self.loaded += 1

    def synthesize(self, text: str) -> Iterator[NDArray[np.float32]]:
        for i, sentence in enumerate(text.split(". ")):
            if i and self.gate is not None:
                self.gate.wait(5)
            self.log.append(f"synth:{sentence}")
            yield np.full(2205, 0.1, np.float32)


class FakePlayer:
    def __init__(self, clock: FakeClock, seconds: float = 0.5) -> None:
        self.clock = clock
        self.seconds = seconds
        self.log: list[str] = []
        self.flushed = 0
        self._cancel = False
        self.closed = False

    async def play(self, samples: NDArray[np.float32], sample_rate: int) -> bool:
        self._cancel = False
        self.log.append(f"play:{len(samples)}@{sample_rate}")
        try:
            await self.clock.sleep(self.seconds)
        except asyncio.CancelledError:
            self.flushed += 1
            raise
        return not self._cancel

    def cancel(self) -> None:
        self._cancel = True
        self.flushed += 1

    async def close(self) -> None:
        self.closed = True


async def drive(clock: FakeClock, task: asyncio.Task[None], until: float = 10.0) -> None:
    t = 0.0
    while not task.done() and t < until:
        await asyncio.sleep(0.001)  # let the synthesis thread hand results over
        await clock.advance(0.05)
        t += 0.05


def test_clean_text_strips_controls_and_caps_length() -> None:
    assert clean_text("Approval\x00 needed:\n\n click\tX", 200) == "Approval needed: click X"
    long = "click " + "very " * 100 + "long"
    out = clean_text(long, 40)
    assert len(out) <= 41 and out.endswith(".") and " " in out


@pytest.mark.asyncio
async def test_speaks_every_sentence_in_order_and_records_first_audio() -> None:
    clock = FakeClock()
    synth, player, metrics = FakeSynth(), FakePlayer(clock), MetricsRegistry(clock)
    tts = PiperTTS(synth, player, clock=clock, metrics=metrics)
    await tts.prepare()
    assert synth.loaded == 1
    task = asyncio.create_task(tts.speak("One. Two. Three"))
    await drive(clock, task)
    assert task.done() and task.exception() is None
    assert synth.log == ["synth:One", "synth:Two", "synth:Three"]
    assert player.log == ["play:2205@22050"] * 3
    assert tts.spoken == ["One. Two. Three"]
    assert metrics.latency("tts.first_audio").count == 1
    await tts.close()
    assert player.closed


@pytest.mark.asyncio
async def test_barge_in_cancels_playback_and_discards_the_sentence_ahead() -> None:
    clock = FakeClock()
    synth, player = FakeSynth(), FakePlayer(clock, seconds=2.0)
    tts = PiperTTS(synth, player, clock=clock)
    task = asyncio.create_task(tts.speak("One. Two. Three"))
    await drive(clock, task, until=0.5)
    task.cancel("barge-in")
    with pytest.raises(asyncio.CancelledError):
        await task
    assert player.flushed == 1
    assert len(player.log) == 1  # only the first sentence ever reached the device
    assert tts.spoken == []
    await tts.close()


@pytest.mark.asyncio
async def test_external_cancel_ends_speak_without_marking_it_spoken() -> None:
    clock = FakeClock()
    player = FakePlayer(clock, seconds=1.0)
    tts = PiperTTS(FakeSynth(), player, clock=clock)
    task = asyncio.create_task(tts.speak("One. Two"))
    await drive(clock, task, until=0.3)
    await tts.cancel()
    await drive(clock, task)
    assert task.done() and task.exception() is None
    assert len(player.log) == 1 and tts.spoken == []
    await tts.close()


@pytest.mark.asyncio
async def test_hung_synthesis_times_out_instead_of_blocking_the_loop() -> None:
    clock = FakeClock()
    gate = threading.Event()  # never set: sentence two hangs in the engine
    tts = PiperTTS(FakeSynth(gate), FakePlayer(clock, 0.1), clock=clock, sentence_timeout_s=1.0)
    task = asyncio.create_task(tts.speak("One. Two"))
    await drive(clock, task, until=3.0)
    assert task.done()
    assert isinstance(task.exception(), TimeoutError)
    gate.set()
    await tts.close()


@pytest.mark.asyncio
async def test_empty_text_plays_nothing() -> None:
    clock = FakeClock()
    player = FakePlayer(clock)
    tts = PiperTTS(FakeSynth(), player, clock=clock)
    await tts.speak(" \x00\n ")
    assert player.log == []
    await tts.close()


def test_missing_engine_explains_the_licence_and_setup() -> None:
    if importlib.util.find_spec("piper_tts") is not None:
        pytest.skip("piper-tts is installed here")
    with pytest.raises(RuntimeError, match="GPL"):
        PiperSynthesizer().load()


@pytest.mark.skipif(
    importlib.util.find_spec("piper_tts") is None or not default_voice_path().exists(),
    reason="Piper (GPL, user-installed) or its voice is not present",
)
def test_real_piper_voice_produces_speech_length_audio() -> None:
    synth = PiperSynthesizer()
    audio = np.concatenate(list(synth.synthesize("Approval needed. Emergency stop.")))
    seconds = len(audio) / synth.sample_rate
    assert synth.sample_rate == 22_050
    assert 1.0 < seconds < 6.0
    assert 0.02 < float(np.sqrt(np.mean(audio**2))) < 0.5  # audible, not clipped noise
