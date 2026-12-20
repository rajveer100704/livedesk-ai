"""The local operator UI must never execute text that came from a web page (C24).

A pending approval's description includes the model's click ``target`` label, which
a hostile page can steer by prompt injection. v0.1 put it into ``innerHTML`` with
no CSP, so an ``onerror`` handler could call the approve endpoint with the page's
token: demonstrated against the v0.1 page in real Chromium. This test runs the
same exploit against the fixed page.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("playwright", reason="optional 'browser' extra not installed")

from livedesk.actions.schemas import MODEL_ACTION, ActionProposal
from livedesk.adapters.browser_sessions import launch_chromium
from livedesk.core.frames import SurfaceIdentity
from livedesk.core.state import OperatingMode
from livedesk.runtime import Runtime, RuntimeConfig
from livedesk.ui.server import UIServer

pytestmark = pytest.mark.browser

# The working v0.1 exploit (75 chars; Click.target allows 120). Backticks, because
# describe() repr()-escapes single quotes. Against the v0.1 page it approved its own
# action the moment the operator opened the UI, recorded as by="user".
PAYLOAD = '<img src=x onerror="post(`approve`,{action_id:`hostile.0`,approved:true})">'


def hostile_proposal() -> ActionProposal:
    return ActionProposal(
        action_id="hostile.0",
        action=MODEL_ACTION.validate_python({"kind": "click", "x": 5, "y": 5, "target": PAYLOAD}),
        intent_version=1, request_id="hostile", index=0, source_frame_id=1,
        source_captured_at_ns=0, surface=SurfaceIdentity("t", "t", "sandbox://x"),
        proposed_at_ns=0,
    )  # fmt: skip


@pytest.mark.asyncio
async def test_page_text_in_an_approval_is_shown_inert_and_cannot_approve() -> None:
    rt = Runtime(RuntimeConfig(mode=OperatingMode.APPROVAL, approval_timeout_s=30.0))
    ui = UIServer(rt, port=0)
    rt.add_loop(ui)
    await rt.build()
    run = asyncio.create_task(rt.run(max_duration_s=40))
    await asyncio.wait_for(ui.bound.wait(), 5)
    decision = asyncio.create_task(rt.approvals.request(hostile_proposal(), ("test",)))
    violations: list[str] = []
    # same launch path as the agent; this browser is the operator's, which must
    # reach the local server, so the agent's egress lockdown is off here
    launched, stop_browser = await launch_chromium(egress_lockdown=False)
    browser: Any = launched  # the Surface protocol's Browser type is a narrow stub
    try:
        page = await browser.new_page()
        page.on("console", lambda m: violations.append(m.text)
                if "Content Security Policy" in m.text else None)  # fmt: skip
        await page.goto(f"{ui.base_url}?token={ui.token}")
        box = page.locator("#approvals")
        # our own (hash-allowed) script ran: the approval is rendered
        await box.get_by_text(PAYLOAD, exact=False).wait_for(timeout=5000)
        await asyncio.sleep(0.5)  # give an injected onerror every chance to fire
        assert await box.locator("img").count() == 0  # no markup was created
        assert not decision.done()  # the label did not approve its own action
        assert violations == []  # nothing of ours was blocked by the CSP
        await box.get_by_role("button", name="Deny").click()
        outcome = await asyncio.wait_for(decision, 5)
        assert not outcome.approved
    finally:
        await browser.close()
        await stop_browser()
        rt.stop("test over")
        await asyncio.wait_for(run, 10)
