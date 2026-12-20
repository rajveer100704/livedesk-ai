from __future__ import annotations

import dataclasses

import pytest

from livedesk.core.clock import FakeClock
from livedesk.core.frames import Frame, FrameMeta, FrameSequencer
from tests.support import SURFACE


def _meta(**overrides: int) -> FrameMeta:
    fields: dict[str, int] = {
        "frame_id": 1,
        "capture_started_ns": 100,
        "captured_at_ns": 150,
        "width": 10,
        "height": 10,
    }
    fields.update(overrides)
    return FrameMeta(surface=SURFACE, **fields)


def test_frame_meta_derived_timings() -> None:
    m = _meta()
    assert m.capture_latency_ns == 50
    assert m.age_ns(1_150) == 1_000


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"frame_id": 0}, "frame_id"),
        ({"captured_at_ns": 99}, "precedes"),
        ({"width": 0}, "invalid size"),
        ({"height": -1}, "invalid size"),
    ],
)
def test_frame_meta_validation(overrides: dict[str, int], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _meta(**overrides)


def test_frames_are_immutable() -> None:
    f = Frame(meta=_meta(), image=b"x")
    with pytest.raises(dataclasses.FrozenInstanceError):
        f.image = b"y"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        f.meta.frame_id = 2  # type: ignore[misc]


@pytest.mark.asyncio
async def test_sequencer_assigns_increasing_ids_and_clock_timestamps() -> None:
    clock = FakeClock(start_ns=1_000)
    seq = FrameSequencer(clock)
    assert seq.last_id == 0

    started = seq.begin()
    await clock.advance_ns(7)  # the grab takes 7 ns of fake time
    f1 = seq.make(b"a", capture_started_ns=started, width=4, height=3, surface=SURFACE)
    f2 = seq.make(b"b", capture_started_ns=clock.now_ns(), width=4, height=3, surface=SURFACE)

    assert (f1.frame_id, f2.frame_id) == (1, 2)
    assert f1.meta.capture_started_ns == 1_000
    assert f1.meta.captured_at_ns == 1_007
    assert f1.meta.capture_latency_ns == 7
    assert seq.last_id == 2


def test_sequencer_does_not_burn_ids_on_invalid_frames() -> None:
    seq = FrameSequencer(FakeClock())
    with pytest.raises(ValueError, match="invalid size"):
        seq.make(b"", capture_started_ns=0, width=0, height=1, surface=SURFACE)
    assert seq.last_id == 0
    assert seq.make(b"", capture_started_ns=0, width=1, height=1, surface=SURFACE).frame_id == 1


# -- regressions found in the Phase 1 audit -----------------------------------------


def test_repr_never_contains_image_payload() -> None:
    f = Frame(meta=_meta(), image=b"SECRET-PIXELS" * 100)
    text = repr(f)
    assert "SECRET" not in text
    assert "frame_id=1" in text  # metadata is still visible for debugging


def test_frames_hash_and_compare_by_metadata_not_payload() -> None:
    a = Frame(meta=_meta(), image=bytearray(b"a"))  # unhashable payload
    b = Frame(meta=_meta(), image=bytearray(b"b"))
    assert a == b
    assert hash(a) == hash(b)
    assert Frame(meta=_meta(frame_id=2), image=bytearray()) != a
