"""Local TTS: Piper voices through :class:`~livedesk.adapters.audio.output.AudioOutput`.

**Licence:** the Piper engine (``piper-tts``) is GPL-3.0-or-later. LiveDesk is
Apache-2.0, so Piper is **not** a declared dependency, extra or lock entry. Users who
accept its licence install it themselves (``scripts/setup_tts.sh``); this module
imports it lazily. The default voice, ``en_US-ljspeech-medium``, was trained on the
public-domain LJ Speech dataset. It is downloaded to the user cache with a pinned
checksum and never committed.

Behaviour:

* ``prepare()`` loads the voice ahead of time (about 1 s), so the first prompt is not
  delayed;
* ``speak()`` synthesises sentence by sentence on one worker thread, overlapping the
  next sentence with playback of the current one. Each sentence has a timeout;
* cancelling ``speak()`` (barge-in) flushes the device within one 40 ms write piece,
  and ``cancel()`` does the same from outside;
* text is spoken only after cleaning: control characters are removed, whitespace is
  collapsed and the length is capped. Approval prompts can contain a model-written
  action description.
"""

from __future__ import annotations

import asyncio
import os
import re
import warnings
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

from livedesk.core.clock import Clock, MonotonicClock
from livedesk.core.metrics import MetricsRegistry
from livedesk.core.timeouts import with_timeout

VOICE = "en_US-ljspeech-medium"
VOICE_REVISION = "c6f97394e50f7b497d4c739188a49a0f1b532767"  # rhasspy/piper-voices
VOICE_SHA256 = "6f52a751e2349abe7a76735eb09dc1875298c77ea2342ffd2fef79ff81b87f22"
VOICE_DIR = Path.home() / ".cache" / "livedesk" / "voices"

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SPACE = re.compile(r"\s+")


def clean_text(text: str, max_chars: int) -> str:
    text = _SPACE.sub(" ", _CONTROL.sub(" ", text)).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0].rstrip(",;:") + "."
    return text


def default_voice_path() -> Path:
    env = os.environ.get("LIVEDESK_PIPER_VOICE")
    return Path(env) if env else VOICE_DIR / f"{VOICE}.onnx"


class Synthesizer(Protocol):
    sample_rate: int

    def load(self) -> None: ...

    def synthesize(self, text: str) -> Iterator[NDArray[np.float32]]: ...


class Player(Protocol):
    async def play(self, samples: NDArray[np.float32], sample_rate: int) -> bool: ...

    def cancel(self) -> None: ...

    async def close(self) -> None: ...


class PiperSynthesizer:
    """Thin wrapper over ``piper_tts.PiperVoice`` (installed separately: GPL)."""

    def __init__(self, voice_path: Path | None = None) -> None:
        self.voice_path = voice_path or default_voice_path()
        self.sample_rate = 22_050
        self._voice: Any = None

    def load(self) -> None:
        if self._voice is not None:
            return
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                from piper_tts import PiperVoice  # type: ignore[import-not-found,unused-ignore]
        except ImportError as exc:
            raise RuntimeError(
                "Piper TTS is not installed. It is GPL-3.0 and installed separately: "
                "scripts/setup_tts.sh (see docs/AUDIO_PIPELINE.md)"
            ) from exc
        if not self.voice_path.exists():
            raise RuntimeError(f"voice model missing: {self.voice_path} (scripts/setup_tts.sh)")
        self._voice = PiperVoice.load(str(self.voice_path))
        self.sample_rate = int(self._voice.config.sample_rate)

    def synthesize(self, text: str) -> Iterator[NDArray[np.float32]]:
        self.load()
        for chunk in self._voice.synthesize(text):
            yield np.asarray(chunk.audio_float_array, np.float32)


_END = object()


class PiperTTS:
    def __init__(
        self,
        synth: Synthesizer,
        output: Player | None = None,
        *,
        clock: Clock | None = None,
        metrics: MetricsRegistry | None = None,
        max_chars: int = 200,
        sentence_timeout_s: float = 5.0,
    ) -> None:
        if output is None:
            from livedesk.adapters.audio.output import AudioOutput

            output = AudioOutput()
        self._synth = synth
        self._out = output
        self._clock = clock or MonotonicClock()
        self._metrics = metrics
        self._max_chars = max_chars
        self._timeout_s = sentence_timeout_s
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="tts")
        self.spoken: list[str] = []  # cleaned text that finished playing (bounded below)
        self.failures = 0

    async def prepare(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._pool, self._synth.load)

    async def _next(self, it: Iterator[NDArray[np.float32]]) -> Any:
        fut = asyncio.get_running_loop().run_in_executor(self._pool, next, it, _END)
        return await with_timeout(self._clock, asyncio.shield(fut), self._timeout_s)

    async def speak(self, text: str) -> None:
        text = clean_text(text, self._max_chars)
        if not text:
            return
        t0 = self._clock.now_ns()
        it = iter(self._synth.synthesize(text))
        nxt: asyncio.Task[Any] = asyncio.ensure_future(self._next(it))
        first = True
        try:
            while (piece := await nxt) is not _END:
                nxt = asyncio.ensure_future(self._next(it))  # synthesise ahead
                if first and self._metrics is not None:
                    self._metrics.latency("tts.first_audio").record_ns(self._clock.now_ns() - t0)
                first = False
                if not await self._out.play(piece, self._synth.sample_rate):
                    return  # cancelled via cancel()
        finally:
            nxt.cancel()  # a sentence synthesised ahead is discarded on cancel or error
        self.spoken.append(text)
        del self.spoken[:-50]

    async def cancel(self) -> None:
        self._out.cancel()

    async def close(self) -> None:
        self._out.cancel()
        await self._out.close()
        self._pool.shutdown(wait=False, cancel_futures=True)
