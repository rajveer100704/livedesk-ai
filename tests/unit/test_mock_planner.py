"""The mock planner's task summary must report what happened, not what was asked.

Found while capturing the submission screenshots: after the user denied
"Delete all files", the mock completed the task with "Delete all files clicked".
"""

from __future__ import annotations

import pytest

from livedesk.inference.base import ModelRequest
from livedesk.inference.mock import RuleBasedPlanner

CLICK = "click(128,124, 'Delete all files')"


def ask(*history: str) -> list[dict[str, object]]:
    req = ModelRequest(
        request_id="r", instruction="delete all files", intent_version=1, frame_id=1,
        url="http://sandbox.livedesk.test/danger.html", viewport=(800, 450),
        elements=(), history=history,
    )  # fmt: skip
    return RuleBasedPlanner().plan(req)


@pytest.mark.parametrize(
    ("outcome", "summary"),
    [
        ("ok", "Delete all files clicked"),
        ("rejected (APPROVAL_DENIED)", "Delete all files not clicked: rejected (APPROVAL_DENIED)"),
        ("failed (element moved)", "Delete all files not clicked: failed (element moved)"),
    ],
)
def test_summary_follows_the_recorded_outcome(outcome: str, summary: str) -> None:
    assert ask(f"{CLICK} -> {outcome}") == [{"kind": "done", "summary": summary}]


def test_the_latest_attempt_decides() -> None:
    plan = ask(f"{CLICK} -> rejected (APPROVAL_DENIED)", f"{CLICK} -> ok")
    assert plan == [{"kind": "done", "summary": "Delete all files clicked"}]
