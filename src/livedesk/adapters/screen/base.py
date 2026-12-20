"""Screen capture contract."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from PIL import Image

from livedesk.adapters.computer import ElementInfo
from livedesk.core.frames import SurfaceIdentity


@dataclass(frozen=True, slots=True)
class Capture:
    """One grabbed screen image. ``device_scale`` = image px per viewport CSS px."""

    image: Image.Image = field(repr=False, compare=False)
    surface: SurfaceIdentity
    device_scale: float = 1.0
    # Interactive elements visible at capture time (accessibility-tree style), if the
    # surface can report them. Sent to the model with the screenshot; never trusted
    # for safety (the executor re-queries the live surface).
    elements: tuple[ElementInfo, ...] | None = None


class CaptureError(RuntimeError):
    """The capture device failed; the observe loop counts and reports it."""


class ScreenCaptureAdapter(Protocol):
    async def capture(self) -> Capture: ...

    async def close(self) -> None: ...
