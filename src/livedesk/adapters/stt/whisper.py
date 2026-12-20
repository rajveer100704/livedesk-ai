"""Local speech-to-text with faster-whisper, adapted to the streaming STT contract.

Whisper transcribes whole clips, not streams. :class:`WhisperSTT` provides the
streaming behaviour the listen loop expects:

* **pre-roll**: the last ``preroll_s`` of non-speech audio is prepended when speech
  starts, because the VAD declares speech about 60 ms after the first voiced sample;
* **partials**: every ``partial_interval_s`` of new speech, the utterance so far is
  re-transcribed in the background. If a transcription is already running, that
  partial is *skipped*, not queued, so work and memory stay bounded;
* **final**: on ``end_utterance`` the full utterance is transcribed once, within
  ``final_timeout_s``. At most one FINAL is emitted per utterance;
* **no phantom instructions**: an empty result, a result Whisper marks as
  no-speech, or a very low-confidence result produces *no* transcript. A coughed "you"
  must not become an instruction. A timeout or engine error also produces no FINAL;
  the intent manager's hold deadline then expires, so the old task is not resumed
  blindly;
* **bounds**: an utterance longer than ``max_utterance_s`` is finalised early, and
  the event queue is bounded (the oldest *partial* is dropped when it is full, never
  a final).

One worker thread runs all transcriptions, so CPU use is bounded and calls are
serialised. ``cpu_threads`` caps the engine's intra-op threads.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections import deque
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

from livedesk.adapters.audio.base import AudioChunk
from livedesk.adapters.stt.base import TranscriptEvent, TranscriptKind
from livedesk.core.clock import Clock
from livedesk.core.metrics import MetricsRegistry
from livedesk.core.timeouts import with_timeout

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TranscriptResult:
    text: str
    avg_logprob: float = 0.0  # mean over segments
    no_speech_prob: float = 0.0  # max over segments
    language: str | None = None
    language_probability: float | None = None
    segments: tuple[tuple[float, float, str], ...] = ()  # (start_s, end_s, text)

    @property
    def confidence(self) -> float:
        return float(math.exp(min(0.0, self.avg_logprob)))


class Transcriber(Protocol):
    name: str

    def load(self) -> None:
        """Load the model (blocking; called once in a worker thread)."""
        ...

    def transcribe(self, audio: NDArray[np.float32], sample_rate: int) -> TranscriptResult:
        """Blocking transcription of a complete mono clip."""
        ...


class FasterWhisperTranscriber:
    """faster-whisper (CTranslate2). Optional extra ``stt``.

    The model is downloaded on first use into the Hugging Face cache, never into the
    repository. ``base.en`` int8 needs about 620 MB RSS. ``tiny.en`` is about 2x faster
    but less accurate (``docs/AUDIO_PIPELINE.md`` has measured numbers).
    """

    def __init__(
        self,
        model: str = "tiny.en",  # D-033
        *,
        compute_type: str = "int8",
        cpu_threads: int = 2,
        language: str | None = "en",
        beam_size: int = 1,
    ) -> None:
        self.model_name = model
        self.name = f"faster-whisper:{model}"
        self._compute_type = compute_type
        self._cpu_threads = cpu_threads
        self._language = language
        self._beam = beam_size
        self._model: Any = None

    def load(self) -> None:
        if self._model is not None:
            return
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-untyped,import-not-found,unused-ignore]
        except ImportError as exc:  # pragma: no cover - depends on installed extras
            raise RuntimeError(
                "local STT needs the optional 'stt' extra: uv sync --extra stt"
            ) from exc
        self._model = WhisperModel(
            self.model_name, device="cpu", compute_type=self._compute_type,
            cpu_threads=self._cpu_threads,
        )  # fmt: skip

    def transcribe(self, audio: NDArray[np.float32], sample_rate: int) -> TranscriptResult:
        if sample_rate != 16_000:
            from livedesk.adapters.audio.devices import resample_linear

            audio = resample_linear(audio, sample_rate, 16_000)
        self.load()
        segments, info = self._model.transcribe(
            np.ascontiguousarray(audio, np.float32), language=self._language,
            beam_size=self._beam, vad_filter=False, condition_on_previous_text=False,
        )  # fmt: skip
        segs = list(segments)  # the generator does the decoding
        text = " ".join(s.text.strip() for s in segs).strip()
        return TranscriptResult(
            text=text,
            avg_logprob=float(np.mean([s.avg_logprob for s in segs])) if segs else -10.0,
            no_speech_prob=max((float(s.no_speech_prob) for s in segs), default=1.0),
            language=getattr(info, "language", None),
            language_probability=getattr(info, "language_probability", None),
            segments=tuple((float(s.start), float(s.end), s.text.strip()) for s in segs),
        )


@dataclass(frozen=True, slots=True)
class WhisperSTTConfig:
    sample_rate: int = 16_000
    partial_interval_s: float = 0.8
    min_partial_audio_s: float = 0.6
    preroll_s: float = 0.3
    max_utterance_s: float = 30.0
    final_timeout_s: float = 10.0
    partial_timeout_s: float = 5.0
    no_speech_threshold: float = 0.6  # drop results Whisper itself calls non-speech
    min_avg_logprob: float = -1.2  # drop very low-confidence results
    max_events: int = 64


@dataclass
class STTStats:
    utterances: int = 0
    partials: int = 0
    partials_skipped: int = 0
    finals: int = 0
    rejected: int = 0  # empty / no-speech / low-confidence
    errors: int = 0
    timeouts: int = 0
    forced_finals: int = 0
    dropped_events: int = 0
    last_final_latency_ms: float | None = None
    final_latencies_ms: deque[float] = field(default_factory=lambda: deque(maxlen=200))


class WhisperSTT:
    def __init__(
        self,
        clock: Clock,
        transcriber: Transcriber,
        config: WhisperSTTConfig | None = None,
        *,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._clock = clock
        self._tr = transcriber
        self.config = config or WhisperSTTConfig()
        self._metrics = metrics
        self.stats = STTStats()
        self._exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="livedesk-stt")
        self._q: asyncio.Queue[TranscriptEvent | None] = asyncio.Queue()
        self._preroll: deque[NDArray[np.float32]] = deque()
        self._preroll_n = 0
        self._buf: list[NDArray[np.float32]] = []
        self._buf_n = 0
        self._since_partial = 0
        self._k = -1
        self._in_utt = False
        self._finalised: set[int] = set()
        self._last_partial = ""
        self._busy = False  # a transcription is running in the worker
        self._tasks: set[asyncio.Task[None]] = set()
        self._finals: set[asyncio.Task[None]] = set()
        self._closed = False
        self._ended = False
        self._loaded = False

    async def start(self) -> None:
        if self._loaded:
            return
        t = time.perf_counter()
        await asyncio.get_running_loop().run_in_executor(self._exec, self._tr.load)
        self._loaded = True
        log.info("STT %s ready in %.1f s", self._tr.name, time.perf_counter() - t)

    # -- audio in ----------------------------------------------------------------------
    async def send(self, chunk: AudioChunk, *, speech: bool) -> None:
        if self._closed:
            return
        x = chunk.samples
        if not speech:
            if not self._in_utt:
                self._preroll.append(x)
                self._preroll_n += len(x)
                limit = round(self.config.preroll_s * self.config.sample_rate)
                while self._preroll and self._preroll_n - len(self._preroll[0]) >= limit:
                    self._preroll_n -= len(self._preroll.popleft())
            return
        if not self._in_utt:
            self._in_utt = True
            self._k += 1
            self.stats.utterances += 1
            self._buf = list(self._preroll)
            self._buf_n = self._preroll_n
            self._preroll.clear()
            self._preroll_n = 0
            self._since_partial = 0
            self._last_partial = ""
        self._buf.append(x)
        self._buf_n += len(x)
        self._since_partial += len(x)
        rate = self.config.sample_rate
        if self._buf_n >= self.config.max_utterance_s * rate:
            self.stats.forced_finals += 1
            await self.end_utterance()
            return
        if (
            self._since_partial >= self.config.partial_interval_s * rate
            and self._buf_n >= self.config.min_partial_audio_s * rate
        ):
            self._since_partial = 0
            if self._busy:
                self.stats.partials_skipped += 1
            else:
                self._spawn(self._partial(self._k, self._snapshot()), final=False)

    def _snapshot(self) -> NDArray[np.float32]:
        return np.concatenate(self._buf) if self._buf else np.zeros(0, np.float32)

    def _spawn(self, coro: Any, *, final: bool) -> None:
        task = asyncio.create_task(coro)
        (self._finals if final else self._tasks).add(task)
        task.add_done_callback((self._finals if final else self._tasks).discard)

    # -- transcription -----------------------------------------------------------------
    async def _run(self, audio: NDArray[np.float32], timeout_s: float) -> TranscriptResult | None:
        loop = asyncio.get_running_loop()
        self._busy = True
        fut = loop.run_in_executor(self._exec, self._tr.transcribe, audio, self.config.sample_rate)
        try:
            return await with_timeout(self._clock, asyncio.shield(fut), timeout_s)
        except TimeoutError:
            self.stats.timeouts += 1
            log.warning("STT timed out after %.1f s", timeout_s)
            return None
        except Exception as exc:
            self.stats.errors += 1
            log.warning("STT failed: %s", exc)
            return None
        finally:
            # The worker may still be running after a timeout. It finishes in the
            # background; _busy stays accurate because the future clears it.
            if fut.done():
                self._busy = False
            else:
                fut.add_done_callback(lambda _f: setattr(self, "_busy", False))

    def _accept(self, r: TranscriptResult | None) -> bool:
        if r is None or not r.text.strip():
            return False
        if r.no_speech_prob >= self.config.no_speech_threshold:
            return False
        return r.avg_logprob >= self.config.min_avg_logprob

    def _put(self, ev: TranscriptEvent) -> None:
        if self._q.qsize() >= self.config.max_events:
            # Drop the oldest queued partial; finals are never dropped.
            kept = [e for e in _drain(self._q) if e is not None]
            for i, e in enumerate(kept):
                if e.kind is TranscriptKind.PARTIAL:
                    del kept[i]
                    self.stats.dropped_events += 1
                    break
            for e in kept:
                self._q.put_nowait(e)
        self._q.put_nowait(ev)

    async def _partial(self, k: int, audio: NDArray[np.float32]) -> None:
        r = await self._run(audio, self.config.partial_timeout_s)
        if k in self._finalised or k != self._k or not self._accept(r):
            return
        assert r is not None
        if r.text == self._last_partial:
            return
        self._last_partial = r.text
        self.stats.partials += 1
        self._put(
            TranscriptEvent(
                TranscriptKind.PARTIAL,
                r.text,
                k,
                self._clock.now_ns(),
                confidence=r.confidence,
                language=r.language,
            )
        )

    async def end_utterance(self) -> None:
        if not self._in_utt:
            return
        self._in_utt = False
        k, audio = self._k, self._snapshot()
        self._buf, self._buf_n = [], 0
        self._spawn(self._final(k, audio), final=True)

    async def _final(self, k: int, audio: NDArray[np.float32]) -> None:
        t0 = time.perf_counter()
        r = await self._run(audio, self.config.final_timeout_s)
        if k in self._finalised:
            return
        self._finalised.add(k)
        if not self._accept(r):
            if r is not None:
                self.stats.rejected += 1
            return
        assert r is not None
        ms = (time.perf_counter() - t0) * 1000
        self.stats.finals += 1
        self.stats.last_final_latency_ms = ms
        self.stats.final_latencies_ms.append(ms)
        if self._metrics is not None:
            self._metrics.latency("stt.final").record_ns(round(ms * 1e6))
        self._put(
            TranscriptEvent(
                TranscriptKind.FINAL,
                r.text,
                k,
                self._clock.now_ns(),
                confidence=r.confidence,
                language=r.language,
                latency_ms=ms,
            )
        )

    # -- events out --------------------------------------------------------------------
    async def events(self) -> AsyncIterator[TranscriptEvent]:
        while True:
            ev = await self._q.get()
            if ev is None:
                return
            yield ev

    async def close(self, *, drain: bool = True) -> None:
        if self._ended:
            return
        self._closed = True
        for t in list(self._tasks):
            t.cancel()
        if not drain:
            for t in list(self._finals):
                t.cancel()
        await asyncio.gather(*self._tasks, *self._finals, return_exceptions=True)
        if self._ended:  # a concurrent close finished first
            return
        self._ended = True
        self._q.put_nowait(None)
        self._exec.shutdown(wait=False, cancel_futures=True)


def _drain(q: asyncio.Queue[TranscriptEvent | None]) -> list[TranscriptEvent | None]:
    out = []
    with contextlib.suppress(asyncio.QueueEmpty):
        while True:
            out.append(q.get_nowait())
    return out
