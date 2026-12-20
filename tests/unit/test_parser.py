from __future__ import annotations

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from livedesk.actions.registry import TOOLS, Risk, tool_catalog
from livedesk.actions.schemas import MODEL_ACTION, Click, PressKey, TypeText, describe
from livedesk.inference.parser import NdjsonActionParser, ParsedAction, ParseIssue

ACTIONS = [
    {"kind": "click", "x": 340, "y": 144, "target": "Search"},
    {"kind": "type_text", "text": "machine learning courses — ünïcödé ✓"},
    {"kind": "press_key", "key": "Enter"},
    {"kind": "scroll", "dy": -300},
    {"kind": "done", "summary": "ok"},
]
STREAM = "".join(json.dumps(a, ensure_ascii=False) + "\n" for a in ACTIONS)


def test_schema_accepts_valid_and_rejects_invalid() -> None:
    assert isinstance(MODEL_ACTION.validate_python(ACTIONS[0]), Click)
    bad = [
        {"kind": "rm_rf", "path": "/"},  # unknown tool
        {"kind": "click", "x": -1, "y": 5},  # out of bounds
        {"kind": "click", "x": 1, "y": 5, "js": "alert(1)"},  # extra field
        {"kind": "press_key", "key": "Meta+R"},  # not allowlisted
        {"kind": "type_text", "text": "a\x1bb"},  # control char
        {"kind": "type_text", "text": "x" * 501},  # too long
        {"kind": "wait", "seconds": 60},
    ]
    for obj in bad:
        with pytest.raises(ValidationError):
            MODEL_ACTION.validate_python(obj)


def test_describe_truncates_typed_text() -> None:
    assert describe(TypeText(kind="type_text", text="secret " * 10)).endswith("'…)")
    assert describe(PressKey(kind="press_key", key="Enter")) == "key(Enter)"


def test_registry_catalog() -> None:
    names = {t["name"] for t in tool_catalog()}
    assert names == set(TOOLS) and "kind" not in tool_catalog()[0]["parameters"]
    assert TOOLS["navigate"].base_risk is Risk.MEDIUM


def actions_of(events: list[ParsedAction | ParseIssue]) -> list[object]:
    return [e.action for e in events if isinstance(e, ParsedAction)]


@settings(max_examples=300)
@given(cuts=st.lists(st.integers(0, len(STREAM)), max_size=40))
def test_any_chunking_yields_identical_actions(cuts: list[int]) -> None:
    points = sorted(set(cuts))
    chunks = [STREAM[a:b] for a, b in zip([0, *points], [*points, len(STREAM)], strict=True)]
    p = NdjsonActionParser()
    events: list[ParsedAction | ParseIssue] = []
    for c in chunks:
        events += p.feed(c)
    events += p.finish()
    assert actions_of(events) == [MODEL_ACTION.validate_python(a) for a in ACTIONS]
    assert p.issues == 0
    assert [e.index for e in events if isinstance(e, ParsedAction)] == list(range(len(ACTIONS)))


@settings(max_examples=300)
@given(cut=st.integers(0, len(STREAM)))
def test_truncation_never_yields_a_partial_action(cut: int) -> None:
    p = NdjsonActionParser()
    events = p.feed(STREAM[:cut]) + p.finish()
    got = actions_of(events)
    complete_lines = STREAM[:cut].count("\n")
    # Every emitted action is one of the originals, in order. At most the last,
    # unterminated line may also be accepted, and only if it is a complete object.
    assert got == [MODEL_ACTION.validate_python(a) for a in ACTIONS[: len(got)]]
    assert complete_lines <= len(got) <= complete_lines + 1
    tail = STREAM[:cut].rsplit("\n", 1)[-1].strip()
    if tail and len(got) == complete_lines:
        assert isinstance(events[-1], ParseIssue) and events[-1].reason == "truncated"


def test_issues_reported_and_parsing_continues() -> None:
    p = NdjsonActionParser(max_line=200)
    text = (
        "```json\n"
        '{"kind": "click", "x": 10\n'
        '{"kind": "rm_rf"}\n' + "x" * 500 + "\n\n" + json.dumps(ACTIONS[2]) + "\n```\n"
    )
    events = p.feed(text) + p.finish()
    reasons = [e.reason for e in events if isinstance(e, ParseIssue)]
    assert reasons == ["invalid_json", "invalid_action", "too_long"]
    assert actions_of(events) == [MODEL_ACTION.validate_python(ACTIONS[2])]


def test_unterminated_complete_object_is_accepted_and_action_cap() -> None:
    p = NdjsonActionParser(max_actions=2)
    events = p.feed(STREAM.rstrip("\n")) + p.finish()
    assert len(actions_of(events)) == 2
    assert sum(isinstance(e, ParseIssue) and e.reason == "too_many_actions" for e in events) == 3
