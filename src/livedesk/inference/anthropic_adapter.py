"""Claude adapter via the official ``anthropic`` SDK (optional extra ``anthropic``, D-027).

Status: **implemented and tested offline only.** No credentials were available while
it was built, so it has never made a real API call. Tests drive it through the real
SDK with a mocked HTTP transport (recorded-shape SSE responses).

Request shape:

* model ``claude-opus-5-5`` by default (override: ``LIVEDESK_MODEL``);
* the screenshot as a base64 ``image`` block, then the text context, in one user turn;
* system prompt = output contract + tool catalogue, marked ``cache_control`` (it is
  stable across requests, so it can be cached once it reaches the model's minimum
  cacheable length);
* ``output_config.effort`` defaults to ``low`` (override: ``LIVEDESK_EFFORT``):
  each request plans only a few UI actions, and time to first action dominates;
* thinking is left at the model default (adaptive; it cannot be disabled on this
  model). Only ``text`` deltas are forwarded; thinking deltas are ignored;
* server-side refusal fallbacks are on (``fallbacks: "default"``, beta header
  ``server-side-fallback-2026-07-01``). A final ``refusal`` stop reason is fatal;
* the SDK's own retries are **disabled** (``max_retries=0``): the inference loop
  owns retries and timeouts, so they are counted, bounded and fakeable in one place.

Credentials are resolved by the SDK (``ANTHROPIC_API_KEY`` or an ``ant auth login``
profile). They are never logged or passed through this module.
"""

from __future__ import annotations

import base64
import os
from collections.abc import AsyncIterator
from typing import Any

from livedesk.inference.base import (
    FatalModelError,
    ModelEvent,
    ModelRequest,
    StreamDone,
    TextDelta,
    TransientModelError,
    system_prompt,
    user_prompt,
)

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _import_sdk() -> Any:
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover - depends on installed extras
        raise FatalModelError(
            "the Claude adapter needs the optional 'anthropic' extra: uv sync --extra anthropic"
        ) from exc
    return anthropic


class AnthropicModel:
    name = "anthropic"

    def __init__(
        self,
        *,
        model: str | None = None,
        effort: str | None = None,
        max_tokens: int = 16_000,
        client: Any | None = None,
    ) -> None:
        self._sdk = _import_sdk()
        self.model = model or os.environ.get("LIVEDESK_MODEL", DEFAULT_MODEL)
        self.effort = effort or os.environ.get("LIVEDESK_EFFORT", "low")
        self.name = f"anthropic:{self.model}"
        # Short NDJSON plans; the parser also caps a response at 20 actions.
        self._max_tokens = max_tokens
        self._client = client
        self._system = system_prompt()

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                self._client = self._sdk.AsyncAnthropic(max_retries=0)
            except Exception as exc:  # no credentials resolvable
                raise FatalModelError(f"cannot create Claude client: {exc}") from exc
        return self._client

    def _content(self, req: ModelRequest) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        if req.image is not None:
            blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": req.image.media_type,
                        "data": base64.standard_b64encode(req.image.data).decode("ascii"),
                    },
                }
            )
        text = user_prompt(req)
        if req.image is not None and req.image.scale != 1.0:
            text += (
                f"\nThe screenshot is scaled by {req.image.scale:.3f}; "
                "give coordinates in viewport CSS pixels (divide image pixels by the scale)."
            )
        blocks.append({"type": "text", "text": text})
        return blocks

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        sdk = self._sdk
        client = self._get_client()
        try:
            async with client.beta.messages.stream(
                model=self.model,
                max_tokens=self._max_tokens,
                system=[
                    {"type": "text", "text": self._system, "cache_control": {"type": "ephemeral"}}
                ],
                messages=[{"role": "user", "content": self._content(request)}],
                output_config={"effort": self.effort},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                async for event in stream:
                    if event.type == "text" and event.text:
                        yield TextDelta(event.text)
                final = await stream.get_final_message()
        except (sdk.RateLimitError, sdk.OverloadedError, sdk.InternalServerError) as exc:
            raise TransientModelError(f"{type(exc).__name__}: {_msg(exc)}") from exc
        except sdk.APIConnectionError as exc:  # includes APITimeoutError
            raise TransientModelError(f"{type(exc).__name__}: {_msg(exc)}") from exc
        except (
            sdk.AuthenticationError,
            sdk.PermissionDeniedError,
            sdk.BadRequestError,
            sdk.NotFoundError,
        ) as exc:
            raise FatalModelError(f"{type(exc).__name__}: {_msg(exc)}") from exc
        except sdk.APIStatusError as exc:
            cls = TransientModelError if exc.status_code >= 500 else FatalModelError
            raise cls(f"HTTP {exc.status_code}: {_msg(exc)}") from exc
        if final.stop_reason == "refusal":
            details = getattr(final, "stop_details", None)
            category = getattr(details, "category", None)
            raise FatalModelError(f"model refused (category={category})")
        usage = final.usage
        yield StreamDone(
            str(final.stop_reason),
            getattr(usage, "input_tokens", None),
            getattr(usage, "output_tokens", None),
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None


def _msg(exc: Exception) -> str:
    return str(getattr(exc, "message", exc))[:200]
