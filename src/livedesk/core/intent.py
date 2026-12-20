"""Versioned user intent and barge-in (D-007).

The :class:`IntentManager` is the only writer of :class:`IntentState`. It turns VAD and
transcript events into three levels of reaction:

1. **Speech onset → hold.** ``speech_started()`` synchronously adds a ``SPEECH`` hold.
   From that instant :meth:`IntentState.admission_rejection` refuses every action.
2. **Diverging partial → provisional supersession.** ``partial(text)`` asks the
   :class:`InterruptClassifier` whether the words so far depart from the committed
   instruction. If they do (or contain a stop cue), the intent becomes *superseding*:
   supersede hooks fire (the runtime cancels inference and purges queued actions), a
   ``SUPERSEDE``/``STOP`` hold is added, and the committed version is **not** changed.
3. **Final transcript → commit.** ``final(text)`` either commits a new instruction
   (``committed_version += 1``) or, for fillers and repeats, keeps the version, clears
   the provisional state, releases the holds and fires resume hooks so planning can
   continue.

Holds carry deadlines, so false positives never deadlock execution:

* ``SPEECH`` lasts at most ``max_hold_s`` from onset. After speech ends it is shortened
  to ``final_grace_s`` (waiting briefly for a late final transcript). This resolves Q3:
  a VAD segment that produces no transcript releases on its own.
* ``SUPERSEDE``/``STOP`` last at most ``max_hold_s``. If the final transcript never
  arrives, :meth:`IntentManager.tick` **abandons** the old instruction: it commits an
  empty intent (``version += 1``, no text) instead of resuming work the user was
  interrupting. This resolves Q2.

Expired holds stop blocking admission immediately (admission checks the deadline). The
state cleanup and its events happen on the next ``tick()``.

Admission guarantee (invariants I1 and I8): an action is admissible only if its
``intent_version == committed_version``, no supersession is pending, the committed
intent is not a stop, and no hold is active.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Final, Protocol

from livedesk.core.cells import Writer
from livedesk.core.clock import Clock, seconds_to_ns
from livedesk.core.events import EventBus, EventKind


class HoldReason(StrEnum):
    SPEECH = "speech"
    SUPERSEDE = "supersede"
    STOP = "stop"


class AdmissionVerdict(StrEnum):
    STALE_INTENT = "STALE_INTENT"
    INTENT_SUPERSEDING = "INTENT_SUPERSEDING"
    INTENT_STOPPED = "INTENT_STOPPED"
    NO_INTENT = "NO_INTENT"
    DISPATCH_HELD = "DISPATCH_HELD"


@dataclass(frozen=True, slots=True)
class IntentState:
    committed_version: int = 0
    committed_text: str | None = None
    is_stop: bool = False
    partial_text: str | None = None
    superseding: bool = False
    speech_active: bool = False
    holds: tuple[tuple[HoldReason, int], ...] = ()  # (reason, deadline_ns)
    updated_at_ns: int = 0

    def active_holds(self, now_ns: int) -> tuple[HoldReason, ...]:
        return tuple(r for r, deadline in self.holds if deadline > now_ns)

    def is_held(self, now_ns: int) -> bool:
        return any(deadline > now_ns for _, deadline in self.holds)

    def has_actionable_intent(self) -> bool:
        return self.committed_text is not None and not self.is_stop

    def admission_rejection(self, intent_version: int, now_ns: int) -> AdmissionVerdict | None:
        """``None`` if an action for ``intent_version`` may be admitted right now."""
        if intent_version != self.committed_version:
            return AdmissionVerdict.STALE_INTENT
        if self.is_stop:
            return AdmissionVerdict.INTENT_STOPPED
        if self.committed_text is None:
            return AdmissionVerdict.NO_INTENT
        if self.superseding:
            return AdmissionVerdict.INTENT_SUPERSEDING
        if self.is_held(now_ns):
            return AdmissionVerdict.DISPATCH_HELD
        return None


class Verdict(StrEnum):
    FILLER = "filler"  # no content ("uh", "um")
    UNDECIDED = "undecided"  # partial too short to judge
    SAME = "same"  # continuation or repetition of the committed instruction
    DIVERGE = "diverge"  # a materially different instruction
    STOP = "stop"  # stop / wait / cancel
    NEW = "new"  # first instruction (nothing committed yet)


class InterruptClassifier(Protocol):
    def classify(self, committed: str | None, text: str, *, final: bool) -> Verdict: ...


_WORD = re.compile(r"[a-z0-9']+")
FILLERS: Final = frozenset({"uh", "um", "umm", "er", "erm", "hmm", "mm", "ah", "eh"})
STOP_WORDS: Final = frozenset({"stop", "wait", "pause", "cancel", "abort", "halt", "freeze"})
STOP_PHRASES: Final = ("hold on", "never mind", "nevermind", "don't do that", "do not do that")
INTERRUPT_CUES: Final = frozenset({"actually", "instead", "no", "nope", "rather", "scratch"})
STOPWORDS: Final = frozenset(
    {
        "a", "an", "the", "to", "of", "and", "or", "in", "on", "at", "for", "my", "me",
        "please", "can", "you", "could", "would", "i", "it", "this", "that", "with",
        "from", "into", "up", "then", "now", "just",
    }
)  # fmt: skip


def tokens(text: str) -> list[str]:
    return _WORD.findall(text.lower())


@dataclass(frozen=True, slots=True)
class RuleBasedInterruptClassifier:
    """Deterministic default classifier (resolves Q1; see D-007).

    * Only fillers → ``FILLER``.
    * A stop word in the first two tokens, or anywhere in an utterance of ≤ 3 tokens,
      or a stop phrase → ``STOP``.
    * Nothing committed → ``NEW`` (``UNDECIDED`` for partials below ``min_tokens``).
    * An interrupt cue as the first token ("actually ...", "no, ...") → ``DIVERGE``.
    * Otherwise, compare content-word Jaccard similarity with the committed
      instruction: below ``threshold`` → ``DIVERGE``, else ``SAME``. Partials with fewer
      than ``min_tokens`` content words are ``UNDECIDED``.

    It is deliberately conservative and explainable. Its false positives cost one
    replan, never a wrong action, because admission always re-checks the committed version.
    """

    threshold: float = 0.34
    min_tokens: int = 3

    def classify(self, committed: str | None, text: str, *, final: bool) -> Verdict:
        words = tokens(text)
        content = [w for w in words if w not in FILLERS]
        if not content:
            return Verdict.FILLER
        lowered = " ".join(content)
        if (
            any(w in STOP_WORDS for w in content[:2])
            or (len(content) <= 3 and any(w in STOP_WORDS for w in content))
            or any(p in lowered for p in STOP_PHRASES)
        ):
            return Verdict.STOP
        meaningful = [w for w in content if w not in STOPWORDS]
        if committed is None:
            if not final and len(meaningful) < self.min_tokens:
                return Verdict.UNDECIDED
            return Verdict.NEW
        if content[0] in INTERRUPT_CUES:
            return Verdict.DIVERGE
        if not final and len(meaningful) < self.min_tokens:
            return Verdict.UNDECIDED
        a = {w for w in tokens(committed) if w not in STOPWORDS}
        b = set(meaningful)
        union = a | b
        similarity = len(a & b) / len(union) if union else 1.0
        return Verdict.DIVERGE if similarity < self.threshold else Verdict.SAME


@dataclass(frozen=True, slots=True)
class IntentConfig:
    max_hold_s: float = 8.0
    final_grace_s: float = 1.5


SupersedeHook = Callable[[IntentState, str], None]  # (state, reason)
StateHook = Callable[[IntentState], None]


@dataclass
class _Hooks:
    supersede: list[SupersedeHook] = field(default_factory=list)
    commit: list[StateHook] = field(default_factory=list)
    resume: list[StateHook] = field(default_factory=list)


class IntentManager:
    """Sole writer of :class:`IntentState`. All methods are synchronous."""

    def __init__(
        self,
        writer: Writer[IntentState],
        clock: Clock,
        bus: EventBus,
        *,
        classifier: InterruptClassifier | None = None,
        config: IntentConfig | None = None,
    ) -> None:
        self._w = writer
        self._clock = clock
        self._bus = bus
        self._classifier = classifier or RuleBasedInterruptClassifier()
        self._cfg = config or IntentConfig()
        self._hooks = _Hooks()

    @property
    def state(self) -> IntentState:
        return self._w.get()

    # -- hook registration ---------------------------------------------------------

    def on_supersede(self, hook: SupersedeHook) -> None:
        """Called when the committed instruction becomes obsolete (provisionally or
        by commit): cancel in-flight inference and purge queued actions."""
        self._hooks.supersede.append(hook)

    def on_commit(self, hook: StateHook) -> None:
        self._hooks.commit.append(hook)

    def on_resume(self, hook: StateHook) -> None:
        """Called when a provisional supersession turned out to be a false positive."""
        self._hooks.resume.append(hook)

    # -- inputs --------------------------------------------------------------------

    def speech_started(self, *, vad_start_ns: int | None = None) -> None:
        now = self._clock.now_ns()
        st = self._set_hold(
            self.state, HoldReason.SPEECH, now + seconds_to_ns(self._cfg.max_hold_s)
        )
        self._write(replace(st, speech_active=True))
        self._bus.publish(
            EventKind.SPEECH_STARTED,
            intent_version=st.committed_version,
            speech_start_ns=vad_start_ns if vad_start_ns is not None else now,
        )
        self._bus.publish(
            EventKind.DISPATCH_HELD, intent_version=st.committed_version, reason="speech"
        )

    def speech_ended(self, *, vad_end_ns: int | None = None) -> None:
        """``vad_end_ns``: when speech actually ended (VAD reports it after a silence
        hangover). Recorded for the speech-end → first-action metric."""
        now = self._clock.now_ns()
        st = self.state
        grace = now + seconds_to_ns(self._cfg.final_grace_s)
        holds = tuple((r, min(d, grace) if r is HoldReason.SPEECH else d) for r, d in st.holds)
        self._write(replace(st, speech_active=False, holds=holds))
        self._bus.publish(
            EventKind.SPEECH_ENDED,
            intent_version=st.committed_version,
            speech_end_ns=vad_end_ns if vad_end_ns is not None else now,
        )

    def partial(self, text: str) -> None:
        now = self._clock.now_ns()
        st = replace(self.state, partial_text=text)
        verdict = self._classifier.classify(st.committed_text, text, final=False)
        self._bus.publish(
            EventKind.TRANSCRIPT_PARTIAL,
            intent_version=st.committed_version,
            text=text,
            verdict=verdict.value,
        )
        deadline = now + seconds_to_ns(self._cfg.max_hold_s)
        if verdict is Verdict.STOP:
            st = self._set_hold(st, HoldReason.STOP, deadline)
            self._write(st)
            self._supersede(st, "stop")
        elif verdict is Verdict.DIVERGE and st.has_actionable_intent():
            st = self._set_hold(st, HoldReason.SUPERSEDE, deadline)
            self._write(st)
            self._supersede(st, "diverging_partial")
        else:
            self._write(st)

    def final(self, text: str) -> None:
        st = self.state
        verdict = self._classifier.classify(st.committed_text, text, final=True)
        self._bus.publish(
            EventKind.TRANSCRIPT_FINAL,
            intent_version=st.committed_version,
            text=text,
            verdict=verdict.value,
        )
        if verdict in (Verdict.NEW, Verdict.DIVERGE, Verdict.STOP):
            self._commit(text.strip(), is_stop=verdict is Verdict.STOP, reason=verdict.value)
        elif st.superseding:
            # A diverging partial was followed by a final that is not a new instruction
            # (e.g. only a filler, or a repetition). A false positive: resume.
            self._resume(reason=f"final_{verdict.value}")
        else:
            self._release(st, (HoldReason.SPEECH,))
            self._bus.publish(
                EventKind.INTENT_UNCHANGED, intent_version=st.committed_version, text=text
            )

    def discard(self, text: str, *, reason: str) -> None:
        """A final that was heard but did not come from the user (e.g. the agent's own
        prompt picked up by the microphone, D-035). Never committed. Holds are released,
        or the superseded task resumes, exactly as for a final that is only a filler.
        """
        st = self.state
        self._bus.publish(
            EventKind.TRANSCRIPT_DISCARDED,
            intent_version=st.committed_version, text=text, reason=reason,
        )  # fmt: skip
        if st.superseding:
            self._resume(reason=f"discarded_{reason}")
        else:
            self._release(st, (HoldReason.SPEECH,))

    def set_instruction(self, text: str) -> None:
        """Commit a typed instruction directly (UI or scenario), bypassing speech."""
        self._commit(text.strip(), is_stop=False, reason="typed")

    def stop(self, reason: str = "stop") -> None:
        """Commit a stop intent immediately (e.g. a UI stop button without e-stop)."""
        self._commit("stop", is_stop=True, reason=reason)

    def tick(self) -> None:
        """Apply expired holds. Call periodically (the listen loop does)."""
        now = self._clock.now_ns()
        st = self.state
        expired = tuple(r for r, d in st.holds if d <= now)
        if not expired:
            return
        if st.superseding and (HoldReason.SUPERSEDE in expired or HoldReason.STOP in expired):
            # The final transcript never arrived: abandon, don't resume the old task (Q2).
            self._commit(None, is_stop=False, reason="supersede_timeout")
            return
        self._release(st, expired)

    # -- internals -----------------------------------------------------------------

    def _write(self, st: IntentState) -> None:
        self._w.set(replace(st, updated_at_ns=self._clock.now_ns()))

    @staticmethod
    def _set_hold(st: IntentState, reason: HoldReason, deadline: int) -> IntentState:
        holds = (*((r, d) for r, d in st.holds if r is not reason), (reason, deadline))
        return replace(st, holds=holds)

    def _supersede(self, st: IntentState, reason: str) -> None:
        was = st.superseding
        st = replace(st, superseding=True)
        self._write(st)
        if not was:
            self._bus.publish(
                EventKind.INTENT_SUPERSEDING, intent_version=st.committed_version, reason=reason
            )
            self._bus.publish(
                EventKind.DISPATCH_HELD, intent_version=st.committed_version, reason=reason
            )
            for hook in tuple(self._hooks.supersede):
                hook(self.state, reason)

    def _commit(self, text: str | None, *, is_stop: bool, reason: str) -> None:
        old = self.state
        keep_speech = tuple(
            (r, d) for r, d in old.holds if r is HoldReason.SPEECH and old.speech_active
        )
        new = IntentState(
            committed_version=old.committed_version + 1,
            committed_text=text or None,
            is_stop=is_stop,
            partial_text=None,
            superseding=False,
            speech_active=old.speech_active,
            holds=keep_speech,
        )
        self._write(new)
        kind = EventKind.INTENT_ABANDONED if text is None else EventKind.INTENT_COMMITTED
        self._bus.publish(
            kind,
            intent_version=new.committed_version,
            text=text,
            is_stop=is_stop,
            reason=reason,
            previous_version=old.committed_version,
        )
        if not old.superseding:  # obsolete work not yet cancelled
            for hook in tuple(self._hooks.supersede):
                hook(self.state, reason)
        if not self.state.is_held(self._clock.now_ns()):
            self._bus.publish(EventKind.DISPATCH_RELEASED, intent_version=new.committed_version)
        for chook in tuple(self._hooks.commit):
            chook(self.state)

    def _resume(self, *, reason: str) -> None:
        st = self.state
        st = replace(st, superseding=False, partial_text=None)
        self._release(st, (HoldReason.SPEECH, HoldReason.SUPERSEDE, HoldReason.STOP))
        self._bus.publish(
            EventKind.INTENT_UNCHANGED, intent_version=st.committed_version, reason=reason
        )
        for hook in tuple(self._hooks.resume):
            hook(self.state)

    def _release(self, st: IntentState, reasons: tuple[HoldReason, ...]) -> None:
        removed = [r for r, _ in st.holds if r in reasons]
        holds = tuple((r, d) for r, d in st.holds if r not in reasons)
        st = replace(st, holds=holds, partial_text=None)
        self._write(st)
        if removed and not st.is_held(self._clock.now_ns()):
            self._bus.publish(
                EventKind.DISPATCH_RELEASED,
                intent_version=st.committed_version,
                released=",".join(r.value for r in removed),
            )
