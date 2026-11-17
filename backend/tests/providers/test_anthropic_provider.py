import json

import anthropic
import httpx2  # anthropic SDK 2.x rejects plain httpx clients; it is built on httpx2
import pytest

from app.providers.anthropic_provider import AnthropicProvider
from app.providers.base import Done, Message, ProviderError, ProviderRequest, TextDelta


def _sse(stop_reason: str, stop_details: dict | None = None, start_usage: dict | None = None) -> bytes:
    delta = {"stop_reason": stop_reason, "stop_sequence": None}
    if stop_details is not None:
        delta["stop_details"] = stop_details
    events = [
        ("message_start", {"type": "message_start", "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": start_usage or {"input_tokens": 12, "output_tokens": 1}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": "Hello"}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": " world"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 4}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in events).encode()


def _provider(body: bytes, captured: dict, status: int = 200, fallbacks: bool = True) -> AnthropicProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["json"] = json.loads(request.content)
        captured["headers"] = request.headers
        captured["url"] = str(request.url)
        return httpx2.Response(status, content=body, headers={"content-type": "text/event-stream"})

    client = anthropic.AsyncAnthropic(
        api_key="test", max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    return AnthropicProvider(client=client, fallbacks=fallbacks)


REQ = ProviderRequest(
    model="claude-opus-5-5",
    temperature=0.7,
    messages=[
        Message(role="system", content="Be terse."),
        Message(role="system", content="Be kind."),
        Message(role="user", content="hi"),
    ],
)


async def test_request_has_no_temperature_and_has_effort():
    captured: dict = {}
    events = [e async for e in _provider(_sse("end_turn"), captured).stream(REQ)]

    body = captured["json"]
    assert "temperature" not in body
    assert "thinking" not in body
    assert body["output_config"] == {"effort": "medium"}
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in captured["headers"]["anthropic-beta"]
    assert body["system"] == "Be terse.\n\nBe kind."
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["max_tokens"] == 16000
    assert body["model"] == "claude-opus-5-5"

    assert events[:2] == [TextDelta(text="Hello"), TextDelta(text=" world")]
    done = events[-1]
    assert isinstance(done, Done)
    assert done.text == "Hello world"
    assert (done.usage.input_tokens, done.usage.output_tokens) == (12, 4)
    assert done.stop_reason == "end_turn"
    assert done.model == "claude-opus-5-5"


async def test_json_schema_and_effort_in_output_config_without_fallbacks():
    captured: dict = {}
    schema = {"type": "object"}
    p = _provider(_sse("end_turn"), captured, fallbacks=False)
    req = ProviderRequest(model="claude-opus-5-5", effort="high", json_schema=schema,
                          messages=[Message(role="user", content="hi")])
    async for _ in p.stream(req):
        pass
    body = captured["json"]
    assert body["output_config"] == {"effort": "high", "format": {"type": "json_schema", "schema": schema}}
    assert "system" not in body
    assert "fallbacks" not in body
    assert "server-side-fallback-2026-07-01" not in captured["headers"].get("anthropic-beta", "")


async def test_refusal_raises_provider_error():
    captured: dict = {}
    body = _sse("refusal", {"type": "refusal", "category": "cyber"})
    with pytest.raises(ProviderError) as ei:
        async for _ in _provider(body, captured).stream(REQ):
            pass
    assert str(ei.value) == "refused: cyber"


async def test_api_status_error_maps_to_provider_error():
    captured: dict = {}
    err = json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}}).encode()
    with pytest.raises(ProviderError) as ei:
        async for _ in _provider(err, captured, status=400).stream(REQ):
            pass
    assert ei.value.status == 400


async def test_anthropic_usage_has_cache_counts():
    start = {"input_tokens": 12, "output_tokens": 1,
             "cache_creation_input_tokens": 7, "cache_read_input_tokens": 11}
    events = [e async for e in _provider(_sse("end_turn", start_usage=start), {}).stream(REQ)]
    u = events[-1].usage
    assert (u.input_tokens, u.cache_write_tokens, u.cache_read_tokens) == (12, 7, 11)
