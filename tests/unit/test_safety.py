from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from livedesk.actions.schemas import MODEL_ACTION
from livedesk.adapters.computer import ElementInfo
from livedesk.core.clock import FakeClock
from livedesk.core.events import EventBus, EventKind
from livedesk.core.geometry import Rect
from livedesk.safety.approvals import ApprovalBroker
from livedesk.safety.audit import AuditLog, verify
from livedesk.safety.risk import PermissionManager, RiskClass, assess

PERMS = PermissionManager(("sandbox://", "http://127.0.0.1:8765"))


def el(label: str, role: str = "button", **kw: object) -> ElementInfo:
    return ElementInfo("e", role, label, Rect(0, 0, 10, 10), **kw)  # type: ignore[arg-type]


def risk(
    action: Mapping[str, object],
    *,
    target: ElementInfo | None = None,
    focused: ElementInfo | None = None,
    url: str = "sandbox://search",
) -> RiskClass:
    return assess(
        MODEL_ACTION.validate_python(action), target=target, focused=focused,
        current_url=url, perms=PERMS,
    ).risk  # fmt: skip


@pytest.mark.parametrize(
    ("origin_url", "allowed"),
    [("sandbox://news", True), ("http://127.0.0.1:8765/x.html", True),
     ("http://127.0.0.1:8765", True), ("http://127.0.0.1:87650/", False),
     ("http://127.0.0.1:8765.evil.com/", False), ("https://evil.com", False),
     ("javascript:alert(1)", False), ("file:///etc/passwd", False)],
)  # fmt: skip
def test_allowlist(origin_url: str, allowed: bool) -> None:
    assert PERMS.url_allowed(origin_url) is allowed


def test_risk_comes_from_the_live_target() -> None:
    click = {"kind": "click", "x": 5, "y": 5, "target": "harmless"}
    assert risk(click, target=el("Search")) is RiskClass.SAFE
    assert risk(click, target=el("Delete all files")) is RiskClass.SENSITIVE  # model said harmless
    assert risk(click, target=el("Send message")) is RiskClass.SENSITIVE
    assert risk(click, target=el("Buy now")) is RiskClass.SENSITIVE
    field = el("Password", role="password", editable=True, sensitive_input=True)
    assert risk(click, target=field) is RiskClass.SAFE  # focusing is harmless
    assert risk(click, target=el("Reset password")) is RiskClass.SENSITIVE
    assert risk(click, target=el("x", in_form=True, form_action="transfer")) is RiskClass.SENSITIVE
    assert risk(click, target=el("Go", in_form=True, form_action="search")) is RiskClass.SAFE
    off = el("Docs", role="link", href="https://evil.com/")
    assert risk(click, target=off) is RiskClass.FORBIDDEN


def test_typing_and_navigation_rules() -> None:
    pw = el("Password", role="password", editable=True, sensitive_input=True)
    assert risk({"kind": "type_text", "text": "hunter2"}, focused=pw) is RiskClass.FORBIDDEN
    box = el("Search", role="textbox", editable=True)
    assert risk({"kind": "type_text", "text": "cats"}, focused=box) is RiskClass.SAFE
    secret = {"kind": "type_text", "text": "my key sk-abcdefghijklmnop"}
    assert risk(secret, focused=box) is RiskClass.SENSITIVE
    card = {"kind": "type_text", "text": "4111 1111 1111 1111"}
    assert risk(card, focused=box) is RiskClass.SENSITIVE
    form = el("Amount", role="textbox", in_form=True, form_action="transfer")
    assert risk({"kind": "press_key", "key": "Enter"}, focused=form) is RiskClass.SENSITIVE
    assert risk({"kind": "navigate", "url": "https://evil.com"}) is RiskClass.FORBIDDEN
    assert risk({"kind": "navigate", "url": "sandbox://news"}) is RiskClass.SAFE
    assert risk({"kind": "scroll", "dy": 100}, url="https://elsewhere") is RiskClass.FORBIDDEN


def test_audit_chain_detects_tampering(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(FakeClock(), path, session_id="s1")
    for i in range(5):
        log.append("executed", action_id=f"a{i}", action="click(1,2)")
    log.close()
    assert verify(path).ok
    reopened = AuditLog(FakeClock(), path)  # continues the chain
    reopened.append("executed", action_id="a5")
    reopened.close()
    assert verify(path).ok
    lines = path.read_text().splitlines()
    rec = json.loads(lines[2])
    rec["action"] = "click(9,9)"
    lines[2] = json.dumps(rec, sort_keys=True)
    path.write_text("\n".join(lines) + "\n")
    result = verify(path)
    assert not result.ok and result.first_bad_line == 3
    with pytest.raises(ValueError, match="corrupt at line 3"):
        AuditLog(FakeClock(), path)
    del lines[4]
    path.write_text("\n".join(lines) + "\n")
    assert verify(path).first_bad_line == 3


@pytest.mark.asyncio
async def test_approvals_decide_timeout_and_cancel() -> None:
    from tests.unit.test_execute import proposal_for  # shared helper

    clock = FakeClock()
    bus = EventBus(clock)
    broker = ApprovalBroker(clock, bus, timeout_s=5)
    p1, p2, p3 = (proposal_for(f"r{i}", version=v) for i, v in ((1, 1), (2, 1), (3, 2)))
    t1 = asyncio.create_task(broker.request(p1, ("x",)))
    t2 = asyncio.create_task(broker.request(p2, ("x",)))
    t3 = asyncio.create_task(broker.request(p3, ("x",)))
    await clock.advance(0)
    assert set(broker.pending) == {"r1.0", "r2.0", "r3.0"}
    assert broker.decide("r1.0", True) and not broker.decide("nope", True)
    assert broker.cancel_all("superseded", below_version=2) == 1  # only p2 (v1, pending)
    assert (await t1).approved and (await t2).by == "cancelled:superseded"
    await clock.advance(5)
    out = await t3
    assert not out.approved and out.by == "timeout"
    assert len(list(bus.events(EventKind.APPROVAL_DECIDED))) == 3
