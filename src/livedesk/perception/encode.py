"""Frame encoding for model requests.

Encoding happens lazily, only for frames actually sent to a model (dropped frames are
never encoded). Images are downscaled so the longest side is at most ``max_side``.
``scale`` (encoded px per frame px) is returned so that model coordinates can be
mapped back exactly: ``frame_px = model_px / scale``.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

from PIL import Image


@dataclass(frozen=True, slots=True)
class EncodedImage:
    data: bytes = field(repr=False)
    media_type: str
    width: int
    height: int
    scale: float  # encoded px per source px


def encode_image(
    image: Image.Image, *, max_side: int = 1280, fmt: str = "JPEG", quality: int = 80
) -> EncodedImage:
    if max_side < 16:
        raise ValueError("max_side too small")
    w, h = image.size
    scale = min(1.0, max_side / max(w, h))
    img = (
        image
        if scale == 1.0
        else image.resize(
            (max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS
        )
    )
    if fmt.upper() == "JPEG" and img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    buf = io.BytesIO()
    if fmt.upper() == "JPEG":
        img.save(buf, format="JPEG", quality=quality, optimize=False)
        media = "image/jpeg"
    elif fmt.upper() == "PNG":
        img.save(buf, format="PNG", compress_level=1)
        media = "image/png"
    else:
        raise ValueError(f"unsupported format {fmt}")
    return EncodedImage(buf.getvalue(), media, img.size[0], img.size[1], scale)
