"""Echo handling for full-duplex voice (D-035).

With speakers, the microphone also hears the agent's own spoken prompts. Without a
guard, two things go wrong:

* **self barge-in:** the agent's voice is detected as speech, so dispatch pauses and
  the prompt cancels itself;
* **self-instruction:** STT transcribes "Approval needed: click Delete all files", and
  that text reaches the intent manager as if the user had said it.

Two independent defences:

1. **Duplex policy** (at speech start). ``half``: speech that starts while a prompt is
   playing, or within ``tail_s`` after it, is ignored as a whole. No barge-in on
   prompts, no echo. ``full``: speech may barge in at any time. Use it only with
   headphones or OS echo cancellation.
2. **Transcript echo filter** (always on, in both modes). A partial or final is treated
   as echo, not as user speech, if it matches a prompt spoken in the last ``window_s``.
   It matches when at least ``match`` of its words are an in-order subsequence of the
   prompt, or when its characters align to a substring of the prompt with at least
   ``match`` similarity. Utterances of one word are
   never treated as echo, so "stop", "yes" and "no" always get through.

Neither is acoustic echo cancellation. Measured with real Piper and real Whisper over
a simulated acoustic path (``benchmarks/results/v0.2/echo``), the transcript filter
catches clean echo but not echo that Whisper garbles beyond recognition (a distant,
noisy path). So ``full`` duplex with open speakers is unsafe, and ``half`` is the
default. Residual risk in ``full`` mode: real user speech that mostly repeats the
prompt's words is dropped.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Literal

from livedesk.adapters.stt.wer import normalize
from livedesk.core.clock import Clock
from livedesk.core.events import Event, EventBus, EventKind

DuplexMode = Literal["half", "full"]


@dataclass(frozen=True)
class SpokenPrompt:
    words: tuple[str, ...]
    started_ns: int
    ended_ns: int | None  # None while playing


def _subsequence_fraction(heard: list[str], prompt: tuple[str, ...]) -> float:
    """Fraction of ``heard`` words found, in order, in ``prompt`` (LCS / len(heard))."""
    if not heard:
        return 0.0
    prev = [0] * (len(prompt) + 1)
    for h in heard:
        cur = [0] * (len(prompt) + 1)
        for j, p in enumerate(prompt, 1):
            cur[j] = prev[j - 1] + 1 if h == p else max(prev[j], cur[j - 1])
        prev = cur
    return prev[-1] / len(heard)


def _char_similarity(heard: list[str], prompt: tuple[str, ...]) -> float:
    """1 - (edit distance of ``heard`` to its best-matching substring of ``prompt``) /
    len(heard), on characters. This catches near-misses such as "need it" for "needed"."""
    a, b = " ".join(heard), " ".join(prompt)
    if not a:
        return 0.0
    prev = [0] * (len(b) + 1)  # free start anywhere in the prompt
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = cur
    return 1 - min(prev) / len(a)  # free end anywhere in the prompt


class EchoGuard:
    def __init__(
        self,
        clock: Clock,
        bus: EventBus,
        *,
        mode: DuplexMode = "half",
        tail_s: float = 0.3,
        window_s: float = 6.0,
        min_words: int = 2,
        match: float = 0.8,
        keep: int = 16,
    ) -> None:
        self._clock = clock
        self.mode: DuplexMode = mode
        self._tail_ns = int(tail_s * 1e9)
        self._window_ns = int(window_s * 1e9)
        self._min_words = min_words
        self._match = match
        self._prompts: deque[SpokenPrompt] = deque(maxlen=keep)
        self._remove = bus.add_listener(self._on_event)
        self.suppressed_starts = 0
        self.rejected = 0

    def close(self) -> None:
        self._remove()

    def _on_event(self, ev: Event) -> None:
        if ev.kind is EventKind.TTS_STARTED:
            words = tuple(normalize(str(ev.data.get("text", ""))))
            self._prompts.append(SpokenPrompt(words, ev.t_ns, None))
        elif ev.kind is EventKind.TTS_ENDED:
            for i in range(len(self._prompts) - 1, -1, -1):
                p = self._prompts[i]
                if p.ended_ns is None:
                    self._prompts[i] = SpokenPrompt(p.words, p.started_ns, ev.t_ns)
                    break

    def playing(self, now_ns: int | None = None) -> bool:
        """A prompt is playing, or ended less than ``tail_s`` ago (room reverb, buffers)."""
        now = self._clock.now_ns() if now_ns is None else now_ns
        return any(p.ended_ns is None or now - p.ended_ns < self._tail_ns for p in self._prompts)

    def suppress_start(self, t_ns: int) -> bool:
        """Half duplex: ignore an utterance that starts while the agent is speaking."""
        if self.mode == "half" and self.playing(max(t_ns, 0)):
            self.suppressed_starts += 1
            return True
        return False

    def is_echo(self, text: str) -> bool:
        heard = normalize(text)
        if len(heard) < self._min_words:
            return False
        now = self._clock.now_ns()
        for p in self._prompts:
            recent = p.ended_ns is None or now - p.ended_ns <= self._window_ns
            if not recent:
                continue
            if _subsequence_fraction(heard, p.words) >= self._match:
                return True
            if _char_similarity(heard, p.words) >= self._match:
                return True
        return False
