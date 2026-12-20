"""Streaming speech-to-text contract and a deterministic scripted implementation.

Real streaming STT services receive audio continuously and return transcript events
asynchronously (partials while the user speaks, a final after the utterance ends).
The contract mirrors that shape:

* ``send(chunk, speech=...)`` feeds audio (non-blocking for the caller);
* ``end_utterance()`` marks VAD end of speech;
* ``events()`` yields :class:`TranscriptEvent` asynchronously.

No real STT provider is integrated (D-025): every candidate needs credentials or a
heavyweight local model, and neither is available here. :class:`ScriptedSTT` makes
the listen pipeline fully testable: for the *k*-th utterance it reveals the scripted
text word by word in proportion to the speech audio received (partials), then emits the
final ``final_latency_s`` after ``end_utterance``. Utterances scripted as ``None``
(coughs, noise) produce no transcript, which is a realistic STT outcome.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from livedesk.adapters.audio.base import AudioChunk
from livedesk.core.clock import Clock


class TranscriptKind(StrEnum):
    PARTIAL = "partial"
    FINAL = "final"


@dataclass(frozen=True, slots=True)
class TranscriptEvent:
    kind: TranscriptKind
    text: str
    utterance: int
    t_ns: int
    confidence: float | None = None  # 0..1 where the engine reports it
    language: str | None = None
    latency_ms: float | None = None  # FINAL: end of utterance → transcript


class StreamingSTTAdapter(Protocol):
    async def start(self) -> None: ...

    async def send(self, chunk: AudioChunk, *, speech: bool) -> None: ...

    async def end_utterance(self) -> None: ...

    def events(self) -> AsyncIterator[TranscriptEvent]: ...

    async def close(self, *, drain: bool = True) -> None:
        """End the stream. ``drain=True`` delivers pending finals first;
        ``drain=False`` aborts them (shutdown). Idempotent."""
        ...


class ScriptedSTT:
    def __init__(
        self,
        clock: Clock,
        utterances: Sequence[str | None],
        *,
        words_per_second: float = 3.0,
        final_latency_s: float = 0.15,
    ) -> None:
        self._clock = clock
        self._utterances = list(utterances)
        self._wps = words_per_second
        self._final_latency_s = final_latency_s
        self._q: asyncio.Queue[TranscriptEvent | None] = asyncio.Queue()
        self._k = -1  # current utterance index
        self._speech_s = 0.0
        self._revealed = 0
        self._in_utt = False
        self._pending: set[asyncio.Task[None]] = set()
        self._closed = False

    async def start(self) -> None:
        return None

    def _text(self) -> str | None:
        return self._utterances[self._k] if 0 <= self._k < len(self._utterances) else None

    async def send(self, chunk: AudioChunk, *, speech: bool) -> None:
        if not speech:
            return
        if not self._in_utt:
            self._in_utt = True
            self._k += 1
            self._speech_s = 0.0
            self._revealed = 0
        self._speech_s += chunk.duration_ns / 1e9
        text = self._text()
        if text is None:
            return
        words = text.split()
        n = min(len(words), int(self._speech_s * self._wps))
        if n > self._revealed:
            self._revealed = n
            await self._q.put(
                TranscriptEvent(
                    TranscriptKind.PARTIAL, " ".join(words[:n]), self._k, self._clock.now_ns()
                )
            )

    async def end_utterance(self) -> None:
        if not self._in_utt:
            return
        self._in_utt = False
        text, k = self._text(), self._k
        if text is None:
            return

        async def deliver() -> None:
            await self._clock.sleep(self._final_latency_s)
            await self._q.put(TranscriptEvent(TranscriptKind.FINAL, text, k, self._clock.now_ns()))

        task = asyncio.create_task(deliver())
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def events(self) -> AsyncIterator[TranscriptEvent]:
        while True:
            ev = await self._q.get()
            if ev is None:
                return
            yield ev

    async def close(self, *, drain: bool = True) -> None:
        if not drain:
            for task in list(self._pending):
                task.cancel()
        await asyncio.gather(*list(self._pending), return_exceptions=True)
        if not self._closed:
            self._closed = True
            await self._q.put(None)
