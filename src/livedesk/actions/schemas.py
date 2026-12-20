"""Action schemas (D-009).

Two layers, kept separate on purpose:

* :data:`ModelAction`: **what the model may say**. A strict Pydantic discriminated
  union (``extra="forbid"``, bounded lengths and coordinates). One JSON object per
  NDJSON line. Anything else is a parse error, never an action.
* :class:`ActionProposal`: **what the runtime knows about it**: which intent version,
  frame, surface and target region it was planned against, which request produced
  it, and when. The model never supplies these fields, so it cannot forge freshness
  metadata.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from livedesk.core.frames import SurfaceIdentity
from livedesk.perception.fingerprint import RegionFingerprint

MAX_TEXT = 500
MAX_COORD = 10_000
ALLOWED_KEYS = frozenset(
    {"Enter", "Tab", "Escape", "Backspace", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
     "PageUp", "PageDown", "Home", "End"}
)  # fmt: skip
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    reason: str = Field(default="", max_length=200, description="Short rationale, for the log")


class Click(_Base):
    kind: Literal["click"]
    x: float = Field(ge=0, le=MAX_COORD, description="Viewport CSS px")
    y: float = Field(ge=0, le=MAX_COORD, description="Viewport CSS px")
    target: str = Field(
        default="", max_length=120, description="Label of the element you intend to click"
    )


class TypeText(_Base):
    kind: Literal["type_text"]
    text: str = Field(min_length=1, max_length=MAX_TEXT)

    @field_validator("text")
    @classmethod
    def _no_control_chars(cls, v: str) -> str:
        if _CONTROL.search(v):
            raise ValueError("control characters are not allowed in typed text")
        return v


class PressKey(_Base):
    kind: Literal["press_key"]
    key: str

    @field_validator("key")
    @classmethod
    def _allowed(cls, v: str) -> str:
        if v not in ALLOWED_KEYS:
            raise ValueError(f"key {v!r} not allowed (allowed: {sorted(ALLOWED_KEYS)})")
        return v


class Scroll(_Base):
    kind: Literal["scroll"]
    dy: int = Field(ge=-5000, le=5000)


class Navigate(_Base):
    kind: Literal["navigate"]
    url: str = Field(min_length=1, max_length=500)


class Wait(_Base):
    kind: Literal["wait"]
    seconds: float = Field(gt=0, le=5)


class Done(_Base):
    kind: Literal["done"]
    summary: str = Field(default="", max_length=300)


ModelAction = Annotated[
    Click | TypeText | PressKey | Scroll | Navigate | Wait | Done,
    Field(discriminator="kind"),
]
MODEL_ACTION: TypeAdapter[ModelAction] = TypeAdapter(ModelAction)

# Actions that touch the surface, and those that do not.
ACTUATING = frozenset({"click", "type_text", "press_key", "scroll", "navigate"})


def describe(action: ModelAction) -> str:
    """Compact, log-safe description. Typed text is truncated (it may be personal)."""
    match action:
        case Click(x=x, y=y, target=t):
            return f"click({x:.0f},{y:.0f}{', ' + repr(t) if t else ''})"
        case TypeText(text=t):
            return f"type({t[:24]!r}{'…' if len(t) > 24 else ''})"
        case PressKey(key=k):
            return f"key({k})"
        case Scroll(dy=dy):
            return f"scroll({dy})"
        case Navigate(url=u):
            return f"navigate({u})"
        case Wait(seconds=s):
            return f"wait({s}s)"
        case Done():
            return "done"
    raise AssertionError(action)


def spoken_description(action: ModelAction) -> str:
    """What the approval prompt says aloud (D-035): no coordinates, and never typed
    text, which may be personal (a speaker is heard by everyone in the room)."""
    match action:
        case Click(target=t):
            return f"click {t}" if t else "click on the screen"
        case TypeText():
            return "type text"
        case PressKey(key=k):
            return f"press {k}"
        case Scroll():
            return "scroll"
        case Navigate(url=u):
            return f"open {urlsplit(u).hostname or 'a page'}"
        case Wait():
            return "wait"
        case Done():
            return "finish"
    raise AssertionError(action)


@dataclass(frozen=True, slots=True)
class ActionProposal:
    action_id: str
    action: ModelAction
    intent_version: int
    request_id: str
    index: int  # position within the model response
    source_frame_id: int
    source_captured_at_ns: int
    surface: SurfaceIdentity
    proposed_at_ns: int
    # Tiles under the click target in the source frame (clicks only).
    region: RegionFingerprint | None = field(default=None, repr=False)
    # The element the source frame showed at the target, if the surface reported one.
    expected_label: str | None = None

    @property
    def kind(self) -> str:
        return self.action.kind

    def spoken(self) -> str:
        return spoken_description(self.action)

    def describe(self) -> str:
        return describe(self.action)
