"""OBSERVE loop: capture → stamp → fingerprint → change detection → latest-frame buffer.

* Frames get strictly increasing ids and monotonic timestamps (``FrameSequencer``).
* Each frame is fingerprinted (tiled dHash + mean). With ``offload=True`` this runs in a
  worker thread so the event loop is never blocked. Tests use ``offload=False`` for
  determinism.
* The frame is offered to the capacity-one :class:`LatestFrameBuffer`. A 30 FPS source
  never builds a backlog: unconsumed frames are replaced and counted as dropped.
* **Change detection:** comparing with the previous frame yields a change score and a
  set of changed tiles. A material change updates ``ScreenState.last_change_frame_id``
  and publishes ``screen.changed``.
* **Adaptive interval:** capture at ``min_interval_s`` after a change or a ``poke()``
  (e.g. right after an action), and back off exponentially up to ``max_interval_s``
  while the screen is stable.
* **Faults:** a capture that raises or exceeds ``capture_timeout_s`` counts as an error
  and publishes ``capture.fault``. More than ``max_consecutive_errors`` in a row raises
  :class:`CaptureFailedError`, which reaches the coordinator's restart policy.
* **Freeze detection:** ``poke(expect_change=True)`` records that the screen should
  change (an action was executed). If no material change is seen within
  ``freeze_timeout_s``, ``capture.fault`` with ``reason="frozen"`` is published.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field, replace

from PIL import Image

from livedesk.adapters.computer import ElementInfo
from livedesk.adapters.screen.base import ScreenCaptureAdapter
from livedesk.core.buffers import LatestFrameBuffer
from livedesk.core.cells import Writer
from livedesk.core.clock import Clock, seconds_to_ns
from livedesk.core.events import EventBus, EventKind
from livedesk.core.frames import FrameSequencer
from livedesk.core.metrics import MetricsRegistry, Stage
from livedesk.core.state import ScreenState
from livedesk.core.timeouts import with_timeout
from livedesk.perception.fingerprint import ScreenFingerprint, changed_tiles, fingerprint

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Observation:
    """Frame payload: the image plus its fingerprint. Never logged (Frame repr hides it)."""

    image: Image.Image = field(repr=False)
    fingerprint: ScreenFingerprint = field(repr=False)
    device_scale: float = 1.0
    change_score: float = 0.0
    elements: tuple[ElementInfo, ...] | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ObserveConfig:
    min_interval_s: float = 1 / 30
    max_interval_s: float = 0.5
    stable_frames_before_backoff: int = 5
    capture_timeout_s: float = 2.0
    max_consecutive_errors: int = 5
    error_backoff_s: float = 0.2
    freeze_timeout_s: float = 2.0
    grid: int = 16
    offload: bool = True


class CaptureFailedError(RuntimeError):
    pass


class ObserveLoop:
    name = "observe"

    def __init__(
        self,
        clock: Clock,
        adapter: ScreenCaptureAdapter,
        buffer: LatestFrameBuffer[Observation],
        screen: Writer[ScreenState],
        bus: EventBus,
        metrics: MetricsRegistry,
        config: ObserveConfig | None = None,
    ) -> None:
        self._clock = clock
        self._adapter = adapter
        self._buffer = buffer
        self._screen = screen
        self._bus = bus
        self._metrics = metrics
        self._cfg = config or ObserveConfig()
        self._seq = FrameSequencer(clock)
        self._prev: ScreenFingerprint | None = None
        self._interval = self._cfg.min_interval_s
        self._stable = 0
        self._wake = asyncio.Event()
        self._expect_change_until: int | None = None

    def poke(self, *, expect_change: bool = False) -> None:
        """Capture again immediately (and expect a visible change, if asked)."""
        self._interval = self._cfg.min_interval_s
        self._stable = 0
        if expect_change:
            self._expect_change_until = self._clock.now_ns() + seconds_to_ns(
                self._cfg.freeze_timeout_s
            )
        self._wake.set()

    async def run(self) -> None:
        self._screen.update(lambda s: replace(s, capture_active=True))
        try:
            while True:
                ok = await self._capture_once()
                await self._pause(self._interval if ok else self._cfg.error_backoff_s)
        finally:
            self._screen.update(lambda s: replace(s, capture_active=False))

    async def _pause(self, seconds: float) -> None:
        self._wake.clear()
        with contextlib.suppress(TimeoutError):
            await with_timeout(self._clock, self._wake.wait(), seconds)

    async def _capture_once(self) -> bool:
        cfg = self._cfg
        started = self._seq.begin()
        try:
            cap = await with_timeout(self._clock, self._adapter.capture(), cfg.capture_timeout_s)
            grabbed = self._clock.now_ns()  # before fingerprinting (C15)
            fp = (
                await asyncio.to_thread(fingerprint, cap.image, cfg.grid)
                if cfg.offload
                else fingerprint(cap.image, cfg.grid)
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            st = self._screen.update(
                lambda s: replace(
                    s,
                    capture_errors=s.capture_errors + 1,
                    consecutive_errors=s.consecutive_errors + 1,
                )
            )
            self._metrics.counter("observe.capture.errors").inc()
            self._bus.publish(
                EventKind.CAPTURE_FAULT,
                reason="timeout" if isinstance(exc, TimeoutError) else "error",
                error=repr(exc),
                consecutive=st.consecutive_errors,
            )
            log.warning("screen capture failed (%d in a row): %r", st.consecutive_errors, exc)
            if st.consecutive_errors > cfg.max_consecutive_errors:
                self._screen.update(lambda s: replace(s, faulted=True))
                raise CaptureFailedError(
                    f"{st.consecutive_errors} consecutive capture failures; last: {exc!r}"
                ) from exc
            return False

        w, h = cap.image.size
        changed = (
            changed_tiles(self._prev, fp)
            if self._prev is not None
            else frozenset(range(fp.grid**2))
        )
        score = len(changed) / (fp.grid * fp.grid)
        frame = self._seq.make(
            Observation(cap.image, fp, cap.device_scale, score, cap.elements),
            capture_started_ns=started,
            width=w,
            height=h,
            surface=cap.surface,
            captured_at_ns=grabbed,
        )
        self._metrics.latency(Stage.OBSERVE_CAPTURE).record_ns(frame.meta.capture_latency_ns)
        self._buffer.put(frame)
        self._bus.publish(
            EventKind.FRAME_CAPTURED,
            frame_id=frame.frame_id,
            capture_ms=round(frame.meta.capture_latency_ns / 1e6, 3),
            change=round(score, 4),
        )
        now = self._clock.now_ns()
        if changed:
            self._interval = cfg.min_interval_s
            self._stable = 0
            self._expect_change_until = None
            self._bus.publish(
                EventKind.SCREEN_CHANGED,
                frame_id=frame.frame_id,
                score=round(score, 4),
                tiles=len(changed),
                surface=cap.surface.locator,
            )
        else:
            self._stable += 1
            if self._stable >= cfg.stable_frames_before_backoff:
                self._interval = min(cfg.max_interval_s, self._interval * 2)
            if self._expect_change_until is not None and now >= self._expect_change_until:
                self._expect_change_until = None
                self._bus.publish(EventKind.CAPTURE_FAULT, reason="frozen", frame_id=frame.frame_id)
        self._prev = fp
        stats = self._buffer.stats
        self._screen.update(
            lambda s: replace(
                s,
                last_frame_id=frame.frame_id,
                last_captured_at_ns=frame.meta.captured_at_ns,
                last_change_frame_id=frame.frame_id if changed else s.last_change_frame_id,
                last_change_score=score,
                frames_captured=stats.received,
                consecutive_errors=0,
                surface_locator=cap.surface.locator,
                interval_s=self._interval,
            )
        )
        return True
