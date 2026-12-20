from __future__ import annotations

import os
import threading

import pytest

from livedesk.adapters.screen.base import CaptureError
from livedesk.adapters.screen.desktop import DesktopCapture


class FakeGrabber:
    def __init__(self) -> None:
        self.threads: set[int] = set()
        self.closed = False

    def grab(self) -> tuple[int, int, bytes]:
        self.threads.add(threading.get_ident())
        # 2x1 BGRA: pure blue then pure red
        return 2, 1, bytes([255, 0, 0, 255, 0, 0, 255, 255])

    def close(self) -> None:
        self.threads.add(threading.get_ident())
        self.closed = True


@pytest.mark.asyncio
async def test_grabs_on_one_dedicated_thread_and_converts_bgra() -> None:
    g = FakeGrabber()
    cap = DesktopCapture(grabber_factory=lambda: g)
    shots = [await cap.capture() for _ in range(5)]
    assert shots[0].image.mode == "RGB"
    assert shots[0].image.getpixel((0, 0)) == (0, 0, 255)
    assert shots[0].image.getpixel((1, 0)) == (255, 0, 0)
    assert shots[0].surface.kind == "desktop"
    await cap.close()
    assert g.closed and len(g.threads) == 1  # created, used and closed on the same thread
    assert threading.get_ident() not in g.threads
    with pytest.raises(CaptureError, match="closed"):
        await cap.capture()
    await cap.close()  # idempotent


@pytest.mark.asyncio
async def test_factory_errors_surface_as_capture_errors() -> None:
    def broken() -> FakeGrabber:
        raise CaptureError("cannot open display for capture: no display")

    cap = DesktopCapture(grabber_factory=broken)
    with pytest.raises(CaptureError, match="cannot open display"):
        await cap.capture()
    await cap.close()


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="needs an X display (real hardware)")
@pytest.mark.asyncio
async def test_real_display_capture() -> None:
    pytest.importorskip("mss", reason="optional 'desktop' extra not installed")
    cap = DesktopCapture()
    try:
        shot = await cap.capture()
    finally:
        await cap.close()
    w, h = shot.image.size
    assert w >= 320 and h >= 200
