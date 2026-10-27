import json

import anthropic
import httpx
import httpx2
import pytest

from app.providers.anthropic_provider import AnthropicProvider
from app.providers.base import Done, Message, ProviderError, ProviderRequest, ToolCall, ToolSpec
from app.providers.fake import FakeProvider
from app.providers.openai_compat import OpenAICompatProvider

TOOL = ToolSpec(name="get_weather", description="Weather", input_schema={"type": "object", "properties": {}})
CALLS = [ToolCall(id="c1", name="get_weather", arguments={"city": "Rome"}),
         ToolCall(id="c2", name="get_weather", arguments={"city": "Oslo"})]
CONVO = [
    Message(role="user", content="weather?"),
    Message(role="assistant", content="Checking.", tool_calls=CALLS),
    Message(role="tool", content="sunny", tool_call_id="c1"),
    Message(role="tool", content="snow", tool_call_id="c2"),
]


# ---- Anthropic

def _anthropic_sse(blocks: list[tuple[dict, list[str]]], stop_reason: str = "tool_use") -> bytes:
    events = [("message_start", {"type": "message_start", "message": {
        "id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 3, "output_tokens": 1}}})]
    for i, (start, chunks) in enumerate(blocks):
        events.append(("content_block_start", {"type": "content_block_start", "index": i, "content_block": start}))
        for c in chunks:
            d = {"type": "text_delta", "text": c} if start["type"] == "text" else {"type": "input_json_delta", "partial_json": c}
            events.append(("content_block_delta", {"type": "content_block_delta", "index": i, "delta": d}))
        events.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
    events += [("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                                  "usage": {"output_tokens": 9}}), ("message_stop", {"type": "message_stop"})]
    return "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in events).encode()


def _anthropic(body: bytes, captured: dict) -> AnthropicProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["json"] = json.loads(request.content)
        return httpx2.Response(200, content=body, headers={"content-type": "text/event-stream"})

    client = anthropic.AsyncAnthropic(api_key="t", max_retries=0,
                                      http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
    return AnthropicProvider(client=client)


async def test_anthropic_maps_tools_and_tool_turns():
    captured: dict = {}
    body = _anthropic_sse([({"type": "text", "text": ""}, ["ok"])], "end_turn")
    req = ProviderRequest(model="claude-opus-5-5", messages=CONVO, tools=[TOOL])
    async for _ in _anthropic(body, captured).stream(req):
        pass
    sent = captured["json"]
    assert sent["tools"] == [{"name": "get_weather", "description": "Weather", "input_schema": TOOL.input_schema}]
    assert sent["messages"] == [
        {"role": "user", "content": "weather?"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "Checking."},
            {"type": "tool_use", "id": "c1", "name": "get_weather", "input": {"city": "Rome"}},
            {"type": "tool_use", "id": "c2", "name": "get_weather", "input": {"city": "Oslo"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "c1", "content": "sunny"},
            {"type": "tool_result", "tool_use_id": "c2", "content": "snow"}]},
    ]


async def test_anthropic_streamed_tool_use_becomes_done_tool_calls():
    captured: dict = {}
    body = _anthropic_sse([
        ({"type": "text", "text": ""}, ["Let me look."]),
        ({"type": "tool_use", "id": "tu_1", "name": "get_weather", "input": {}}, ['{"city": ', '"Rome"}']),
        ({"type": "tool_use", "id": "tu_2", "name": "get_weather", "input": {}}, []),
    ])
    req = ProviderRequest(model="claude-opus-5-5", messages=CONVO[:1], tools=[TOOL])
    done = [e async for e in _anthropic(body, captured).stream(req)][-1]
    assert isinstance(done, Done)
    assert done.stop_reason == "tool_use"
    assert done.text == "Let me look."
    assert done.tool_calls == [ToolCall(id="tu_1", name="get_weather", arguments={"city": "Rome"}),
                               ToolCall(id="tu_2", name="get_weather", arguments={})]


async def test_anthropic_malformed_input_json_is_provider_error():
    body = _anthropic_sse([({"type": "tool_use", "id": "tu_1", "name": "x", "input": {}}, ['{"a": tru!!', "}}"])])
    req = ProviderRequest(model="claude-opus-5-5", messages=CONVO[:1], tools=[TOOL])
    with pytest.raises(ProviderError):
        async for _ in _anthropic(body, {}).stream(req):
            pass


# ---- OpenAI-compatible

def _oai_sse(*chunks) -> bytes:
    return ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode()


def _oai(body: bytes, captured: dict) -> OpenAICompatProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        captured["json"] = json.loads(request.content)
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatProvider("openai", "https://api.example.com/v1", "k", http=http)


def _tc(index, id=None, name=None, args=None):
    fn = {k: v for k, v in (("name", name), ("arguments", args)) if v is not None}
    d = {"index": index, "function": fn}
    if id:
        d.update(id=id, type="function")
    return {"choices": [{"index": 0, "delta": {"tool_calls": [d]}, "finish_reason": None}]}


async def test_openai_maps_tools_and_tool_turns():
    captured: dict = {}
    body = _oai_sse({"choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]})
    req = ProviderRequest(model="gpt-x", messages=CONVO, tools=[TOOL])
    async for _ in _oai(body, captured).stream(req):
        pass
    sent = captured["json"]
    assert sent["tools"] == [{"type": "function", "function": {
        "name": "get_weather", "description": "Weather", "parameters": TOOL.input_schema}}]
    assert sent["messages"][0] == {"role": "user", "content": "weather?"}
    assert sent["messages"][1] == {"role": "assistant", "content": "Checking.", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Rome"}'}},
        {"id": "c2", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Oslo"}'}}]}
    assert sent["messages"][2] == {"role": "tool", "tool_call_id": "c1", "content": "sunny"}
    assert sent["messages"][3] == {"role": "tool", "tool_call_id": "c2", "content": "snow"}


async def test_openai_assistant_tool_calls_without_text_has_null_content():
    captured: dict = {}
    body = _oai_sse({"choices": [{"index": 0, "delta": {"content": "x"}, "finish_reason": "stop"}]})
    msgs = [Message(role="assistant", content="", tool_calls=CALLS[:1])]
    async for _ in _oai(body, captured).stream(ProviderRequest(model="m", messages=msgs)):
        pass
    assert captured["json"]["messages"][0]["content"] is None
    assert "tools" not in captured["json"]


async def test_openai_accumulates_tool_calls_across_chunks():
    body = _oai_sse(
        _tc(0, id="a", name="get_weather", args=""),
        _tc(1, id="b", name="get_weather", args='{"city"'),
        _tc(0, args='{"city": "Ro'),
        _tc(1, args=': "Oslo"}'),
        _tc(0, args='me"}'),
        _tc(2, id="c", name="get_weather"),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    )
    req = ProviderRequest(model="gpt-x", messages=CONVO[:1], tools=[TOOL])
    done = [e async for e in _oai(body, {}).stream(req)][-1]
    assert done.stop_reason == "tool_calls"
    assert done.tool_calls == [ToolCall(id="a", name="get_weather", arguments={"city": "Rome"}),
                               ToolCall(id="b", name="get_weather", arguments={"city": "Oslo"}),
                               ToolCall(id="c", name="get_weather", arguments={})]


async def test_openai_malformed_arguments_is_provider_error():
    body = _oai_sse(_tc(0, id="a", name="get_weather", args='{"city": '))
    with pytest.raises(ProviderError):
        async for _ in _oai(body, {}).stream(ProviderRequest(model="m", messages=CONVO[:1], tools=[TOOL])):
            pass


# ---- Fake

async def test_fake_script_yields_next_done_per_call():
    usage = {"input_tokens": 1, "output_tokens": 1}
    first = Done(text="calling", usage=usage, stop_reason="tool_use", model="m", tool_calls=CALLS[:1])
    second = Done(text="done", usage=usage, stop_reason="end_turn", model="m")
    fake = FakeProvider(script=[first, second])
    req = ProviderRequest(model="m", messages=CONVO[:1])
    ev1 = [e async for e in fake.stream(req)]
    ev2 = [e async for e in fake.stream(req)]
    assert ev1[-1] == first and "".join(e.text for e in ev1[:-1]) == "calling"
    assert ev2[-1] == second
    with pytest.raises(ProviderError):
        [e async for e in fake.stream(req)]


# ---- Fix round 1

async def test_anthropic_error_tool_result_sets_is_error():
    captured: dict = {}
    body = _anthropic_sse([({"type": "text", "text": ""}, ["ok"])], "end_turn")
    msgs = [Message(role="user", content="q"),
            Message(role="assistant", content="", tool_calls=CALLS[:2]),
            Message(role="tool", content="boom", tool_call_id="c1", is_error=True),
            Message(role="tool", content="fine", tool_call_id="c2")]
    async for _ in _anthropic(body, captured).stream(ProviderRequest(model="claude-opus-5-5", messages=msgs)):
        pass
    assert captured["json"]["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "c1", "content": "boom", "is_error": True},
        {"type": "tool_result", "tool_use_id": "c2", "content": "fine"}]


async def test_openai_error_tool_result_is_plain_content():
    captured: dict = {}
    body = _oai_sse({"choices": [{"index": 0, "delta": {"content": "x"}, "finish_reason": "stop"}]})
    msgs = [Message(role="tool", content="boom", tool_call_id="c1", is_error=True)]
    async for _ in _oai(body, captured).stream(ProviderRequest(model="m", messages=msgs)):
        pass
    assert captured["json"]["messages"] == [{"role": "tool", "tool_call_id": "c1", "content": "boom"}]


async def test_openai_missing_tool_call_id_is_synthesized():
    body = _oai_sse(_tc(0, name="get_weather", args="{}"), _tc(1, name="get_weather", args="{}"))
    done = [e async for e in _oai(body, {}).stream(ProviderRequest(model="m", messages=CONVO[:1], tools=[TOOL]))][-1]
    ids = [c.id for c in done.tool_calls]
    assert ids[0].startswith("call_0_") and ids[1].startswith("call_1_") and ids[0] != ids[1]


async def test_openai_tool_call_without_name_is_provider_error():
    body = _oai_sse(_tc(0, id="a", args="{}"))
    with pytest.raises(ProviderError):
        async for _ in _oai(body, {}).stream(ProviderRequest(model="m", messages=CONVO[:1], tools=[TOOL])):
            pass
