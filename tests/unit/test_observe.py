from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from livedesk.adapters.screen.base import Capture
from livedesk.core.buffers import LatestFrameBuffer
from livedesk.core.cells import StateCell
from livedesk.core.clock import Clock, FakeClock, MonotonicClock
from livedesk.core.events import EventBus, EventKind
from livedesk.core.metrics import MetricsRegistry, Stage
from livedesk.core.state import ScreenState
from livedesk.pipelines.observe import CaptureFailedError, Observation, ObserveConfig, ObserveLoop
from livedesk.sandbox import site


@dataclass
class Rig:
    clock: Clock
    cfg: ObserveConfig
    capture_latency_s: float = 0.0

    def __post_init__(self) -> None:
        self.bus = EventBus(self.clock)
        self.metrics = MetricsRegistry(self.clock)
        self.buffer: LatestFrameBuffer[Observation] = LatestFrameBuffer(self.metrics)
        self.cell = StateCell("screen", ScreenState())
        self.surface = site.make_surface(self.clock, capture_latency_s=self.capture_latency_s)
        self.loop = ObserveLoop(
            self.clock, self.surface, self.buffer, self.cell.claim_writer("observe"),
            self.bus, self.metrics, self.cfg,
        )  # fmt: skip


def cfg(**kw: object) -> ObserveConfig:
    base: dict[str, object] = {
        "min_interval_s": 0.1, "max_interval_s": 0.8, "stable_frames_before_backoff": 2,
        "offload": False, "capture_timeout_s": 0.5, "freeze_timeout_s": 1.0,
        "max_consecutive_errors": 2, "error_backoff_s": 0.1,
    }  # fmt: skip
    base.update(kw)
    return ObserveConfig(**base)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_captures_stamps_and_backs_off_when_stable() -> None:
    r = Rig(FakeClock(), cfg())
    task = asyncio.create_task(r.loop.run())
    await r.clock.advance(0.0)  # type: ignore[attr-defined]
    st = r.cell.get()
    assert st.capture_active and st.last_frame_id == 1 and st.last_change_frame_id == 1
    await r.clock.advance(3.0)  # type: ignore[attr-defined]
    st = r.cell.get()
    # 0.1, 0.1, then 0.2, 0.4, 0.8, 0.8 ... -> far fewer than 30 frames in 3 s
    assert 6 <= st.frames_captured <= 9
    assert st.interval_s == 0.8
    assert st.last_change_frame_id == 1  # nothing changed after the first frame
    ids = [e.frame_id for e in r.bus.events(EventKind.FRAME_CAPTURED)]
    assert ids == list(range(1, len(ids) + 1))
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not r.cell.get().capture_active


@pytest.mark.asyncio
async def test_change_detected_and_interval_reset_then_poke_wakes_immediately() -> None:
    r = Rig(FakeClock(), cfg())
    task = asyncio.create_task(r.loop.run())
    await r.clock.advance(3.0)  # type: ignore[attr-defined]
    site.open_modal(r.surface)
    before = r.cell.get().last_frame_id
    r.loop.poke()  # e.g. right after an action
    await r.clock.advance(0.0)  # type: ignore[attr-defined]  # no time passes
    st = r.cell.get()
    assert st.last_frame_id == before + 1  # captured immediately on poke
    assert st.last_change_frame_id == st.last_frame_id
    assert st.interval_s == 0.1
    ev = r.bus.first(EventKind.SCREEN_CHANGED, frame_id=st.last_frame_id)
    assert ev is not None and float(ev.data["score"]) > 0  # type: ignore[arg-type]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_latest_frame_preferred_under_slow_consumer() -> None:
    r = Rig(FakeClock(), cfg(min_interval_s=1 / 30, max_interval_s=1 / 30))
    task = asyncio.create_task(r.loop.run())
    await r.clock.advance(2.0)  # type: ignore[attr-defined]
    frame = r.buffer.get_nowait()
    assert frame is not None and frame.frame_id == r.cell.get().last_frame_id
    s = r.buffer.stats
    assert s.received >= 60 and s.dropped == s.received - 1 and s.balanced
    assert r.metrics.latency(Stage.OBSERVE_CAPTURE).count == s.received
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_capture_errors_recover_then_streak_is_fatal() -> None:
    r = Rig(FakeClock(), cfg())
    task = asyncio.create_task(r.loop.run())
    await r.clock.advance(0.0)  # type: ignore[attr-defined]
    r.surface.fail_next_capture = OSError("transient")
    await r.clock.advance(0.2)  # type: ignore[attr-defined]
    assert r.bus.first(EventKind.CAPTURE_FAULT, reason="error") is not None
    await r.clock.advance(0.3)  # type: ignore[attr-defined]
    assert r.cell.get().consecutive_errors == 0 and not task.done()  # recovered

    async def always_fail() -> Capture:
        raise OSError("display lost")

    r.surface.capture = always_fail  # type: ignore[method-assign]
    await r.clock.advance(1.0)  # type: ignore[attr-defined]
    assert task.done()
    with pytest.raises(CaptureFailedError, match="3 consecutive"):
        task.result()
    assert r.cell.get().faulted


@pytest.mark.asyncio
async def test_capture_timeout_is_a_fault_not_a_hang() -> None:
    r = Rig(FakeClock(), cfg(capture_timeout_s=0.5), capture_latency_s=5.0)
    task = asyncio.create_task(r.loop.run())
    await r.clock.advance(0.5)  # type: ignore[attr-defined]
    ev = r.bus.first(EventKind.CAPTURE_FAULT)
    assert ev is not None and ev.data["reason"] == "timeout"
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_freeze_detected_when_expected_change_never_comes() -> None:
    r = Rig(FakeClock(), cfg())
    task = asyncio.create_task(r.loop.run())
    await r.clock.advance(1.0)  # type: ignore[attr-defined]
    r.loop.poke(expect_change=True)  # an action ran, but the screen will not change
    await r.clock.advance(1.5)  # type: ignore[attr-defined]
    assert r.bus.first(EventKind.CAPTURE_FAULT, reason="frozen") is not None
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_offloaded_fingerprinting_with_real_clock() -> None:
    r = Rig(MonotonicClock(), cfg(offload=True, min_interval_s=0.01, max_interval_s=0.01))
    task = asyncio.create_task(r.loop.run())
    await asyncio.sleep(0.3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert r.cell.get().frames_captured >= 3
