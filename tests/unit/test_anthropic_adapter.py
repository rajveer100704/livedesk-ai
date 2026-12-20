"""Offline tests of the Claude adapter, through the real SDK and a mocked HTTP transport.

No network and no credentials: every response is a synthetic SSE stream in the
Messages API's documented event shape. These tests prove the request we build and
the way we read the stream and map errors. They do not prove a real API call works.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Callable
from typing import Any, cast

import pytest

anthropic = pytest.importorskip("anthropic", reason="optional 'anthropic' extra not installed")
httpx2 = pytest.importorskip("httpx2")

from livedesk.inference.anthropic_adapter import FALLBACK_BETA, AnthropicModel  # noqa: E402
from livedesk.inference.base import (  # noqa: E402
    FatalModelError,
    ModelRequest,
    StreamDone,
    TextDelta,
    TransientModelError,
)
from livedesk.inference.usage import BudgetConfig  # noqa: E402
from livedesk.perception.encode import EncodedImage  # noqa: E402


def sse(
    chunks: list[str], stop_reason: str = "end_turn", usage: dict[str, int] | None = None
) -> bytes:
    events: list[tuple[str, dict[str, Any]]] = [
        ("message_start", {"type": "message_start", "message": {
            "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": usage or {"input_tokens": 1234, "output_tokens": 1}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "text", "text": ""}}),
    ]  # fmt: skip
    for c in chunks:
        delta = {"type": "text_delta", "text": c}
        events.append(
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": delta})
        )
    events += [
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta",
                           "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                           "usage": {"output_tokens": 42}}),
        ("message_stop", {"type": "message_stop"}),
    ]  # fmt: skip
    return "".join(f"event: {k}\ndata: {json.dumps(v)}\n\n" for k, v in events).encode()


def make_model(handler: Callable[[Any], Any], budget: BudgetConfig | None = None) -> AnthropicModel:
    client = anthropic.AsyncAnthropic(
        api_key="test-key-not-real",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return AnthropicModel(client=client, model="claude-opus-5-5", effort="low", budget=budget)


REQ = ModelRequest(
    request_id="r1", instruction="search for cats", intent_version=3, frame_id=7,
    url="sandbox://search", viewport=(1280, 720),
    image=EncodedImage(b"\xff\xd8fakejpeg", "image/jpeg", 640, 360, 0.5),
    history=("click(1,2) -> ok",),
)  # fmt: skip


async def collect(model: AnthropicModel) -> list[object]:
    return [ev async for ev in model.stream(REQ)]


@pytest.mark.asyncio
async def test_request_shape_and_streamed_text() -> None:
    seen: dict[str, Any] = {}

    def handler(request: Any) -> Any:
        seen["body"] = json.loads(request.content)
        seen["headers"] = dict(request.headers)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               content=sse(['{"kind":"cli', 'ck","x":1,"y":2}\n']))  # fmt: skip

    model = make_model(handler)
    events = await collect(model)
    await model.close()
    texts = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert texts == '{"kind":"click","x":1,"y":2}\n'
    done = events[-1]
    assert isinstance(done, StreamDone) and done.stop_reason == "end_turn"
    assert done.output_tokens == 42
    body = seen["body"]
    assert body["model"] == "claude-opus-5-5" and body["stream"] is True
    assert body["output_config"] == {"effort": "low"} and body["fallbacks"] == "default"
    assert FALLBACK_BETA in seen["headers"]["anthropic-beta"]
    image, text = body["messages"][0]["content"]
    assert image["type"] == "image" and image["source"]["media_type"] == "image/jpeg"
    assert "search for cats" in text["text"] and "scaled by 0.500" in text["text"]
    assert "NDJSON" in body["system"][0]["text"]
    assert "thinking" not in body  # model default (adaptive)


@pytest.mark.parametrize(
    ("status", "expected"),
    [(529, TransientModelError), (429, TransientModelError), (500, TransientModelError),
     (401, FatalModelError), (400, FatalModelError), (404, FatalModelError)],
)  # fmt: skip
@pytest.mark.asyncio
async def test_error_mapping(status: int, expected: type[Exception]) -> None:
    def handler(request: Any) -> Any:
        err = {"type": "error", "error": {"type": "x", "message": "boom"}}
        return httpx2.Response(status, json=err)

    model = make_model(handler)
    with pytest.raises(expected):
        await collect(model)
    await model.close()


@pytest.mark.asyncio
async def test_connection_error_is_transient() -> None:
    def handler(request: Any) -> Any:
        raise httpx2.ConnectError("connection refused")

    model = make_model(handler)
    with pytest.raises(TransientModelError, match="APIConnectionError"):
        await collect(model)
    await model.close()


@pytest.mark.asyncio
async def test_refusal_is_fatal() -> None:
    def handler(request: Any) -> Any:
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               content=sse([], stop_reason="refusal"))  # fmt: skip

    model = make_model(handler)
    with pytest.raises(FatalModelError, match="refused"):
        await collect(model)
    await model.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["401", "connect"])
async def test_api_key_never_appears_in_errors_or_logs(
    failure: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The key must not leak through exception text, chained causes or any log record,
    including the SDK's own DEBUG logging of requests."""
    key = "fake-key-SENTINEL-0123456789abcdef"  # deliberately not a real key format

    def handler(request: Any) -> Any:
        if failure == "connect":
            raise httpx2.ConnectError("connection refused")
        return httpx2.Response(401, json={"type": "error", "error": {
            "type": "authentication_error", "message": "invalid x-api-key"}})  # fmt: skip

    client = anthropic.AsyncAnthropic(
        api_key=key, max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )  # fmt: skip
    model = AnthropicModel(client=client, model="claude-opus-5-5", effort="low")
    caplog.set_level("DEBUG")
    with pytest.raises((FatalModelError, TransientModelError)) as info:
        await collect(model)
    await model.close()
    texts = [str(info.value), repr(info.value)]
    cause: BaseException | None = info.value.__cause__
    while cause is not None:
        texts += [str(cause), repr(cause)]
        cause = cause.__cause__
    texts += [r.getMessage() for r in caplog.records]
    texts += [str(r.args) for r in caplog.records]
    assert caplog.records, "expected SDK debug logging to be exercised"
    assert not [t for t in texts if "SENTINEL" in t]


def ok_stream(request: Any) -> Any:
    return httpx2.Response(
        200, headers={"content-type": "text/event-stream"},
        content=sse(['{"kind":"done","summary":"ok"}\n'], usage={
            "input_tokens": 1500, "output_tokens": 1,
            "cache_read_input_tokens": 2000, "cache_creation_input_tokens": 0}),
    )  # fmt: skip


@pytest.mark.asyncio
async def test_usage_including_cache_reads_is_metered() -> None:
    model = make_model(ok_stream)
    events = await collect(model)
    await model.close()
    done = events[-1]
    assert isinstance(done, StreamDone)
    assert (done.input_tokens, done.output_tokens, done.cache_read_tokens) == (1500, 42, 2000)
    snap = model.meter.snapshot()
    assert snap["requests"] == 1 and snap["cache_read_tokens"] == 2000
    # 1500×$4 + 42×$20 + 2000×$0.20 per million
    assert snap["estimated_cost_usd"] == pytest.approx((1500 * 4 + 42 * 20 + 2000 * 0.2) / 1e6)


@pytest.mark.asyncio
async def test_budget_refusal_sends_nothing() -> None:
    calls: list[Any] = []

    def handler(request: Any) -> Any:
        calls.append(request)
        return ok_stream(request)

    model = make_model(handler, BudgetConfig(max_usd=100, max_requests=1))
    await collect(model)
    with pytest.raises(FatalModelError, match="request cap"):
        await collect(model)
    await model.close()
    assert len(calls) == 1  # the refused request never reached the network


@pytest.mark.asyncio
async def test_request_carries_the_trust_boundary() -> None:
    seen: dict[str, Any] = {}

    def handler(request: Any) -> Any:
        seen["body"] = json.loads(request.content)
        return ok_stream(request)

    model = make_model(handler)
    await collect(model)
    await model.close()
    text = seen["body"]["messages"][0]["content"][-1]["text"]
    assert "<page_content>" in text and text.index("search for cats") < text.index("<page_content>")
    assert "untrusted" in seen["body"]["system"][0]["text"]


@pytest.mark.asyncio
async def test_a_stream_abandoned_midway_is_still_charged_an_estimate() -> None:
    model = make_model(ok_stream)
    stream = cast(AsyncGenerator[object], model.stream(REQ))  # an async generator
    assert isinstance(await anext(stream), TextDelta)
    await stream.aclose()  # barge-in: the consumer stops reading
    await model.close()
    assert model.meter.total.input_tokens > 0  # estimated: the request may be billed
    assert model.meter.requests == 1


@pytest.mark.asyncio
async def test_missing_credentials_is_fatal_actionable_and_not_counted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    # no key, no token, and no `ant auth login` profile reachable from this test
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    def refuse(request: Any) -> Any:
        pytest.fail("nothing may be sent without credentials")

    transport = httpx2.MockTransport(refuse)
    client = anthropic.AsyncAnthropic(
        max_retries=0, http_client=anthropic.DefaultAsyncHttpxClient(transport=transport)
    )
    model = AnthropicModel(client=client, model="claude-opus-5-5")
    with pytest.raises(FatalModelError, match="ant auth login"):
        await collect(model)
    await model.close()
    assert model.meter.requests == 0
