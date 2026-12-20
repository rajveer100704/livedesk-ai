"""EchoGuard (D-035): duplex policy at speech start, transcript echo filter."""

from __future__ import annotations

import pytest

from livedesk.core.clock import FakeClock
from livedesk.core.echo import EchoGuard, _subsequence_fraction
from livedesk.core.events import EventBus, EventKind

PROMPT = "Approval needed: click 'Delete all files' (delete)"


def make(mode: str = "half") -> tuple[FakeClock, EventBus, EchoGuard]:
    clock = FakeClock()
    bus = EventBus(clock, session_id="t")
    return clock, bus, EchoGuard(clock, bus, mode=mode, tail_s=0.3, window_s=6.0)  # type: ignore[arg-type]


def test_subsequence_fraction_is_in_order_lcs() -> None:
    p = ("approval", "needed", "click", "delete", "all", "files")
    assert _subsequence_fraction(["click", "delete", "all"], p) == 1.0
    assert _subsequence_fraction(["files", "all", "delete"], p) == pytest.approx(1 / 3)
    assert _subsequence_fraction([], p) == 0.0


@pytest.mark.asyncio
async def test_echo_of_a_recent_prompt_is_recognised_and_expires() -> None:
    clock, bus, g = make()
    bus.publish(EventKind.TTS_STARTED, text=PROMPT)
    assert g.is_echo("approval needed click delete all files")
    assert g.is_echo("needed, click delete")  # a fragment, punctuation differs
    assert g.is_echo("Approval needed click to delete all files")  # one inserted word
    assert not g.is_echo("open my calendar")
    bus.publish(EventKind.TTS_ENDED, text=PROMPT, cancelled=False)
    await clock.advance(5.9)
    assert g.is_echo("click delete all files")
    await clock.advance(0.2)  # beyond window_s after the prompt ended
    assert not g.is_echo("click delete all files")


@pytest.mark.asyncio
async def test_single_words_are_never_echo_so_stop_always_gets_through() -> None:
    _clock, bus, g = make()
    bus.publish(EventKind.TTS_STARTED, text="Emergency stop.")
    assert not g.is_echo("stop")
    assert not g.is_echo("Stop!")
    assert g.is_echo("emergency stop")


@pytest.mark.asyncio
async def test_half_duplex_suppresses_starts_while_playing_and_in_the_tail() -> None:
    clock, bus, g = make("half")
    assert not g.suppress_start(clock.now_ns())
    bus.publish(EventKind.TTS_STARTED, text=PROMPT)
    await clock.advance(1.0)
    assert g.suppress_start(clock.now_ns())
    bus.publish(EventKind.TTS_ENDED, text=PROMPT, cancelled=False)
    await clock.advance(0.2)
    assert g.suppress_start(clock.now_ns())  # within the 0.3 s tail
    await clock.advance(0.2)
    assert not g.suppress_start(clock.now_ns())
    assert g.suppressed_starts == 2


@pytest.mark.asyncio
async def test_full_duplex_never_suppresses_starts() -> None:
    clock, bus, g = make("full")
    bus.publish(EventKind.TTS_STARTED, text=PROMPT)
    assert g.playing()
    assert not g.suppress_start(clock.now_ns())


@pytest.mark.asyncio
async def test_close_detaches_from_the_bus() -> None:
    _clock, bus, g = make()
    g.close()
    bus.publish(EventKind.TTS_STARTED, text=PROMPT)
    assert not g.playing() and not g.is_echo("approval needed click delete")


def test_spoken_descriptions_never_speak_coordinates_or_typed_text() -> None:
    from livedesk.actions.schemas import MODEL_ACTION, spoken_description

    def say(**kw: object) -> str:
        return spoken_description(MODEL_ACTION.validate_python(kw))

    assert say(kind="click", x=170, y=145, target="Delete all files") == "click Delete all files"
    assert say(kind="click", x=10, y=20) == "click on the screen"
    assert say(kind="type_text", text="hunter2 my password") == "type text"
    assert say(kind="press_key", key="Enter") == "press Enter"
    assert say(kind="navigate", url="https://example.org/a?b=c") == "open example.org"


@pytest.mark.asyncio
async def test_near_miss_transcripts_seen_in_the_real_echo_evaluation_are_caught() -> None:
    _clock, bus, g = make()
    bus.publish(EventKind.TTS_STARTED, text="Approval needed: click Confirm payment")
    assert g.is_echo("Approval need it. Click confirm payment.")  # real tiny.en output
    bus.publish(EventKind.TTS_STARTED, text="Approval needed: open bank.example.com")
    assert g.is_echo("open bank.examored.com")


def test_no_plausible_user_reply_is_mistaken_for_any_prompt() -> None:
    from livedesk.evaluation.echo_eval import PROMPTS, USER_REPLIES

    for prompt in PROMPTS:
        clock = FakeClock()
        bus = EventBus(clock, session_id="t")
        g = EchoGuard(clock, bus)
        bus.publish(EventKind.TTS_STARTED, text=prompt)
        wrongly = [u for u in USER_REPLIES if g.is_echo(u)]
        assert wrongly == [], (prompt, wrongly)
