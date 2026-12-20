"""Incremental NDJSON action parser (D-009, TEST 6).

The model streams one JSON object per line. Text arrives in arbitrary fragments,
split anywhere, even inside a multi-byte character or an escape sequence (deltas are
``str``, so code points are whole). The parser:

* emits a :class:`ParsedAction` as soon as a line is **complete** (newline seen) and
  validates against :data:`~livedesk.actions.schemas.ModelAction`. Nothing is
  emitted for a partial line, so a truncated stream can never produce a partial
  action;
* reports every invalid line as a :class:`ParseIssue` and continues;
* ignores blank lines and Markdown code fences, which models sometimes add;
* bounds memory: a line longer than ``max_line`` characters is discarded and
  reported, and so is the rest of that line;
* at :meth:`finish`, a non-empty unterminated last line is tried once. If it is a
  complete valid object it is accepted (some models omit the final newline);
  otherwise it is reported as ``truncated``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from pydantic import ValidationError

from livedesk.actions.schemas import MODEL_ACTION, ModelAction


@dataclass(frozen=True, slots=True)
class ParsedAction:
    index: int
    action: ModelAction


@dataclass(frozen=True, slots=True)
class ParseIssue:
    line_no: int
    reason: str  # invalid_json | invalid_action | too_long | truncated
    detail: str


ParseEvent = ParsedAction | ParseIssue


class NdjsonActionParser:
    def __init__(self, *, max_line: int = 4096, max_actions: int = 20) -> None:
        self._buf: list[str] = []
        self._len = 0
        self._max_line = max_line
        self._max_actions = max_actions
        self._line_no = 0
        self._actions = 0
        self._overflowing = False
        self.issues = 0

    @property
    def actions(self) -> int:
        return self._actions

    def feed(self, text: str) -> list[ParseEvent]:
        out: list[ParseEvent] = []
        start = 0
        while True:
            nl = text.find("\n", start)
            piece = text[start:] if nl < 0 else text[start:nl]
            self._append(piece, out)
            if nl < 0:
                return out
            self._end_line(out)
            start = nl + 1

    def finish(self) -> list[ParseEvent]:
        out: list[ParseEvent] = []
        if self._overflowing:
            self._end_line(out)
            return out
        tail = "".join(self._buf).strip()
        if tail:
            self._line_no += 1
            self._buf, self._len = [], 0
            event = self._parse(tail)
            if isinstance(event, ParseIssue):
                event = ParseIssue(self._line_no, "truncated", event.detail)
            self._record(event, out)
        return out

    # -- internals -------------------------------------------------------------------

    def _append(self, piece: str, out: list[ParseEvent]) -> None:
        if self._overflowing or not piece:
            return
        self._buf.append(piece)
        self._len += len(piece)
        if self._len > self._max_line:
            self._overflowing = True
            self._buf, self._len = [], 0

    def _end_line(self, out: list[ParseEvent]) -> None:
        self._line_no += 1
        if self._overflowing:
            self._overflowing = False
            self._record(ParseIssue(self._line_no, "too_long", f"> {self._max_line} chars"), out)
            return
        line = "".join(self._buf).strip()
        self._buf, self._len = [], 0
        if not line or line.startswith("```"):
            return
        self._record(self._parse(line), out)

    def _record(self, event: ParseEvent, out: list[ParseEvent]) -> None:
        if isinstance(event, ParsedAction):
            if self._actions >= self._max_actions:
                event = ParseIssue(self._line_no, "too_many_actions", f"> {self._max_actions}")
            else:
                self._actions += 1
        if isinstance(event, ParseIssue):
            self.issues += 1
        out.append(event)

    def _parse(self, line: str) -> ParseEvent:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            return ParseIssue(self._line_no, "invalid_json", str(exc)[:200])
        try:
            action = MODEL_ACTION.validate_python(obj)
        except ValidationError as exc:
            errs = "; ".join(
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:3]
            )
            return ParseIssue(self._line_no, "invalid_action", errs[:300])
        return ParsedAction(self._actions, action)
