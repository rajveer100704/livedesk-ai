"""Deterministic synthetic surface: screen capture + computer actions, no browser.

``SyntheticSurface`` renders a scene of :class:`SynthElement` boxes (with their labels and
values drawn as text) into a Pillow image. It implements both
:class:`~livedesk.adapters.screen.base.ScreenCaptureAdapter` and
:class:`~livedesk.adapters.computer.ComputerActionAdapter`, so every pipeline can be
tested end to end, offline and deterministically, through the **same contracts** the
Playwright adapter implements.

Scenes come from a page registry (``url -> builder``). Tests and scenarios can mutate
the scene at any time (open a modal, move a button) to create stale-UI conditions.
Selectors: ``#id`` and ``text=Label`` (the same forms the Playwright adapter accepts).
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from PIL import Image, ImageDraw

from livedesk.adapters.computer import ActionFailedError, ElementInfo
from livedesk.adapters.screen.base import Capture, CaptureError
from livedesk.core.clock import Clock
from livedesk.core.frames import SurfaceIdentity
from livedesk.core.geometry import Rect

Color = tuple[int, int, int]


@dataclass
class SynthElement:
    id: str
    role: str
    label: str
    bbox: Rect
    color: Color = (200, 200, 200)
    z: int = 0
    enabled: bool = True
    visible: bool = True
    value: str = ""
    href: str | None = None
    in_form: bool = False
    form_action: str | None = None
    sensitive_input: bool = False
    on_click: Callable[[SyntheticSurface], None] | None = field(default=None, repr=False)
    on_submit: Callable[[SyntheticSurface], None] | None = field(default=None, repr=False)

    @property
    def editable(self) -> bool:
        return self.role in ("textbox", "password")

    def info(self, scroll_y: int) -> ElementInfo:
        return ElementInfo(
            element_id=self.id,
            role=self.role,
            label=self.label,
            bbox=replace(self.bbox, y=self.bbox.y - scroll_y),
            enabled=self.enabled,
            visible=self.visible,
            editable=self.editable,
            sensitive_input=self.sensitive_input or self.role == "password",
            href=self.href,
            in_form=self.in_form,
            form_action=self.form_action,
        )


PageBuilder = Callable[["SyntheticSurface"], list[SynthElement]]


@dataclass(frozen=True, slots=True)
class ActionRecord:
    kind: str
    target: str | None
    detail: str
    t_ns: int
    target_label: str | None = None  # label of the element actually hit (clicks)


class SyntheticSurface:
    def __init__(
        self,
        clock: Clock,
        pages: dict[str, PageBuilder],
        start_url: str,
        *,
        size: tuple[int, int] = (1280, 720),
        surface_id: str = "synthetic-1",
        capture_latency_s: float = 0.0,
        action_latency_s: float = 0.0,
    ) -> None:
        self._clock = clock
        self._pages = pages
        self.size = size
        self._surface_id = surface_id
        self.capture_latency_s = capture_latency_s
        self.action_latency_s = action_latency_s
        self.url = ""
        self.elements: list[SynthElement] = []
        self.focus_id: str | None = None
        self.scroll_y = 0
        self.history: list[ActionRecord] = []
        self.vars: dict[str, str] = {}  # page state shared across navigations
        self.capture_count = 0
        self.fail_next_capture: Exception | None = None
        self.closed = False
        self._nav_seq = itertools.count(1)
        self._nav_id = 0
        self._load(start_url)

    # -- scene control ---------------------------------------------------------------

    def _load(self, url: str) -> None:
        if url not in self._pages:
            raise ActionFailedError(f"unknown synthetic page {url!r}")
        self.url = url
        self._nav_id = next(self._nav_seq)
        self.focus_id = None
        self.scroll_y = 0
        self.elements = self._pages[url](self)

    def add(self, el: SynthElement) -> None:
        self.elements.append(el)

    def remove(self, element_id: str) -> None:
        self.elements = [e for e in self.elements if e.id != element_id]

    def get(self, element_id: str) -> SynthElement:
        for e in self.elements:
            if e.id == element_id:
                return e
        raise KeyError(element_id)

    # -- ScreenCaptureAdapter --------------------------------------------------------

    def identity(self) -> SurfaceIdentity:
        # The navigation id changes on every page load: a stale proposal made on the
        # previous page can never match the new surface identity.
        return SurfaceIdentity("synthetic_page", f"{self._surface_id}/nav{self._nav_id}", self.url)

    def viewport(self) -> tuple[int, int]:
        return self.size

    def render(self) -> Image.Image:
        img = Image.new("RGB", self.size, (245, 245, 245))
        draw = ImageDraw.Draw(img)
        draw.text((8, 4), self.url, fill=(60, 60, 60))
        for e in sorted(self.elements, key=lambda e: e.z):
            if not e.visible:
                continue
            b = replace(e.bbox, y=e.bbox.y - self.scroll_y)
            fill = e.color if e.enabled else (150, 150, 150)
            outline = (0, 90, 200) if e.id == self.focus_id else (40, 40, 40)
            draw.rectangle(
                (b.x, b.y, b.right - 1, b.bottom - 1), fill=fill, outline=outline, width=2
            )
            text = e.value if e.editable and e.value else e.label
            if e.role == "password" and e.value:
                text = "•" * len(e.value)
            draw.text((b.x + 6, b.y + 6), text, fill=(0, 0, 0))
        return img

    async def capture(self) -> Capture:
        if self.closed:
            raise CaptureError("surface closed")
        await self._clock.sleep(self.capture_latency_s)
        if self.fail_next_capture is not None:
            exc, self.fail_next_capture = self.fail_next_capture, None
            raise exc
        self.capture_count += 1
        return Capture(self.render(), self.identity(), 1.0, self.snapshot_elements())

    def snapshot_elements(self) -> tuple[ElementInfo, ...]:
        """Visible elements in paint order (topmost last), viewport coordinates."""
        w, h = self.size
        out = []
        for e in sorted(self.elements, key=lambda e: e.z):
            info = e.info(self.scroll_y)
            if e.visible and info.bbox.bottom > 0 and info.bbox.y < h and info.bbox.x < w:
                out.append(info)
        return tuple(out)

    async def close(self) -> None:
        self.closed = True

    # -- ComputerActionAdapter -------------------------------------------------------

    def _visible_top_down(self) -> list[SynthElement]:
        return sorted((e for e in self.elements if e.visible), key=lambda e: -e.z)

    def _hit(self, x: float, y: float) -> SynthElement | None:
        doc_y = y + self.scroll_y
        for e in self._visible_top_down():
            if e.bbox.contains(x, doc_y):
                return e
        return None

    async def element_at(self, x: float, y: float) -> ElementInfo | None:
        e = self._hit(x, y)
        return e.info(self.scroll_y) if e else None

    async def query(self, selector: str) -> list[ElementInfo]:
        if selector.startswith("#"):
            found = [e for e in self.elements if e.id == selector[1:] and e.visible]
        elif selector.startswith("text="):
            label = selector[5:].strip("'\"")
            found = [e for e in self.elements if e.label == label and e.visible]
        else:
            raise ValueError(f"unsupported selector {selector!r} (use #id or text=Label)")
        return [e.info(self.scroll_y) for e in found]

    async def focused(self) -> ElementInfo | None:
        if self.focus_id is None:
            return None
        try:
            return self.get(self.focus_id).info(self.scroll_y)
        except KeyError:
            return None

    async def _act(
        self, kind: str, target: str | None, detail: str, label: str | None = None
    ) -> None:
        if self.closed:
            raise ActionFailedError("surface closed")
        await self._clock.sleep(self.action_latency_s)
        self.history.append(ActionRecord(kind, target, detail, self._clock.now_ns(), label))

    async def click(self, x: float, y: float) -> None:
        e = self._hit(x, y)
        await self._act("click", e.id if e else None, f"{x:.0f},{y:.0f}", e.label if e else None)
        if e is None or not e.enabled:
            return
        if e.editable:
            self.focus_id = e.id
        else:
            self.focus_id = None
        if e.href:
            self._load(e.href)
        elif e.on_click:
            e.on_click(self)

    async def type_text(self, text: str) -> None:
        await self._act("type", self.focus_id, text)
        if self.focus_id is None:
            raise ActionFailedError("no focused element to type into")
        self.get(self.focus_id).value += text

    async def press_key(self, key: str) -> None:
        await self._act("key", self.focus_id, key)
        if key == "Enter" and self.focus_id is not None:
            el = self.get(self.focus_id)
            if el.on_submit:
                el.on_submit(self)
        elif key == "Backspace" and self.focus_id is not None:
            el = self.get(self.focus_id)
            el.value = el.value[:-1]

    async def scroll(self, dx: int, dy: int) -> None:
        await self._act("scroll", None, f"{dx},{dy}")
        self.scroll_y = max(0, self.scroll_y + dy)

    async def navigate(self, url: str) -> None:
        await self._act("navigate", None, url)
        self._load(url)
