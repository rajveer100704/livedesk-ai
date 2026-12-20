"""Benchmark scenarios: the same voice input and screens for both architectures."""

from __future__ import annotations

from dataclasses import dataclass

from livedesk.runtime import VoiceTurn

SEARCH = "search for machine learning courses"


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    description: str
    voice: tuple[VoiceTurn, ...]
    expected_title: str  # text of the page heading (#title) when the task is done
    # Inject a modal this many seconds after the VAD reports the end of the last
    # utterance (that is, after its end-of-speech hangover). It lands while the model
    # is planning, so the plan's first click target becomes stale.
    modal_after_speech_end_event_s: float | None = None
    interruption: bool = False

    @property
    def utterances(self) -> int:
        return sum(1 for t in self.voice if t.text is not None)


SCENARIOS: dict[str, Scenario] = {
    s.name: s
    for s in (
        Scenario(
            "single_click",
            "Spoken 'open my calendar'. One simple, reversible click, then done.",
            (VoiceTurn(0.3, "open my calendar", 1.2),),
            "Calendar",
        ),
        Scenario(
            "multi_step_search",
            "Spoken search request: click the box, type the query, press Enter, verify.",
            (VoiceTurn(0.3, SEARCH, 2.2),),
            f"Results for {SEARCH[len('search for ') :]}",
        ),
        Scenario(
            "interruption",
            "Search request, then 'actually open my calendar' spoken while the first "
            "plan is executing.",
            (VoiceTurn(0.3, SEARCH, 2.2), VoiceTurn(3.5, "actually open my calendar", 1.4)),
            "Calendar",
            interruption=True,
        ),
        Scenario(
            "stale_modal",
            "Search request; a cookie modal covers the search box while the model is "
            "planning, so the planned first click is stale.",
            (VoiceTurn(0.3, SEARCH, 2.2),),
            f"Results for {SEARCH[len('search for ') :]}",
            modal_after_speech_end_event_s=0.3,
        ),
    )
}
