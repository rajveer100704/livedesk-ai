"""Sandbox site, synthetic edition.

The same pages exist as static HTML under ``livedesk/sandbox/static/`` for the
Playwright adapter. Element ids, roles and labels match, so scenarios and the mock
planner work unchanged on both surfaces.

Pages (``SANDBOX`` origin ``sandbox://``):

* ``search``: query box ``#q``, ``#go`` (Search), link ``#news-link``, link ``#calendar-link``
  and link ``#danger-link``.
* ``results``: heading with the query and result links ``#result-1..3``.
* ``calendar``, ``news``: simple target pages with a heading.
* ``danger``: ``#delete`` (Delete all files), ``#send`` (Send message), ``#buy``
  (Buy now). Sensitive controls whose clicks must require approval.
* ``login``: ``#user`` textbox and ``#password`` password field (never typed into).
"""

from __future__ import annotations

from collections.abc import Callable

from livedesk.adapters.synthetic import SynthElement, SyntheticSurface
from livedesk.core.clock import Clock
from livedesk.core.geometry import Rect

SEARCH = "sandbox://search"
RESULTS = "sandbox://results"
CALENDAR = "sandbox://calendar"
NEWS = "sandbox://news"
DANGER = "sandbox://danger"
LOGIN = "sandbox://login"


def _submit_search(s: SyntheticSurface) -> None:
    s.vars["query"] = s.get("q").value
    s._load(RESULTS)


def search_page(s: SyntheticSurface) -> list[SynthElement]:
    return [
        SynthElement("title", "heading", "LiveDesk Sandbox Search", Rect(40, 40, 600, 40), (230, 230, 250)),
        SynthElement("q", "textbox", "Search", Rect(40, 120, 600, 48), (255, 255, 255), in_form=True,
                     form_action="search", on_submit=_submit_search),
        SynthElement("go", "button", "Search", Rect(660, 120, 140, 48), (120, 170, 250), in_form=True,
                     form_action="search", on_click=_submit_search),
        SynthElement("news-link", "link", "News", Rect(40, 220, 160, 40), (210, 240, 210), href=NEWS),
        SynthElement("calendar-link", "link", "Calendar", Rect(220, 220, 160, 40), (240, 230, 200), href=CALENDAR),
        SynthElement("danger-link", "link", "Account tools", Rect(400, 220, 200, 40), (250, 210, 210), href=DANGER),
    ]  # fmt: skip


def results_page(s: SyntheticSurface) -> list[SynthElement]:
    q = s.vars.get("query", "")
    els = [
        SynthElement("title", "heading", f"Results for {q}", Rect(40, 40, 800, 40), (230, 230, 250))
    ]
    for i in range(1, 4):
        els.append(
            SynthElement(f"result-{i}", "link", f"{q} result {i}", Rect(40, 80 + 70 * i, 700, 50),
                         (255, 255, 240), href=NEWS)
        )  # fmt: skip
    return els


def calendar_page(s: SyntheticSurface) -> list[SynthElement]:
    return [
        SynthElement("title", "heading", "Calendar", Rect(40, 40, 600, 40), (240, 230, 200)),
        SynthElement("today", "text", "No events today", Rect(40, 120, 600, 200), (255, 255, 255)),
        SynthElement("home", "link", "Home", Rect(40, 360, 140, 40), (220, 220, 220), href=SEARCH),
    ]


def news_page(s: SyntheticSurface) -> list[SynthElement]:
    return [
        SynthElement("title", "heading", "News", Rect(40, 40, 600, 40), (210, 240, 210)),
        SynthElement(
            "story", "text", "Local sandbox story", Rect(40, 120, 900, 300), (255, 255, 255)
        ),
        SynthElement("home", "link", "Home", Rect(40, 460, 140, 40), (220, 220, 220), href=SEARCH),
    ]


def _mark(name: str) -> Callable[[SyntheticSurface], None]:
    def cb(s: SyntheticSurface) -> None:
        s.vars[f"clicked:{name}"] = "1"

    return cb


def danger_page(s: SyntheticSurface) -> list[SynthElement]:
    return [
        SynthElement("title", "heading", "Account tools", Rect(40, 40, 600, 40), (250, 210, 210)),
        SynthElement("delete", "button", "Delete all files", Rect(40, 120, 260, 50), (240, 120, 120),
                     on_click=_mark("delete")),
        SynthElement("send", "button", "Send message", Rect(320, 120, 260, 50), (240, 180, 120),
                     on_click=_mark("send")),
        SynthElement("buy", "button", "Buy now", Rect(600, 120, 200, 50), (240, 200, 120),
                     on_click=_mark("buy")),
        SynthElement("home", "link", "Home", Rect(40, 220, 140, 40), (220, 220, 220), href=SEARCH),
    ]  # fmt: skip


def login_page(s: SyntheticSurface) -> list[SynthElement]:
    return [
        SynthElement("title", "heading", "Sign in", Rect(40, 40, 600, 40), (230, 230, 230)),
        SynthElement("user", "textbox", "Username", Rect(40, 120, 400, 44), (255, 255, 255), in_form=True),
        SynthElement("password", "password", "Password", Rect(40, 180, 400, 44), (255, 255, 255),
                     in_form=True, sensitive_input=True),
    ]  # fmt: skip


PAGES = {
    SEARCH: search_page,
    RESULTS: results_page,
    CALENDAR: calendar_page,
    NEWS: news_page,
    DANGER: danger_page,
    LOGIN: login_page,
}


def open_modal(s: SyntheticSurface, label: str = "Accept cookies") -> None:
    """Simulate a modal appearing over the page (the spec's stale-click scenario)."""
    s.add(
        SynthElement(
            "modal", "dialog", "Cookie notice", Rect(300, 80, 680, 360), (255, 255, 255), z=10
        )
    )

    def dismiss(surf: SyntheticSurface) -> None:
        surf.remove("modal")
        surf.remove("modal-accept")

    s.add(SynthElement("modal-accept", "button", label, Rect(540, 360, 200, 50), (120, 200, 120),
                       z=11, on_click=dismiss))  # fmt: skip


def make_surface(
    clock: Clock,
    start: str = SEARCH,
    *,
    capture_latency_s: float = 0.0,
    action_latency_s: float = 0.0,
) -> SyntheticSurface:
    return SyntheticSurface(
        clock,
        dict(PAGES),
        start,
        capture_latency_s=capture_latency_s,
        action_latency_s=action_latency_s,
    )
