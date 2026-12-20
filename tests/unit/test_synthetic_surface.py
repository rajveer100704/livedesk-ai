from __future__ import annotations

import asyncio

import pytest

from livedesk.adapters.computer import ActionFailedError
from livedesk.core.clock import FakeClock
from livedesk.perception.fingerprint import change_score, fingerprint
from livedesk.sandbox import site


@pytest.mark.asyncio
async def test_render_is_deterministic_and_reflects_state() -> None:
    s = site.make_surface(FakeClock())
    a = fingerprint((await s.capture()).image)
    b = fingerprint((await s.capture()).image)
    assert change_score(a, b) == 0.0
    await s.click(100, 140)  # focus search box
    await s.type_text("ml courses")
    c = fingerprint((await s.capture()).image)
    assert change_score(a, c) > 0  # typed text visible to the observer


@pytest.mark.asyncio
async def test_search_flow_and_identity_changes_on_navigation() -> None:
    s = site.make_surface(FakeClock())
    before = s.identity()
    await s.click(100, 140)
    await s.type_text("machine learning")
    await s.press_key("Enter")
    assert s.url == site.RESULTS
    assert s.identity() != before and s.identity().locator == site.RESULTS
    (heading,) = await s.query("#title")
    assert heading.label == "Results for machine learning"


@pytest.mark.asyncio
async def test_hit_test_respects_z_order_modal() -> None:
    s = site.make_surface(FakeClock())
    go = (await s.query("#go"))[0]
    assert (await s.element_at(*go.bbox.center)) == go
    site.open_modal(s)
    covering = await s.element_at(*go.bbox.center)
    assert covering is not None and covering.role == "dialog"
    await s.click(*go.bbox.center)  # click lands on the modal, not the button
    assert s.url == site.SEARCH


@pytest.mark.asyncio
async def test_element_info_and_selectors() -> None:
    s = site.make_surface(FakeClock(), start=site.LOGIN)
    (pw,) = await s.query("#password")
    assert pw.sensitive_input and pw.editable and pw.in_form
    assert await s.query("text=Username") == await s.query("#user")
    with pytest.raises(ValueError, match="unsupported selector"):
        await s.query("div > span")
    with pytest.raises(ActionFailedError, match="no focused"):
        await s.type_text("x")


@pytest.mark.asyncio
async def test_latency_uses_injected_clock_and_capture_failures_injectable() -> None:
    clock = FakeClock()
    s = site.make_surface(clock, capture_latency_s=0.05)
    t = asyncio.create_task(s.capture())
    await clock.advance(0.049)
    assert not t.done()
    await clock.advance(0.001)
    assert (await t).surface.locator == site.SEARCH
    s.fail_next_capture = OSError("display gone")
    failing = asyncio.create_task(s.capture())
    await clock.advance(0.05)  # the fake clock must be driven, or capture never returns
    with pytest.raises(OSError, match="display gone"):
        await failing
    await s.close()
    with pytest.raises(Exception, match="closed"):
        await s.capture()
