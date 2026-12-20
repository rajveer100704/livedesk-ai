"""Model adapter contract, request context and prompt construction.

Every provider is normalised to one streaming shape. :meth:`ModelAdapter.stream`
yields :class:`TextDelta` fragments of the NDJSON action stream, then exactly one
:class:`StreamDone` with token usage. Providers raise :class:`ModelError` subclasses
so the inference loop can decide whether to retry:

* :class:`TransientModelError`: rate limit, overload, 5xx, connection reset. Retried
  with bounded backoff.
* :class:`FatalModelError`: authentication, invalid request. Never retried.

Timeouts are applied by the loop (first-token timeout and total timeout), not by
the adapter, so they work identically for every provider and under ``FakeClock``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol

from livedesk.actions.registry import tool_catalog
from livedesk.adapters.computer import ElementInfo
from livedesk.perception.encode import EncodedImage


@dataclass(frozen=True, slots=True)
class ModelRequest:
    request_id: str
    instruction: str
    intent_version: int
    frame_id: int
    url: str
    viewport: tuple[int, int]
    image: EncodedImage | None = field(default=None, repr=False)
    elements: tuple[ElementInfo, ...] | None = field(default=None, repr=False)
    history: tuple[str, ...] = ()  # recent executed/rejected actions, oldest first
    attempt: int = 0


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class StreamDone:
    stop_reason: str
    input_tokens: int | None = None
    output_tokens: int | None = None


ModelEvent = TextDelta | StreamDone


class ModelError(Exception):
    pass


class TransientModelError(ModelError):
    pass


class FatalModelError(ModelError):
    pass


class ModelAdapter(Protocol):
    name: str

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]: ...

    async def close(self) -> None: ...


SYSTEM_PROMPT = """You operate a web browser for the user, in real time.
You see a screenshot of the browser viewport and a list of visible elements.
Respond ONLY with actions, one JSON object per line (NDJSON), no prose, no code fences.
Emit the first action as early as possible; the runtime executes each line as soon as it
arrives. Plan only what the current screenshot supports (at most a few actions); you will
be called again with a fresh screenshot after they run.
Coordinates are viewport CSS pixels. Prefer the centre of the target element and set
"target" to the element's label. Never type passwords or payment data. If the task is
already complete on screen, emit {"kind": "done", "summary": "..."}.
Tools (field "kind" selects the tool):
"""


def system_prompt() -> str:
    lines = [SYSTEM_PROMPT]
    for tool in tool_catalog():
        params = json.dumps(tool["parameters"], separators=(",", ":"))
        lines.append(f"- {tool['name']}: {tool['description']} params={params}")
    return "\n".join(lines)


def user_prompt(req: ModelRequest) -> str:
    parts = [
        f"User instruction (version {req.intent_version}): {req.instruction}",
        f"Current URL: {req.url}",
        f"Viewport: {req.viewport[0]}x{req.viewport[1]}",
    ]
    if req.elements:
        parts.append("Visible elements (id, role, label, centre x,y, enabled):")
        for e in req.elements:
            cx, cy = e.bbox.center
            parts.append(
                f"- {e.element_id} {e.role} {e.label!r} at {cx:.0f},{cy:.0f}"
                f"{'' if e.enabled else ' (disabled)'}"
            )
    if req.history:
        parts.append("Already done (oldest first):")
        parts.extend(f"- {h}" for h in req.history)
    return "\n".join(parts)
