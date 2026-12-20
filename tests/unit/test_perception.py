from __future__ import annotations

import io

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from PIL import Image, ImageDraw

from livedesk.core.geometry import Rect
from livedesk.perception.encode import encode_image
from livedesk.perception.fingerprint import (
    change_score,
    changed_tiles,
    fingerprint,
    region_changed,
)

W, H = 1280, 720


def page(button_color: tuple[int, int, int] = (120, 170, 250), text: str = "Search") -> Image.Image:
    img = Image.new("RGB", (W, H), (245, 245, 245))
    d = ImageDraw.Draw(img)
    d.rectangle((40, 120, 640, 168), fill=(255, 255, 255), outline=(0, 0, 0))
    d.rectangle((660, 120, 800, 168), fill=button_color, outline=(0, 0, 0))
    d.text((670, 130), text, fill=(0, 0, 0))
    d.rectangle((40, 400, 600, 600), fill=(200, 220, 200))
    return img


def test_identical_frames_have_no_change() -> None:
    a, b = fingerprint(page()), fingerprint(page())
    assert a == b and changed_tiles(a, b) == frozenset() and change_score(a, b) == 0.0


def test_small_noise_is_ignored() -> None:
    arr = np.asarray(page(), dtype=np.int16)
    a = fingerprint(page())
    for seed in range(5):  # regression: dHash flipped bits on flat noisy tiles
        rng = np.random.default_rng(seed)
        noisy = np.clip(arr + rng.integers(-3, 4, arr.shape), 0, 255)
        b = fingerprint(Image.fromarray(noisy.astype(np.uint8)))
        assert change_score(a, b) == 0.0


def test_text_change_is_local() -> None:
    a, b = fingerprint(page(text="Search")), fingerprint(page(text="Go now!"))
    changed = changed_tiles(a, b)
    assert changed, "label change must be detected"
    button = Rect(660, 120, 140, 48)
    assert changed <= set(a.tiles_for(button))  # only tiles under the button


def test_flat_colour_change_detected() -> None:
    """Regression: a gradient hash cannot see a flat recolour (no gradients at all)."""
    grey = Image.new("RGB", (W, H), (128, 128, 128))
    white = Image.new("RGB", (W, H), (250, 250, 250))
    assert change_score(fingerprint(grey), fingerprint(white)) == 1.0


def test_small_typed_text_detected() -> None:
    """Regression: ten characters typed into a search box were missed by dHash."""
    before = page()
    after = page()
    ImageDraw.Draw(after).text((46, 136), "ml courses", fill=(0, 0, 0))
    changed = changed_tiles(fingerprint(before), fingerprint(after))
    assert changed and changed <= set(fingerprint(before).tiles_for(Rect(40, 120, 600, 48)))


def test_region_freshness_ignores_unrelated_changes() -> None:
    src = fingerprint(page())
    button = Rect(660, 120, 140, 48)
    region = src.region(button)
    elsewhere = page()
    ImageDraw.Draw(elsewhere).rectangle((40, 400, 600, 600), fill=(10, 10, 10))
    assert change_score(src, fingerprint(elsewhere)) > 0
    assert not region_changed(region, fingerprint(elsewhere))  # newer frame, same target
    modal = page()
    ImageDraw.Draw(modal).rectangle((300, 80, 980, 440), fill=(255, 255, 255), outline=(0, 0, 0))
    assert region_changed(region, fingerprint(modal))  # target covered by a modal


def test_incomparable_fingerprints_count_as_changed() -> None:
    a = fingerprint(page())
    b = fingerprint(page().resize((640, 360)))
    assert change_score(a, b) == 1.0
    assert region_changed(a.region(Rect(0, 0, 10, 10)), b)


def test_input_validation() -> None:
    with pytest.raises(ValueError, match="grid"):
        fingerprint(page(), grid=0)
    with pytest.raises(ValueError, match="too small"):
        fingerprint(Image.new("L", (8, 8)), grid=16)
    gray_arr = np.zeros((90, 160), np.uint8)
    assert fingerprint(gray_arr, grid=8).grid == 8


@settings(max_examples=200)
@given(
    x=st.integers(0, W - 1),
    y=st.integers(0, H - 1),
    w=st.integers(1, 400),
    h=st.integers(1, 300),
)
def test_tiles_for_covers_exactly_the_intersecting_tiles(x: int, y: int, w: int, h: int) -> None:
    fp = fingerprint(Image.new("L", (W, H)), grid=16)
    region = Rect(x, y, min(w, W - x), min(h, H - y))
    tiles = set(fp.tiles_for(region))
    expected = {i for i in range(256) if fp.tile_rect(i).intersects(region)}
    assert tiles == expected


def test_encode_downscales_and_reports_scale() -> None:
    enc = encode_image(page(), max_side=640)
    assert (enc.width, enc.height, enc.scale) == (640, 360, 0.5)
    assert enc.media_type == "image/jpeg"
    assert Image.open(io.BytesIO(enc.data)).size == (640, 360)
    assert "data" not in repr(enc) or "\\x" not in repr(enc)  # payload not in repr
    png = encode_image(page(), max_side=2000, fmt="PNG")
    assert (png.scale, png.media_type) == (1.0, "image/png")
    with pytest.raises(ValueError, match="unsupported"):
        encode_image(page(), fmt="GIF")
