"""Frame metadata and frame-id allocation.

A :class:`Frame` is an immutable pair of :class:`FrameMeta` (small, cheap to copy,
safe to log) and an opaque ``image`` payload (large, never logged or persisted by
default; see spec section 7). The payload type is generic so capture adapters can use
whatever representation they produce (PIL image, NumPy array, encoded bytes).

Frame metadata uses frozen slotted dataclasses rather than Pydantic models. Frames
are created at up to ~30 FPS on the hot path, and the metadata is produced by our own
code, not parsed from untrusted input. Pydantic is kept for model/action schemas
(D-019).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from livedesk.core.clock import Clock


@dataclass(frozen=True, slots=True)
class SurfaceIdentity:
    """Identifies the UI surface a frame was captured from.

    ``kind`` is e.g. ``"browser_page"`` or ``"window"``. ``id`` is adapter-specific and
    stable for the lifetime of the surface (page target id, window handle).
    ``locator`` is the human-meaningful address (URL, window title).
    Freshness validation (Phase 4) rejects actions whose surface identity changed.
    """

    kind: str
    id: str
    locator: str = ""


@dataclass(frozen=True, slots=True)
class FrameMeta:
    """Metadata for one captured frame. All timestamps are monotonic ns."""

    frame_id: int
    capture_started_ns: int
    captured_at_ns: int
    width: int
    height: int
    surface: SurfaceIdentity

    def __post_init__(self) -> None:
        if self.frame_id < 1:
            raise ValueError(f"frame_id must be >= 1, got {self.frame_id}")
        if self.captured_at_ns < self.capture_started_ns:
            raise ValueError(f"frame {self.frame_id}: captured_at_ns precedes capture_started_ns")
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"frame {self.frame_id}: invalid size {self.width}x{self.height}")

    @property
    def capture_latency_ns(self) -> int:
        """Time the capture itself took (start of grab -> frame available)."""
        return self.captured_at_ns - self.capture_started_ns

    def age_ns(self, now_ns: int) -> int:
        """How old the frame is at monotonic time ``now_ns``."""
        return now_ns - self.captured_at_ns


@dataclass(frozen=True, slots=True, weakref_slot=True)
class Frame[P]:
    """Frame: immutable metadata plus an opaque image payload of type ``P``.

    The payload is excluded from ``repr``, equality and hashing. Logging a frame
    never dumps pixels (spec section 7), and comparing or hashing never touches
    large or unhashable arrays. Frames are identified by ``meta.frame_id``.
    Immutability is shallow: the dataclass cannot be rebound, but a mutable payload
    (e.g. ``bytearray``) must not be mutated after capture.
    """

    meta: FrameMeta
    image: P = field(repr=False, compare=False)

    @property
    def frame_id(self) -> int:
        return self.meta.frame_id


class FrameSequencer:
    """Allocates strictly increasing frame ids and stamps capture timestamps.

    One sequencer per observation source. Ids start at 1, so ``0`` can mean "no frame
    yet" in consumers.
    """

    __slots__ = ("_clock", "_last_id")

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._last_id = 0

    @property
    def last_id(self) -> int:
        return self._last_id

    def begin(self) -> int:
        """Call immediately before a grab. Returns ``capture_started_ns``."""
        return self._clock.now_ns()

    def make[P](
        self,
        image: P,
        *,
        capture_started_ns: int,
        width: int,
        height: int,
        surface: SurfaceIdentity,
        captured_at_ns: int | None = None,
    ) -> Frame[P]:
        """Wrap a grabbed image, stamping the next frame id.

        ``captured_at_ns`` is when the grab returned; it defaults to now. Pass it when
        post-processing such as fingerprinting runs between the grab and this call."""
        captured_at = self._clock.now_ns() if captured_at_ns is None else captured_at_ns
        meta = FrameMeta(
            frame_id=self._last_id + 1,
            capture_started_ns=capture_started_ns,
            captured_at_ns=captured_at,
            width=width,
            height=height,
            surface=surface,
        )
        self._last_id = meta.frame_id  # only after validation succeeded
        return Frame(meta=meta, image=image)
