"""Registered tools: the only actions that exist (D-012).

Each tool has a description and JSON schema (from the Pydantic model, for the model
prompt) and a **base risk**. The validator then refines risk using the real target
element (``safety/risk.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Any

from pydantic import BaseModel

from livedesk.actions.schemas import Click, Done, Navigate, PressKey, Scroll, TypeText, Wait


class Risk(IntEnum):
    NONE = 0  # no effect on the surface
    LOW = 1  # reversible, local (focus, scroll, typing into a search box)
    MEDIUM = 2  # changes page/location, submits non-sensitive forms
    HIGH = 3  # consequential: delete, send, purchase, credentials, sensitive data


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    model: type[BaseModel]
    base_risk: Risk

    def json_schema(self) -> dict[str, Any]:
        return self.model.model_json_schema()


TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in (
        ToolSpec("click", "Click at viewport coordinates (CSS px).", Click, Risk.LOW),
        ToolSpec("type_text", "Type text into the focused field.", TypeText, Risk.LOW),
        ToolSpec("press_key", "Press one allowed key.", PressKey, Risk.LOW),
        ToolSpec("scroll", "Scroll vertically by dy CSS px.", Scroll, Risk.LOW),
        ToolSpec("navigate", "Open a URL (allowlisted origins only).", Navigate, Risk.MEDIUM),
        ToolSpec("wait", "Wait for the page to settle.", Wait, Risk.NONE),
        ToolSpec("done", "Declare the task complete.", Done, Risk.NONE),
    )
}


def tool_catalog() -> list[dict[str, Any]]:
    """Name, description and parameter schema of every tool, for prompts."""
    out = []
    for spec in TOOLS.values():
        schema = spec.json_schema()
        props = {k: v for k, v in schema.get("properties", {}).items() if k != "kind"}
        out.append({"name": spec.name, "description": spec.description, "parameters": props})
    return out
