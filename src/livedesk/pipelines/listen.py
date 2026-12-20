"""LISTEN loop: audio → VAD → STT → versioned intent (barge-in, D-007).

Two child tasks, owned by a TaskGroup so that cancelling the loop cancels both:

* **pump:** reads audio chunks, runs the VAD, and **on speech start calls
  ``IntentManager.speech_started()`` immediately**, before the chunk even reaches
  STT. That is the "pause dispatch on voice activity" guarantee. It forwards audio
  to STT, signals ``end_utterance`` on speech end, calls ``intent.tick()`` so hold
  deadlines are applied, and maintains ``AudioState``.
* **transcripts:** turns STT partials and finals into ``intent.partial`` and
  ``intent.final``.

With an :class:`~livedesk.core.echo.EchoGuard` (spoken prompts on, D-035), an
utterance starting while the agent speaks is ignored entirely in half duplex. In both
modes, partials and finals that echo a recent prompt are discarded, never committed.

End of the audio stream ends the pump. The loop then closes STT, drains the
remaining transcripts and returns.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from livedesk.adapters.audio.base import AudioCaptureAdapter
from livedesk.adapters.audio.vad import VAD, VadEventKind
from livedesk.adapters.stt.base import StreamingSTTAdapter, TranscriptKind
from livedesk.core.cells import Writer
from livedesk.core.echo import EchoGuard
from livedesk.core.events import EventBus, EventKind
from livedesk.core.intent import IntentManager
from livedesk.core.metrics import MetricsRegistry
from livedesk.core.state import AudioState


class ListenLoop:
    name = "listen"

    def __init__(
        self,
        audio: AudioCaptureAdapter,
        vad: VAD,
        stt: StreamingSTTAdapter,
        intent: IntentManager,
        state: Writer[AudioState],
        bus: EventBus,
        metrics: MetricsRegistry,
        *,
        echo: EchoGuard | None = None,
    ) -> None:
        self._audio = audio
        self._vad = vad
        self._stt = stt
        self._intent = intent
        self._state = state
        self._bus = bus
        self._metrics = metrics
        self._echo = echo
        self._muted = False  # the current utterance started over the agent's own voice

    def report_overflow(self, dropped_seq: int) -> None:
        self._metrics.counter("listen.audio.overflows").inc()
        self._state.update(lambda s: replace(s, overflows=s.overflows + 1))
        self._bus.publish(EventKind.AUDIO_OVERFLOW, dropped_chunk=dropped_seq)

    async def run(self) -> None:
        await self._audio.start()
        await self._stt.start()
        self._state.update(lambda s: replace(s, mic_active=True, source=self._audio.source_name))
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(self._transcripts(), name="listen:transcripts")
                await self._pump()
                await self._stt.close()  # ends the transcript stream after draining
        finally:
            self._state.update(lambda s: replace(s, mic_active=False, speech=False))
            await self._stt.close(drain=False)  # idempotent; aborts pending work on cancel
            await self._audio.close()

    async def _pump(self) -> None:
        chunks = self._metrics.counter("listen.audio.chunks")
        vad_time = self._metrics.latency("listen.vad.process")  # VAD cost per 20 ms chunk
        depth = self._metrics.gauge("listen.audio.queue_depth")
        buffer = getattr(self._audio, "buffer", None)
        clock = self._metrics.clock
        while (chunk := await self._audio.read()) is not None:
            chunks.inc()
            if buffer is not None:
                depth.set(len(buffer))
            t0 = clock.now_ns()
            vad_events = self._vad.process(chunk)
            vad_time.record_interval(t0, clock.now_ns())
            for ev in vad_events:
                if ev.kind is VadEventKind.START:
                    if self._echo is not None and self._echo.suppress_start(ev.t_ns):
                        self._muted = True
                        self._metrics.counter("listen.echo.suppressed_starts").inc()
                        continue
                    self._intent.speech_started(vad_start_ns=ev.t_ns)
                    self._state.update(lambda s: replace(s, speech=True))
                elif self._muted:
                    self._muted = False
                else:
                    self._intent.speech_ended(vad_end_ns=ev.t_ns)
                    self._state.update(lambda s: replace(s, speech=False))
                    await self._stt.end_utterance()
            await self._stt.send(chunk, speech=self._vad.in_speech and not self._muted)
            self._intent.tick()
            self._state.update(lambda s: replace(s, chunks=s.chunks + 1))
        if self._vad.in_speech and not self._muted:  # stream ended mid-utterance
            self._intent.speech_ended()
            await self._stt.end_utterance()

    async def _transcripts(self) -> None:
        async for ev in self._stt.events():
            echo = self._echo is not None and self._echo.is_echo(ev.text)
            if echo:
                self._metrics.counter("listen.echo.rejected").inc()
            if ev.kind is TranscriptKind.PARTIAL:
                if not echo:
                    self._intent.partial(ev.text)
            elif echo:
                self._intent.discard(ev.text, reason="echo")
            else:
                self._intent.final(ev.text)
