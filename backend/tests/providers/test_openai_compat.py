import json

import httpx
import pytest

from app.providers.base import Done, Message, ProviderError, ProviderRequest, TextDelta
from app.providers.openai_compat import OpenAICompatProvider


def _sse(*chunks) -> bytes:
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


STREAM = _sse(
    {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "Hel"}, "finish_reason": None}]},
    {"choices": [{"index": 0, "delta": {"content": "lo"}, "finish_reason": "stop"}]},
    {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2}},
)


def _provider(handler, key="sk-test"):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatProvider("openai", "https://api.example.com/v1", key, http=http)


def _req(**kw):
    return ProviderRequest(model="gpt-x", messages=[Message(role="user", content="hi")], **kw)


async def test_streams_deltas_and_done_usage():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, content=STREAM, headers={"content-type": "text/event-stream"})

    events = [e async for e in _provider(handler).stream(_req(temperature=0.3))]

    assert events[:2] == [TextDelta(text="Hel"), TextDelta(text="lo")]
    done = events[-1]
    assert isinstance(done, Done)
    assert done.text == "Hello"
    assert (done.usage.input_tokens, done.usage.output_tokens) == (7, 2)
    assert done.stop_reason == "stop"
    assert done.model == "gpt-x"
    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-test"
    body = captured["body"]
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert body["temperature"] == 0.3
    assert body["max_tokens"] == 16000
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert "response_format" not in body


async def test_http_500_raises_provider_error_with_status():
    def handler(request):
        return httpx.Response(500, text="upstream exploded")

    with pytest.raises(ProviderError) as ei:
        async for _ in _provider(handler).stream(_req()):
            pass
    assert ei.value.status == 500
    assert "upstream exploded" in str(ei.value)


async def test_json_schema_sets_response_format():
    captured = {}
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}

    def handler(request):
        captured["body"] = json.loads(request.content)
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(200, content=STREAM)

    async for _ in _provider(handler, key=None).stream(_req(json_schema=schema)):
        pass
    body = captured["body"]
    assert body["response_format"] == {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}
    assert "temperature" not in body
    assert captured["auth"] is None


async def test_transport_error_raises_provider_error_without_status():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ProviderError) as ei:
        async for _ in _provider(handler).stream(_req()):
            pass
    assert ei.value.status is None


async def test_malformed_sse_line_raises_provider_error():
    def handler(request):
        return httpx.Response(200, content=b"data: <html>Bad Gateway</html>\n\n")

    with pytest.raises(ProviderError, match="malformed stream chunk: <html>Bad Gateway") as ei:
        async for _ in _provider(handler).stream(_req()):
            pass
    assert ei.value.status is None


async def test_non_object_sse_chunk_raises_provider_error():
    def handler(request):
        return httpx.Response(200, content=b"data: 42\n\n")

    with pytest.raises(ProviderError, match="malformed stream chunk: 42") as ei:
        async for _ in _provider(handler).stream(_req()):
            pass
    assert ei.value.status is None


async def test_in_band_error_chunk_raises_provider_error():
    body = _sse(
        {"choices": [{"index": 0, "delta": {"content": "par"}, "finish_reason": None}]},
        {"error": {"message": "model overloaded", "code": 503}},
    )

    def handler(request):
        return httpx.Response(200, content=body)

    events = []
    with pytest.raises(ProviderError, match="^model overloaded$") as ei:
        async for e in _provider(handler).stream(_req()):
            events.append(e)
    assert ei.value.status is None
    assert events == [TextDelta(text="par")]


async def test_openai_cached_tokens_split():
    stream = _sse(
        {"choices": [{"index": 0, "delta": {"content": "x"}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 5,
                                  "prompt_tokens_details": {"cached_tokens": 60}}},
    )
    handler = lambda r: httpx.Response(200, content=stream, headers={"content-type": "text/event-stream"})
    done = [e async for e in _provider(handler).stream(_req())][-1]
    assert done.usage.input_tokens == 40
    assert done.usage.cache_read_tokens == 60
    assert done.usage.output_tokens == 5
