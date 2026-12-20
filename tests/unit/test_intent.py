from __future__ import annotations

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from livedesk.core.cells import StateCell
from livedesk.core.clock import FakeClock, seconds_to_ns
from livedesk.core.events import EventBus, EventKind
from livedesk.core.intent import (
    AdmissionVerdict,
    HoldReason,
    IntentConfig,
    IntentManager,
    IntentState,
    RuleBasedInterruptClassifier,
    Verdict,
)


class Harness:
    def __init__(self, max_hold_s: float = 8.0, grace_s: float = 1.5) -> None:
        self.clock = FakeClock()
        self.bus = EventBus(self.clock)
        self.cell = StateCell("intent", IntentState())
        self.mgr = IntentManager(
            self.cell.claim_writer("intent"),
            self.clock,
            self.bus,
            config=IntentConfig(max_hold_s=max_hold_s, final_grace_s=grace_s),
        )
        self.supersedes: list[tuple[int, str]] = []
        self.commits: list[int] = []
        self.resumes: list[int] = []
        self.mgr.on_supersede(lambda s, r: self.supersedes.append((s.committed_version, r)))
        self.mgr.on_commit(lambda s: self.commits.append(s.committed_version))
        self.mgr.on_resume(lambda s: self.resumes.append(s.committed_version))

    def verdict(self, version: int) -> AdmissionVerdict | None:
        return self.cell.get().admission_rejection(version, self.clock.now_ns())


# -- classifier ------------------------------------------------------------------------

C = RuleBasedInterruptClassifier()
OPEN = "open the browser and search for machine learning courses"


@pytest.mark.parametrize(
    ("committed", "text", "final", "expected"),
    [
        (OPEN, "uh um", True, Verdict.FILLER),
        (OPEN, "stop", False, Verdict.STOP),
        (OPEN, "wait wait", False, Verdict.STOP),
        (OPEN, "hold on a second", False, Verdict.STOP),
        (OPEN, "please stop that", False, Verdict.STOP),
        (OPEN, "actually open my calendar", False, Verdict.DIVERGE),
        (OPEN, "no", False, Verdict.DIVERGE),
        (OPEN, "open my", False, Verdict.UNDECIDED),
        (OPEN, "open my calendar for tomorrow", False, Verdict.DIVERGE),
        (OPEN, "search for machine learning courses", True, Verdict.SAME),
        (None, "open", False, Verdict.UNDECIDED),
        (None, "open the settings page", False, Verdict.NEW),
        (None, "open", True, Verdict.NEW),
        # Conservative by design: a leading stop word stops, even if it is a noun.
        (OPEN, "the stop button colour is wrong", True, Verdict.STOP),
    ],
)
def test_classifier(committed: str | None, text: str, final: bool, expected: Verdict) -> None:
    assert C.classify(committed, text, final=final) is expected


# -- basic commit / admission ----------------------------------------------------------


def test_no_intent_rejects_and_commit_versions() -> None:
    h = Harness()
    assert h.verdict(0) is AdmissionVerdict.NO_INTENT
    h.mgr.set_instruction("open the search page")
    assert h.cell.get().committed_version == 1
    assert h.verdict(1) is None
    assert h.verdict(0) is AdmissionVerdict.STALE_INTENT
    assert h.commits == [1]


def test_voice_activity_holds_dispatch_synchronously() -> None:
    h = Harness()
    h.mgr.set_instruction(OPEN)
    h.mgr.speech_started()  # no await between this and the check
    assert h.verdict(1) is AdmissionVerdict.DISPATCH_HELD
    assert h.bus.first(EventKind.DISPATCH_HELD, reason="speech") is not None


# -- interruptions ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_diverging_partial_supersedes_then_final_commits() -> None:
    h = Harness()
    h.mgr.set_instruction(OPEN)
    h.supersedes.clear()
    h.mgr.speech_started()
    h.mgr.partial("actually")
    assert h.supersedes == [(1, "diverging_partial")]  # obsolete work cancelled now
    assert h.cell.get().committed_version == 1  # but nothing committed yet
    assert h.verdict(1) is AdmissionVerdict.INTENT_SUPERSEDING
    h.mgr.partial("actually open my calendar")
    assert len(h.supersedes) == 1  # not re-fired for the same supersession
    await h.clock.advance(0.3)
    h.mgr.speech_ended()
    h.mgr.final("Actually, open my calendar.")
    s = h.cell.get()
    assert (s.committed_version, s.committed_text) == (2, "Actually, open my calendar.")
    assert not s.superseding and s.holds == ()
    assert h.verdict(1) is AdmissionVerdict.STALE_INTENT
    assert h.verdict(2) is None
    assert h.commits == [1, 2]
    assert len(h.supersedes) == 1


def test_final_while_still_speaking_keeps_speech_hold() -> None:
    h = Harness()
    h.mgr.set_instruction(OPEN)
    h.mgr.speech_started()
    h.mgr.final("open my calendar instead please")
    assert h.cell.get().committed_version == 2
    assert h.verdict(2) is AdmissionVerdict.DISPATCH_HELD
    h.mgr.speech_ended()
    assert h.verdict(2) is AdmissionVerdict.DISPATCH_HELD  # grace period
    h.mgr.final("uh")  # late filler final releases the speech hold
    assert h.verdict(2) is None


def test_unchanged_instruction_keeps_version() -> None:
    h = Harness()
    h.mgr.set_instruction(OPEN)
    h.supersedes.clear()
    h.mgr.speech_started()
    h.mgr.partial("search for machine learning")
    h.mgr.speech_ended()
    h.mgr.final("search for machine learning courses")
    assert h.cell.get().committed_version == 1
    assert h.supersedes == []
    assert h.verdict(1) is None
    assert h.bus.first(EventKind.INTENT_UNCHANGED) is not None


def test_false_positive_supersession_resumes_same_version() -> None:
    h = Harness()
    h.mgr.set_instruction(OPEN)
    h.mgr.speech_started()
    h.mgr.partial("no")  # looks like an interruption...
    assert h.verdict(1) is AdmissionVerdict.INTENT_SUPERSEDING
    h.mgr.speech_ended()
    h.mgr.final("um")  # ...but was only a filler
    assert h.cell.get().committed_version == 1
    assert h.resumes == [1]  # planning must restart for the same instruction
    assert h.verdict(1) is None


def test_stop_suspends_dispatch_immediately_and_commits_stop() -> None:
    h = Harness()
    h.mgr.set_instruction(OPEN)
    h.mgr.speech_started()
    h.mgr.partial("stop")
    assert h.verdict(1) is AdmissionVerdict.INTENT_SUPERSEDING
    assert HoldReason.STOP in h.cell.get().active_holds(h.clock.now_ns())
    h.mgr.speech_ended()
    h.mgr.final("stop!")
    s = h.cell.get()
    assert s.is_stop and s.committed_version == 2
    assert h.verdict(2) is AdmissionVerdict.INTENT_STOPPED
    assert h.verdict(1) is AdmissionVerdict.STALE_INTENT
    assert not s.has_actionable_intent()


def test_ui_stop() -> None:
    h = Harness()
    h.mgr.set_instruction(OPEN)
    h.mgr.stop()
    assert h.verdict(2) is AdmissionVerdict.INTENT_STOPPED


def test_repeated_interruptions_produce_strictly_increasing_versions() -> None:
    h = Harness()
    h.mgr.set_instruction(OPEN)
    texts = ["open my calendar", "actually show the weather", "no, open the news site"]
    for text in texts:
        h.mgr.speech_started()
        h.mgr.partial(text)
        h.mgr.speech_ended()
        h.mgr.final(text)
    assert h.commits == [1, 2, 3, 4]
    for old in (1, 2, 3):
        assert h.verdict(old) is AdmissionVerdict.STALE_INTENT
    assert h.verdict(4) is None


def test_obsolete_action_never_becomes_valid_again() -> None:
    """An action planned at v1 stays rejected after a change, even when every hold has
    expired and the system is idle. Cancellation is not the safety mechanism."""
    h = Harness()
    h.mgr.set_instruction(OPEN)
    action_version = 1
    h.mgr.speech_started()
    h.mgr.speech_ended()
    h.mgr.final("open my calendar instead")
    h.mgr.tick()
    assert h.verdict(action_version) is AdmissionVerdict.STALE_INTENT


# -- deadlock prevention ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_false_positive_vad_releases_after_grace_without_transcript() -> None:
    h = Harness(grace_s=1.5)
    h.mgr.set_instruction(OPEN)
    h.mgr.speech_started()
    await h.clock.advance(0.2)
    h.mgr.speech_ended()  # a cough: no transcript ever arrives
    await h.clock.advance(1.499)
    assert h.verdict(1) is AdmissionVerdict.DISPATCH_HELD
    await h.clock.advance(0.001)
    assert h.verdict(1) is None  # admissible as soon as the deadline passes
    h.mgr.tick()
    assert h.cell.get().holds == ()
    assert h.bus.first(EventKind.DISPATCH_RELEASED, released="speech") is not None


@pytest.mark.asyncio
async def test_stuck_vad_cannot_hold_longer_than_max_hold() -> None:
    h = Harness(max_hold_s=3)
    h.mgr.set_instruction(OPEN)
    h.mgr.speech_started()  # speech_ended never arrives
    await h.clock.advance(2.9)
    assert h.verdict(1) is AdmissionVerdict.DISPATCH_HELD
    await h.clock.advance(0.1)
    assert h.verdict(1) is None


@pytest.mark.asyncio
async def test_lost_final_after_supersession_abandons_old_instruction() -> None:
    h = Harness(max_hold_s=3)
    h.mgr.set_instruction(OPEN)
    h.mgr.speech_started()
    h.mgr.partial("actually open my calendar")
    h.mgr.speech_ended()
    await h.clock.advance(3)
    assert h.verdict(1) is AdmissionVerdict.INTENT_SUPERSEDING  # never resumes by itself
    h.mgr.tick()
    s = h.cell.get()
    assert s.committed_version == 2 and s.committed_text is None
    assert h.verdict(1) is AdmissionVerdict.STALE_INTENT
    assert h.verdict(2) is AdmissionVerdict.NO_INTENT  # idle, waits for the user
    assert h.bus.first(EventKind.INTENT_ABANDONED) is not None


# -- property: invariants under arbitrary speech/transcript sequences --------------------

PHRASES = [
    "uh",
    "stop",
    "actually open my calendar",
    "search for machine learning courses",
    "open the news site now",
    "no",
    "show the weather forecast today",
]


class IntentMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.h = Harness(max_hold_s=5, grace_s=1)
        self.h.mgr.set_instruction(OPEN)
        self.max_version = 1

    @rule()
    def speech_started(self) -> None:
        self.h.mgr.speech_started()

    @rule()
    def speech_ended(self) -> None:
        self.h.mgr.speech_ended()

    @rule(text=st.sampled_from(PHRASES))
    def partial(self, text: str) -> None:
        self.h.mgr.partial(text)

    @rule(text=st.sampled_from(PHRASES))
    def final(self, text: str) -> None:
        self.h.mgr.final(text)

    @rule(ms=st.integers(min_value=0, max_value=3000))
    def time_passes(self, ms: int) -> None:
        self.h.clock._now_ns += ms * 1_000_000  # synchronous time step (no sleepers)
        self.h.mgr.tick()

    @rule(ms=st.integers(min_value=0, max_value=6000))
    def time_passes_without_tick(self, ms: int) -> None:
        # Exercises the window where holds have expired but tick() has not run yet.
        self.h.clock._now_ns += ms * 1_000_000

    @invariant()
    def intent_invariants_hold(self) -> None:
        s = self.h.cell.get()
        now = self.h.clock.now_ns()
        assert s.committed_version >= self.max_version  # never goes back
        self.max_version = s.committed_version
        v = s.admission_rejection(s.committed_version, now)
        if v is None:  # admissible ⇒ nothing in the way
            assert not s.superseding and not s.is_held(now) and s.has_actionable_intent()
        if s.superseding:
            assert v is not None
        for old in range(1, s.committed_version):
            assert s.admission_rejection(old, now) is AdmissionVerdict.STALE_INTENT
        # every hold is bounded by max_hold: no permanent deadlock
        assert all(d <= now + seconds_to_ns(5) for _, d in s.holds)


TestIntentMachine = IntentMachine.TestCase
TestIntentMachine.settings = settings(max_examples=150, stateful_step_count=40)
