"""Computer-action contract: what the executor may do to a surface, and what it can ask.

The executor never trusts what the model *claims* is at a coordinate. Before admitting
a click it asks the surface itself (:meth:`ComputerActionAdapter.element_at`, a real
hit test in the browser) and classifies risk from the real element (role, label,
form membership, input type), not from the model's description.

All coordinates are viewport CSS pixels.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from livedesk.core.frames import SurfaceIdentity
from livedesk.core.geometry import Rect


@dataclass(frozen=True, slots=True)
class ElementInfo:
    element_id: str
    role: str  # button, link, textbox, password, checkbox, heading, dialog, text, generic
    label: str
    bbox: Rect
    enabled: bool = True
    visible: bool = True
    editable: bool = False
    sensitive_input: bool = False  # password / payment fields: never typed into
    href: str | None = None
    in_form: bool = False
    form_action: str | None = None


class ActionFailedError(RuntimeError):
    """The surface could not perform an action (element gone, navigation failed...)."""


class ComputerActionAdapter(Protocol):
    def identity(self) -> SurfaceIdentity: ...

    def viewport(self) -> tuple[int, int]: ...

    async def element_at(self, x: float, y: float) -> ElementInfo | None: ...

    async def query(self, selector: str) -> list[ElementInfo]: ...

    async def focused(self) -> ElementInfo | None: ...

    async def click(self, x: float, y: float) -> None: ...

    async def type_text(self, text: str) -> None: ...

    async def press_key(self, key: str) -> None: ...

    async def scroll(self, dx: int, dy: int) -> None: ...

    async def navigate(self, url: str) -> None: ...
