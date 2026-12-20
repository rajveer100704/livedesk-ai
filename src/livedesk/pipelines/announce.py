"""ANNOUNCE loop: short spoken status prompts through a ``StreamingTTSAdapter``.

It speaks only these prompts:

* an approval request: "Approval needed: <action>";
* task completion: "Done.";
* an emergency stop: "Emergency stop.".

Each prompt is queued by a synchronous bus listener and spoken by this loop, one at
a time. Barge-in also covers the agent's own voice: when the user starts speaking
(``speech.started``), the prompt being spoken is cancelled and queued prompts are
dropped. They described a state the user is already talking over.

The loop is optional (``RuntimeConfig.tts``). It is off in benchmarks, so the
measured code path does not include it. Spoken text is never an instruction
source: nothing reads it back.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque

from livedesk.adapters.tts.base import StreamingTTSAdapter
from livedesk.core.events import Event, EventBus, EventKind

log = logging.getLogger(__name__)


class AnnounceLoop:
    name = "announce"

    def __init__(self, tts: StreamingTTSAdapter, bus: EventBus, *, max_queued: int = 8) -> None:
        self._tts = tts
        self._bus = bus
        self._queue: deque[str] = deque(maxlen=max_queued)  # oldest dropped when full
        self._wake = asyncio.Event()
        self._speaking: asyncio.Task[None] | None = None
        self._remove_listener = bus.add_listener(self._on_event)

    def _on_event(self, ev: Event) -> None:
        k = ev.kind
        if k is EventKind.SPEECH_STARTED:
            self._queue.clear()
            if self._speaking is not None and not self._speaking.done():
                self._speaking.cancel("barge-in")
            return
        if k is EventKind.APPROVAL_REQUESTED:
            what = ev.data.get("spoken") or ev.data.get("action") or "an action"
            text = f"Approval needed: {what}"
        elif k is EventKind.TASK_COMPLETED:
            text = "Done."
        elif k is EventKind.EMERGENCY_STOP:
            self._queue.clear()  # nothing queued before the stop is still relevant
            text = "Emergency stop."
        else:
            return
        self._queue.append(text)
        self._wake.set()

    async def run(self) -> None:
        try:
            while True:
                await self._wake.wait()
                self._wake.clear()
                while self._queue:
                    text = self._queue.popleft()
                    # Published before any audio plays: the echo guard (D-035) must know
                    # the prompt before the microphone can hear it.
                    self._bus.publish(EventKind.TTS_STARTED, text=text)
                    self._speaking = asyncio.create_task(self._tts.speak(text), name="tts")
                    await asyncio.wait({self._speaking})
                    task, self._speaking = self._speaking, None
                    self._bus.publish(
                        EventKind.TTS_ENDED, text=text, cancelled=task.cancelled(),
                        failed=not task.cancelled() and task.exception() is not None,
                    )  # fmt: skip
                    if task.cancelled():
                        with contextlib.suppress(Exception):
                            await self._tts.cancel()
                    elif task.exception() is not None:
                        # A TTS fault must never take the agent down; prompts are advisory.
                        log.warning("TTS failed: %r", task.exception())
        finally:
            self._remove_listener()
            if self._speaking is not None:
                self._speaking.cancel()
                await asyncio.gather(self._speaking, return_exceptions=True)
                self._bus.publish(EventKind.TTS_ENDED, cancelled=True, failed=False)
