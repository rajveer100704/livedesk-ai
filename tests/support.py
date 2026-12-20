"""Shared test helpers (not fixtures, so they can be used inside Hypothesis tests)."""

from __future__ import annotations

import weakref

from livedesk.core.frames import Frame, FrameMeta, SurfaceIdentity

SURFACE = SurfaceIdentity(kind="browser_page", id="page-1", locator="http://sandbox.local/")


class Payload:
    """Stand-in for an image payload. Supports weak references."""

    __slots__ = ("__weakref__", "data", "tag")

    def __init__(self, tag: int, size: int = 0) -> None:
        self.tag = tag
        self.data = bytearray(size)


class PayloadTracker:
    """Creates payloads and reports how many of *its own* payloads are still alive.

    Each test uses its own tracker, so payloads from earlier tests (or earlier
    Hypothesis examples) cannot skew the count.
    """

    def __init__(self) -> None:
        self._live: weakref.WeakSet[Payload] = weakref.WeakSet()
        self.max_alive = 0

    def new(self, tag: int, size: int = 0) -> Payload:
        p = Payload(tag, size)
        self._live.add(p)
        return p

    @property
    def alive(self) -> int:
        return len(self._live)

    def observe(self) -> None:
        """Record the current live count into ``max_alive``."""
        self.max_alive = max(self.max_alive, self.alive)


def make_frame[P](
    frame_id: int, image: P, *, captured_at_ns: int = 0, started_ns: int | None = None
) -> Frame[P]:
    return Frame(
        meta=FrameMeta(
            frame_id=frame_id,
            capture_started_ns=captured_at_ns if started_ns is None else started_ns,
            captured_at_ns=captured_at_ns,
            width=1280,
            height=720,
            surface=SURFACE,
        ),
        image=image,
    )
