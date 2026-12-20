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

Context and spending (D-036):

* the user turn is built by ``inference.context``: page content is fenced as untrusted
  data and pruned to a token budget; the system prompt carries the trust boundary;
* a :class:`~livedesk.inference.usage.UsageMeter` checks the session's spending and
  request caps **before** each request, and records the usage the API reports after
  it. A refusal is fatal; there is no fallback to another model.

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
)
from livedesk.inference.context import ContextBudget, ContextStats, build_user_prompt
from livedesk.inference.usage import BudgetConfig, Usage, UsageMeter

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
        budget: BudgetConfig | None = None,
        context: ContextBudget | None = None,
    ) -> None:
        self._sdk = _import_sdk()
        self.model = model or os.environ.get("LIVEDESK_MODEL", DEFAULT_MODEL)
        self.effort = effort or os.environ.get("LIVEDESK_EFFORT", "low")
        self.name = f"anthropic:{self.model}"
        # Short NDJSON plans; the parser also caps a response at 20 actions.
        self._max_tokens = max_tokens
        self._client = client
        self._system = system_prompt()
        self._context = context or ContextBudget()
        self.meter = UsageMeter(self.model, budget)  # fatal if the model has no known price
        self._system_tokens = len(self._system) // 3 + 1  # estimate; cached after the first call
        self.last_context: ContextStats | None = None

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                self._client = self._sdk.AsyncAnthropic(max_retries=0)
            except Exception as exc:  # no credentials resolvable
                raise FatalModelError(f"cannot create Claude client: {exc}") from exc
        return self._client

    def _content(self, req: ModelRequest) -> tuple[list[dict[str, Any]], ContextStats]:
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
        text, stats = build_user_prompt(req, self._context)
        if req.image is not None and req.image.scale != 1.0:
            text += (
                f"\nThe screenshot is scaled by {req.image.scale:.3f}; "
                "give coordinates in viewport CSS pixels (divide image pixels by the scale)."
            )
        blocks.append({"type": "text", "text": text})
        return blocks, stats

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        sdk = self._sdk
        content, stats = self._content(request)
        self.last_context = stats
        est_input = stats.est_input_tokens + self._system_tokens
        client = self._get_client()  # no credentials: fatal, and not counted as a request
        self.meter.check(est_input)  # raises FatalModelError: nothing is sent
        received = False
        try:
            async with client.beta.messages.stream(
                model=self.model,
                max_tokens=self._max_tokens,
                system=[
                    {"type": "text", "text": self._system, "cache_control": {"type": "ephemeral"}}
                ],
                messages=[{"role": "user", "content": content}],
                output_config={"effort": self.effort},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                async for event in stream:
                    received = True
                    if event.type == "text" and event.text:
                        yield TextDelta(event.text)
                final = await stream.get_final_message()
        except BaseException as exc:
            if received:  # the request was processed and may be billed: charge an estimate
                self.meter.record(Usage(input_tokens=est_input))
            if isinstance(exc, sdk.APIError):
                raise _classify(sdk, exc) from exc
            if isinstance(exc, TypeError) and "authentication" in str(exc):
                self.meter.void()  # raised while building the request: nothing was sent
                raise FatalModelError(
                    "no Anthropic credentials: run `ant auth login` or set ANTHROPIC_API_KEY"
                ) from exc
            raise
        usage = final.usage
        counts = Usage(
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
        )
        self.meter.record(counts)
        if final.stop_reason == "refusal":
            details = getattr(final, "stop_details", None)
            category = getattr(details, "category", None)
            raise FatalModelError(f"model refused (category={category})")
        yield StreamDone(
            str(final.stop_reason),
            counts.input_tokens,
            counts.output_tokens,
            counts.cache_read_tokens,
            counts.cache_write_tokens,
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None


def _classify(sdk: Any, exc: Exception) -> Exception:
    """Transient (retried by the inference loop) or fatal (never retried)."""
    transient = (sdk.RateLimitError, sdk.OverloadedError, sdk.InternalServerError,
                 sdk.APIConnectionError)  # fmt: skip  # APIConnectionError includes timeouts
    fatal = (sdk.AuthenticationError, sdk.PermissionDeniedError, sdk.BadRequestError,
             sdk.NotFoundError)  # fmt: skip
    if isinstance(exc, transient):
        return TransientModelError(f"{type(exc).__name__}: {_msg(exc)}")
    if isinstance(exc, fatal):
        return FatalModelError(f"{type(exc).__name__}: {_msg(exc)}")
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        cls = TransientModelError if status >= 500 else FatalModelError
        return cls(f"HTTP {status}: {_msg(exc)}")
    return TransientModelError(f"{type(exc).__name__}: {_msg(exc)}")


def _msg(exc: Exception) -> str:
    return str(getattr(exc, "message", exc))[:200]
