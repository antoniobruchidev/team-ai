import asyncio
from types import SimpleNamespace

import pytest

from app.nodes.base import NodeError
from app.nodes.builtin import llm_call as mod
from app.nodes.builtin.llm_call import LlmCall, LlmCallConfig
from app.providers.base import Done, ProviderError, TextDelta, Usage
from app.providers.fake import FakeProvider

GOAL = {"objective": "Ship it", "criteria": ["fast", "correct"], "context": "Q4 launch"}


class Recorder:
    def __init__(self, provider, goal=GOAL):
        self.goal = goal
        self.chunks, self.logs, self.usages, self.events = [], [], [], []
        self._provider = provider

    async def provider(self, name):
        self._provider.asked = name
        return self._provider

    def chunk(self, t):
        self.chunks.append(t)
        self.events.append("chunk")

    def reset_chunks(self):
        self.chunks.clear()
        self.events.append("reset")

    def log(self, msg, level="info"):
        self.logs.append((level, msg))

    def spend(self, service, quantity):
        pass

    def warn(self, message):
        pass

    def usage(self, usage, model, provider):
        self.usages.append((usage.input_tokens, usage.output_tokens, model))

    def tools(self):
        return []

    async def call_tool(self, name, arguments):
        raise AssertionError("no tools are wired")


class Capture(FakeProvider):
    def __init__(self, reply=None):
        super().__init__(reply)
        self.reqs = []

    async def stream(self, req):
        self.reqs.append(req)
        async for e in super().stream(req):
            yield e


class Flaky:
    name = "flaky"

    def __init__(self, status, fail_times=99, reply="ok"):
        self.status, self.fail_times, self.calls, self.reply = status, fail_times, 0, reply

    async def stream(self, req):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ProviderError(f"HTTP {self.status}: boom", status=self.status)
        yield TextDelta(text=self.reply)
        yield Done(text=self.reply, usage=Usage(input_tokens=1, output_tokens=2), model=req.model)


async def test_prompt_rendered_with_inputs_and_goal_in_system():
    p = Capture()
    ctx = Recorder(p)
    cfg = LlmCallConfig(system="Be terse about {{topic}}.", prompt="Say {{input}} for {{goal.objective}}",
                        inputs=["input", "topic"])
    out = await LlmCall().run(ctx, {"input": "hi", "topic": "cats"}, cfg)
    req = p.reqs[0]
    assert req.messages[0].role == "system"
    assert req.messages[0].content == (
        "Goal: Ship it\nSuccess criteria:\n- fast\n- correct\nQ4 launch\n\nBe terse about cats."
    )
    assert req.messages[1].role == "user"
    assert req.messages[1].content == "Say hi for Ship it"
    assert len(req.messages) == 2
    assert req.model == "claude-opus-5-5" and req.json_schema is None
    assert p.asked == "anthropic"
    assert out == {"text": "Say hi for Ship it"}
    assert ctx.usages == [(10, 5, "claude-opus-5-5")]


async def test_include_goal_false_omits_goal():
    p = Capture()
    cfg = LlmCallConfig(include_goal=False, system="Be terse.", prompt="x")
    await LlmCall().run(Recorder(p), {"input": "a"}, cfg)
    msgs = p.reqs[0].messages
    assert [m.role for m in msgs] == ["system", "user"]
    assert msgs[0].content == "Be terse."
    assert "Goal:" not in msgs[0].content


async def test_streams_chunks():
    p = FakeProvider("abcdef")
    ctx = Recorder(p)
    out = await LlmCall().run(ctx, {"input": "abcdef"}, LlmCallConfig(include_goal=False))
    assert ctx.chunks == ["ab", "cd", "ef"]
    assert out["text"] == "abcdef"


async def test_json_output_parsed():
    p = FakeProvider('{"a": 1}')
    cfg = LlmCallConfig(output_format="json", json_schema={"type": "object"}, include_goal=False)
    out = await LlmCall().run(Recorder(p), {"input": "x"}, cfg)
    assert out == {"text": '{"a": 1}', "json": {"a": 1}}


async def test_json_invalid_raises():
    cfg = LlmCallConfig(output_format="json", include_goal=False)
    with pytest.raises(NodeError, match="valid JSON"):
        await LlmCall().run(Recorder(FakeProvider("nope")), {"input": "x"}, cfg)


async def test_retries_then_fails_with_provider_message(monkeypatch):
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)
    p = Flaky(503)
    ctx = Recorder(p)
    with pytest.raises(NodeError, match="503"):
        await LlmCall().run(ctx, {"input": "x"}, LlmCallConfig(retries=2))
    assert p.calls == 3
    assert sleeps == [1, 2]
    assert [l for l, _ in ctx.logs] == ["warning", "warning"]


async def test_retry_then_success(monkeypatch):
    async def fake_sleep(s):
        pass

    monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)
    p = Flaky(503, fail_times=1)
    out = await LlmCall().run(Recorder(p), {"input": "x"}, LlmCallConfig())
    assert out == {"text": "ok"} and p.calls == 2


async def test_no_retry_on_400():
    p = Flaky(400)
    with pytest.raises(NodeError, match="400"):
        await LlmCall().run(Recorder(p), {"input": "x"}, LlmCallConfig(retries=2))
    assert p.calls == 1


async def test_stream_without_done_fails():
    class NoDone:
        async def stream(self, req):
            yield TextDelta(text="x")

    with pytest.raises(NodeError, match="without completion"):
        await LlmCall().run(Recorder(NoDone()), {"input": "x"}, LlmCallConfig())


def test_ports_follow_inputs_and_format():
    n = LlmCall()
    ins, outs = n.ports(LlmCallConfig(inputs=["a", "b"]))
    assert [p.name for p in ins] == ["a", "b"] and [p.name for p in outs] == ["text"]
    _, outs = n.ports(LlmCallConfig(output_format="json"))
    assert [(p.name, p.type) for p in outs] == [("text", "text"), ("json", "json")]


async def test_none_input_renders_empty():
    p = Capture()
    cfg = LlmCallConfig(include_goal=False, prompt="{{brief}}|{{feedback}}", inputs=["brief", "feedback"])
    await LlmCall().run(Recorder(p), {"brief": "x", "feedback": None}, cfg)
    assert p.reqs[0].messages[-1].content == "x|"


async def test_retry_resets_chunks_before_second_attempt(monkeypatch):
    async def fake_sleep(s):
        pass

    monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)

    class PartialThenOk:
        calls = 0

        async def stream(self, req):
            self.calls += 1
            if self.calls == 1:
                yield TextDelta(text="par")
                raise ProviderError("HTTP 503: boom", status=503)
            yield TextDelta(text="full")
            yield Done(text="full", usage=Usage(input_tokens=3, output_tokens=4), model=req.model)

    ctx = Recorder(PartialThenOk())
    out = await LlmCall().run(ctx, {"input": "x"}, LlmCallConfig())
    assert ctx.events == ["chunk", "reset", "chunk"]
    assert ctx.chunks == ["full"]
    assert ctx.usages == [(3, 4, "claude-opus-5-5")]
    assert out == {"text": "full"}
