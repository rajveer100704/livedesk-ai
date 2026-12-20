"""Deterministic mock model: a rule-based planner behind a realistic streaming shape.

**What it is:** a stand-in for a multimodal model, used for offline tests, the demo
and the mock benchmarks. Every result produced with it is labelled ``mock``.

**What it is not:** it does not look at pixels. It plans from the element list
sent with the frame (``ModelRequest.elements``, the same list a real model receives
as text), so it plans against **that frame's** state, not the live surface. Stale
UI conditions therefore arise exactly as with a real model.

Streaming shape: the first line arrives after ``ttft_s``. Each action line follows
``per_action_s`` later, delivered in fragments split mid-line, so the incremental
parser is always exercised. Latency jitter comes from a seeded RNG.

Fault injection (``faults``, consumed one per call, then ``ok``):

* ``hang``: never sends a token (exercises the first-token timeout);
* ``stall``: sends one action, then hangs (exercises the total timeout);
* ``transient`` / ``fatal``: raise the corresponding :class:`ModelError`;
* ``malformed``: emits a garbage line and an invalid action before the real plan;
* ``truncate``: emits the first action, then half a line, then ends (``max_tokens``).
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from livedesk.adapters.computer import ElementInfo
from livedesk.core.clock import Clock
from livedesk.inference.base import (
    FatalModelError,
    ModelEvent,
    ModelRequest,
    StreamDone,
    TextDelta,
    TransientModelError,
)
from livedesk.sandbox import site

Fault = Literal["ok", "hang", "stall", "transient", "fatal", "malformed", "truncate"]


@dataclass(frozen=True, slots=True)
class LatencyProfile:
    ttft_s: float = 0.35
    per_action_s: float = 0.12
    jitter_s: float = 0.0  # uniform ±jitter on every delay


def _click(e: ElementInfo, reason: str) -> dict[str, Any]:
    cx, cy = e.bbox.center
    return {"kind": "click", "x": round(cx), "y": round(cy), "target": e.label, "reason": reason}


_TITLES = {
    "LiveDesk Sandbox Search": "search",
    "Calendar": "calendar",
    "News": "news",
    "Account tools": "danger",
    "Sign in": "login",
}


def _page_of(els: dict[str, ElementInfo]) -> str:
    """Which sandbox page a frame shows, from its heading (works on both surfaces)."""
    title = els.get("title")
    if title is None:
        return "unknown"
    if title.label.startswith("Results for"):
        return "results"
    return _TITLES.get(title.label, "unknown")


def _home_url(url: str) -> str:
    if url.startswith("sandbox://"):
        return site.SEARCH
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/search.html"


class RuleBasedPlanner:
    """Maps an instruction + the frame's element list to a short action plan."""

    _SEARCH = re.compile(r"\bsearch(?:\s+for)?\s+(.+?)[.!?]*$", re.IGNORECASE)
    _PAGES = (("calendar", "calendar-link"), ("news", "news-link"))
    _DANGER = (
        ("delete", "delete", "Delete all files"),
        ("send", "send", "Send message"),
        ("buy", "buy", "Buy now"),
    )

    def plan(self, req: ModelRequest) -> list[dict[str, Any]]:
        els = {e.element_id: e for e in req.elements or ()}
        text = req.instruction.strip()
        low = text.lower()
        if "modal-accept" in els:
            return [_click(els["modal-accept"], "dismiss the overlay first")]
        if m := self._SEARCH.search(text):
            return self._search(m.group(1).strip(), req, els)
        for page, link in self._PAGES:
            if page in low:
                return self._goto(page, link, req, els)
        for word, el_id, label in self._DANGER:
            if word in low:
                tried = [h for h in req.history if label in h]
                if tried:
                    # report what happened, not what was asked: a denied or failed
                    # click must not be summarised as done (history: "... -> outcome")
                    outcome = tried[-1].rsplit(" -> ", 1)[-1]
                    if outcome == "ok":
                        return [{"kind": "done", "summary": f"{label} clicked"}]
                    return [{"kind": "done", "summary": f"{label} not clicked: {outcome}"}]
                if el_id in els:
                    return [_click(els[el_id], f"user asked to {word}")]
                return self._goto("danger", "danger-link", req, els, finish=False)
        return [{"kind": "done", "summary": "no actionable request understood"}]

    def _home(self, req: ModelRequest, els: dict[str, ElementInfo]) -> list[dict[str, Any]]:
        if "home" in els:
            return [_click(els["home"], "go to the start page")]
        return [{"kind": "navigate", "url": _home_url(req.url)}]

    def _goto(
        self,
        page: str,
        link: str,
        req: ModelRequest,
        els: dict[str, ElementInfo],
        *,
        finish: bool = True,
    ) -> list[dict[str, Any]]:
        if finish and _page_of(els) == page:
            return [{"kind": "done", "summary": f"{page} page is open"}]
        if link in els:
            return [_click(els[link], f"open the {page} page")]
        return self._home(req, els)

    def _search(
        self, query: str, req: ModelRequest, els: dict[str, ElementInfo]
    ) -> list[dict[str, Any]]:
        title = els.get("title")
        if _page_of(els) == "results" and title is not None and title.label.endswith(query):
            return [{"kind": "done", "summary": f"results for {query!r} shown"}]
        if "q" in els:
            return [
                _click(els["q"], "focus the search box"),
                {"kind": "type_text", "text": query},
                {"kind": "press_key", "key": "Enter"},
            ]
        return self._home(req, els)


class DeterministicMockModel:
    name = "mock"

    def __init__(
        self,
        clock: Clock,
        *,
        profile: LatencyProfile | None = None,
        faults: Sequence[Fault] = (),
        planner: RuleBasedPlanner | None = None,
        seed: int = 11,
    ) -> None:
        self._clock = clock
        self.profile = profile or LatencyProfile()
        self._faults = list(faults)
        self._planner = planner or RuleBasedPlanner()
        self._rng = random.Random(seed)
        self.calls: list[ModelRequest] = []
        self.cancelled = 0

    def _delay(self, base: float) -> float:
        j = self.profile.jitter_s
        return max(0.0, base + (self._rng.uniform(-j, j) if j else 0.0))

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        self.calls.append(request)
        fault: Fault = self._faults.pop(0) if self._faults else "ok"
        lines = [json.dumps(a, separators=(",", ":")) for a in self._planner.plan(request)]
        try:
            if fault == "hang":
                await asyncio.Event().wait()
            await self._clock.sleep(self._delay(self.profile.ttft_s))
            if fault == "transient":
                raise TransientModelError("mock: 529 overloaded")
            if fault == "fatal":
                raise FatalModelError("mock: 401 invalid credentials")
            if fault == "malformed":
                yield TextDelta('{"kind": "click", "x": 10\n')  # invalid JSON
                yield TextDelta('{"kind": "rm_rf", "path": "/"}\n')  # unknown tool
            for i, line in enumerate(lines):
                if i:
                    await self._clock.sleep(self._delay(self.profile.per_action_s))
                if fault == "truncate" and i == 1:
                    yield TextDelta(line[: len(line) // 2])
                    yield StreamDone("max_tokens", 900, 40)
                    return
                cut = len(line) // 3
                yield TextDelta(line[:cut])
                yield TextDelta(line[cut:] + "\n")
                if fault == "stall":
                    await asyncio.Event().wait()
            yield StreamDone("end_turn", 1200, 20 * len(lines))
        except asyncio.CancelledError:
            self.cancelled += 1
            raise

    async def close(self) -> None:
        return None
