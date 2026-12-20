"""Tiled screen fingerprints for change detection and freshness (D-010, D-011).

A frame is reduced to a ``grid x grid`` array of tiles. For each tile we keep an
**8x8 area-averaged grayscale thumbnail** (64 bytes) and its mean.

A tile counts as changed if **any thumbnail cell moved by more than
``cell_threshold``** grey levels (L-infinity distance). Area averaging suppresses
sensor/compression noise: ±2 per-pixel noise averages to well under 1 level per cell.
A few glyphs of new text, which cover a sizeable fraction of a cell, move it by tens
of levels.

This replaced the original 64-bit dHash design (D-011 amended). A dHash compares
neighbouring cells, so flat regions with tiny noise flip bits at random (false
positives), while small text changes often keep the gradient signs (false negatives:
typing ``ml courses`` into a search box went undetected). Both defects were found
by tests in Phase 2.

The fingerprint gives, in one cheap pass:

* a **global change score**: the fraction of tiles changed (suppresses inference on
  unchanged screens, TEST 5);
* **region change**: whether any tile overlapping an action's target region changed
  (rejects stale clicks, TEST 4) while ignoring changes elsewhere (a newer frame
  does not automatically invalidate a proposal).

Cost: one grayscale conversion and one area resize per frame, done by Pillow in C,
plus a vectorised comparison. The observe loop runs it off the event loop
(``asyncio.to_thread``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from livedesk.core.geometry import Rect

DEFAULT_GRID: Final = 16
CELL_THRESHOLD: Final = 12  # grey levels, of 255
_CELLS: Final = 64  # 8x8 per tile


@dataclass(frozen=True, slots=True)
class ScreenFingerprint:
    grid: int
    width: int
    height: int
    cells: bytes = field(repr=False)  # grid*grid tiles x 64 cells, row-major tiles
    means: tuple[int, ...] = field(repr=False)  # grid*grid, row-major

    def tile_rect(self, index: int) -> Rect:
        row, col = divmod(index, self.grid)
        x0, x1 = col * self.width // self.grid, (col + 1) * self.width // self.grid
        y0, y1 = row * self.height // self.grid, (row + 1) * self.height // self.grid
        return Rect(x0, y0, x1 - x0, y1 - y0)

    def tiles_for(self, region: Rect) -> tuple[int, ...]:
        """Indices of tiles overlapping ``region`` (in this frame's pixel space)."""
        g = self.grid
        c0 = max(0, min(g - 1, region.x * g // max(1, self.width)))
        c1 = max(0, min(g - 1, (max(region.right, region.x + 1) - 1) * g // max(1, self.width)))
        r0 = max(0, min(g - 1, region.y * g // max(1, self.height)))
        r1 = max(0, min(g - 1, (max(region.bottom, region.y + 1) - 1) * g // max(1, self.height)))
        return tuple(r * g + c for r in range(r0, r1 + 1) for c in range(c0, c1 + 1))

    def region(self, region: Rect) -> RegionFingerprint:
        idx = self.tiles_for(region)
        return RegionFingerprint(
            self.grid,
            self.width,
            self.height,
            idx,
            b"".join(self.cells[i * _CELLS : (i + 1) * _CELLS] for i in idx),
        )


@dataclass(frozen=True, slots=True)
class RegionFingerprint:
    """The tiles under an action target in the source frame."""

    grid: int
    width: int
    height: int
    tiles: tuple[int, ...]
    cells: bytes = field(repr=False)  # len(tiles) x 64


def _gray(image: Image.Image | NDArray[np.uint8]) -> Image.Image:
    if isinstance(image, np.ndarray):
        image = Image.fromarray(image)
    return image if image.mode == "L" else image.convert("L")


def fingerprint(
    image: Image.Image | NDArray[np.uint8], grid: int = DEFAULT_GRID
) -> ScreenFingerprint:
    if grid < 1:
        raise ValueError("grid must be >= 1")
    gray = _gray(image)
    w, h = gray.size
    if w < grid or h < grid:
        raise ValueError(f"image {w}x{h} too small for grid {grid}")
    thumb = np.asarray(gray.resize((grid * 8, grid * 8), Image.Resampling.BOX), dtype=np.uint8)
    tiles = thumb.reshape(grid, 8, grid, 8).transpose(0, 2, 1, 3)  # (g, g, 8, 8)
    means = tiles.mean(axis=(2, 3)).round().astype(int)
    return ScreenFingerprint(
        grid,
        w,
        h,
        np.ascontiguousarray(tiles).tobytes(),
        tuple(int(v) for v in means.ravel()),
    )


def _max_cell_diff(a: bytes, b: bytes) -> NDArray[np.int16]:
    """Per-tile L-infinity distance between two equally long cell buffers."""
    x = np.frombuffer(a, np.uint8).astype(np.int16).reshape(-1, _CELLS)
    y = np.frombuffer(b, np.uint8).astype(np.int16).reshape(-1, _CELLS)
    result: NDArray[np.int16] = np.abs(x - y).max(axis=1)
    return result


def changed_tiles(
    a: ScreenFingerprint,
    b: ScreenFingerprint,
    *,
    cell_threshold: int = CELL_THRESHOLD,
) -> frozenset[int]:
    """Indices of tiles that differ. Incomparable fingerprints (different size or
    grid) count as fully changed."""
    if (a.grid, a.width, a.height) != (b.grid, b.width, b.height):
        return frozenset(range(b.grid * b.grid))
    return frozenset(
        int(i) for i in np.flatnonzero(_max_cell_diff(a.cells, b.cells) > cell_threshold)
    )


def change_score(a: ScreenFingerprint, b: ScreenFingerprint) -> float:
    """Fraction of tiles changed, 0.0 (identical) to 1.0."""
    return len(changed_tiles(a, b)) / (b.grid * b.grid)


def region_changed(
    source: RegionFingerprint,
    latest: ScreenFingerprint,
    *,
    cell_threshold: int = CELL_THRESHOLD,
) -> bool:
    """True if any tile under the source region differs in the latest frame."""
    if (source.grid, source.width, source.height) != (latest.grid, latest.width, latest.height):
        return True
    current = b"".join(latest.cells[i * _CELLS : (i + 1) * _CELLS] for i in source.tiles)
    return bool((_max_cell_diff(source.cells, current) > cell_threshold).any())
