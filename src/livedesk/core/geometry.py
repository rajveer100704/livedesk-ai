"""Integer rectangles in viewport CSS pixels (the single coordinate convention, R8)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    def __post_init__(self) -> None:
        if self.w < 0 or self.h < 0:
            raise ValueError(f"negative size: {self}")

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.right and self.y <= py < self.bottom

    def intersects(self, other: Rect) -> bool:
        return (
            self.x < other.right
            and other.x < self.right
            and self.y < other.bottom
            and other.y < self.bottom
        )

    def scaled(self, factor: float) -> Rect:
        return Rect(
            round(self.x * factor), round(self.y * factor),
            round(self.w * factor), round(self.h * factor),
        )  # fmt: skip

    @staticmethod
    def around(px: float, py: float, radius: int) -> Rect:
        return Rect(int(px) - radius, int(py) - radius, 2 * radius, 2 * radius)
