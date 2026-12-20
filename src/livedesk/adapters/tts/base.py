"""Text-to-speech contract (spec section 8).

``pipelines/announce.AnnounceLoop`` speaks short status prompts through this
contract: approval requests, task completion and emergency stop. User speech
cancels them (barge-in). No real TTS engine is integrated (D-025):
:class:`RecordingTTS` keeps the most recent prompts, which the CLI demo prints;
:class:`NullTTS` discards them.
"""

from __future__ import annotations

from collections import deque
from typing import Protocol


class StreamingTTSAdapter(Protocol):
    async def speak(self, text: str) -> None: ...

    async def cancel(self) -> None: ...


class NullTTS:
    async def speak(self, text: str) -> None:
        return None

    async def cancel(self) -> None:
        return None


class RecordingTTS:
    def __init__(self, keep: int = 200) -> None:
        self.spoken: deque[str] = deque(maxlen=keep)  # bounded for long UI sessions
        self.cancelled = 0

    async def speak(self, text: str) -> None:
        self.spoken.append(text)

    async def cancel(self) -> None:
        self.cancelled += 1
