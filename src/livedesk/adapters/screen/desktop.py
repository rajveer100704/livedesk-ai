"""Real desktop capture through ``mss``, optional extra ``desktop`` (D-023).

* Capture runs on **one dedicated worker thread**: an X11 ``mss`` handle must be used
  from the thread that created it, and a single thread also serialises grabs.
* The grab returns BGRA; it is converted to an RGB Pillow image off the event loop.
* ``grabber_factory`` is injectable so the thread/conversion logic is testable without
  a display. The default factory imports ``mss`` lazily and raises
  :class:`CaptureError` with an actionable message if it is unavailable.

Measured on the development machine (WSLg display, 1920x1080, 30 grabs): p50 3.6 ms,
p90 12.3 ms. See ``docs/BENCHMARKS.md``.

This adapter observes only. Desktop **actions** are intentionally not implemented
(D-026): the spec's safe default is a sandboxed browser.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

from PIL import Image

from livedesk.adapters.screen.base import Capture, CaptureError
from livedesk.core.frames import SurfaceIdentity


class Grabber(Protocol):
    def grab(self) -> tuple[int, int, bytes]:
        """``(width, height, bgra_bytes)`` of the monitor."""
        ...

    def close(self) -> None: ...


class _MssGrabber:
    def __init__(self, monitor: int) -> None:
        try:
            import mss  # type: ignore[import-not-found,unused-ignore]
        except ImportError as exc:
            raise CaptureError(
                "desktop capture needs the optional 'desktop' extra: uv sync --extra desktop"
            ) from exc
        factory: Any = getattr(mss, "MSS", None) or mss.mss
        try:
            self._sct = factory()
            self._mon = self._sct.monitors[monitor]
        except Exception as exc:  # no display, bad monitor index
            raise CaptureError(f"cannot open display for capture: {exc}") from exc

    def grab(self) -> tuple[int, int, bytes]:
        shot = self._sct.grab(self._mon)
        return shot.width, shot.height, bytes(shot.bgra)

    def close(self) -> None:
        self._sct.close()


class DesktopCapture:
    def __init__(
        self,
        *,
        monitor: int = 1,
        grabber_factory: Callable[[], Grabber] | None = None,
    ) -> None:
        self._factory: Callable[[], Grabber] = grabber_factory or (lambda: _MssGrabber(monitor))
        self._monitor = monitor
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="livedesk-capture")
        self._grabber: Grabber | None = None
        self._closed = False

    def _grab_rgb(self) -> Image.Image:  # capture thread only
        if self._grabber is None:
            self._grabber = self._factory()
        w, h, bgra = self._grabber.grab()
        return Image.frombuffer("RGB", (w, h), bgra, "raw", "BGRX", 0, 1).copy()

    async def capture(self) -> Capture:
        if self._closed:
            raise CaptureError("desktop capture closed")
        loop = asyncio.get_running_loop()
        image = await loop.run_in_executor(self._pool, self._grab_rgb)
        return Capture(
            image,
            SurfaceIdentity("desktop", f"monitor-{self._monitor}", f"monitor {self._monitor}"),
            1.0,
        )

    def _close_grabber(self) -> None:  # capture thread only
        if self._grabber is not None:
            self._grabber.close()
            self._grabber = None

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._pool, self._close_grabber)
        self._pool.shutdown(wait=False)
