import json

import pytest

from app.nodes.base import NodeError, ToolRefused
from app.nodes.builtin.llm_call import LlmCall, LlmCallConfig
from app.providers.base import Done, ToolCall, ToolSpec, Usage
from app.providers.fake import FakeProvider

TOOL = ToolSpec(name="echo", description="Echoes", input_schema={"type": "object", "properties": {}})


class Capture(FakeProvider):
    def __init__(self, script):
        super().__init__(script=script)
        self.reqs = []

    async def stream(self, req):
        self.reqs.append(req)
        async for e in super().stream(req):
            yield e


class ToolCtx:
    goal = None

    def __init__(self, provider, tools=(TOOL,), results=None):
        self._provider = provider
        self._tools = list(tools)
        self.results = results or {}
        self.calls, self.usages, self.chunks = [], [], []

    async def provider(self, name):
        return self._provider

    def tools(self):
        return self._tools

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        result = self.results.get(name, {"echo": arguments})
        if isinstance(result, Exception):
            raise result
        return result

    def chunk(self, t):
        self.chunks.append(t)

    def reset_chunks(self):
        self.chunks.clear()

    def log(self, msg, level="info"):
        pass

    def spend(self, service, quantity):
        pass

    def warn(self, message):
        pass

    def usage(self, usage, model, provider):
        self.usages.append((usage.input_tokens, usage.output_tokens))


def _done(text="", calls=(), tokens=1):
    return Done(text=text, usage=Usage(input_tokens=tokens, output_tokens=tokens), model="m",
                tool_calls=list(calls))


def _call(cid, name="echo", **arguments):
    return ToolCall(id=cid, name=name, arguments=arguments)


async def test_the_loop_runs_each_call_and_feeds_the_results_back():
    p = Capture([_done("a", [_call("c1", x=1), _call("c2", x=2)], tokens=2), _done("final", tokens=3)])
    ctx = ToolCtx(p)
    out = await LlmCall().run(ctx, {"input": "go"}, LlmCallConfig(provider="fake", include_goal=False))
    assert out == {"text": "final"}
    assert ctx.calls == [("echo", {"x": 1}), ("echo", {"x": 2})]
    assert p.reqs[0].tools == [TOOL] and p.reqs[1].tools == [TOOL]
    tail = p.reqs[1].messages[1:]
    assert [(m.role, m.content, m.tool_call_id, m.is_error) for m in tail] == [
        ("assistant", "a", None, False),
        ("tool", '{"echo": {"x": 1}}', "c1", False),
        ("tool", '{"echo": {"x": 2}}', "c2", False),
    ]
    assert ctx.usages == [(2, 2), (3, 3)]
    assert "".join(ctx.chunks) == "final"  # the stream shows the final answer


async def test_refusals_and_errors_go_back_as_error_results():
    p = Capture([_done("", [_call("c1", "no"), _call("c2", "bad")]), _done("ok")])
    ctx = ToolCtx(p, results={"no": ToolRefused("rejected by the owner"), "bad": NodeError("boom")})
    await LlmCall().run(ctx, {"input": "go"}, LlmCallConfig(provider="fake"))
    tools = [(m.content, m.is_error) for m in p.reqs[1].messages if m.role == "tool"]
    assert tools == [("refused: rejected by the owner", True), ("error: boom", True)]


async def test_long_results_are_cut():
    p = Capture([_done("", [_call("c1")]), _done("ok")])
    ctx = ToolCtx(p, results={"echo": {"big": "x" * 30000}})
    await LlmCall().run(ctx, {"input": "go"}, LlmCallConfig(provider="fake"))
    [tool] = [m for m in p.reqs[1].messages if m.role == "tool"]
    assert len(tool.content) < 20100 and tool.content.endswith("[cut: 10011 more characters]")
    assert tool.content.startswith(json.dumps({"big": "x" * 100})[:100])


async def test_tool_rounds_run_out():
    p = Capture([_done("", [_call(f"c{i}")]) for i in range(3)])
    ctx = ToolCtx(p)
    with pytest.raises(NodeError, match=r"^tool rounds exhausted \(2\)$"):
        await LlmCall().run(ctx, {"input": "go"}, LlmCallConfig(provider="fake", max_tool_rounds=2))
    assert len(ctx.calls) == 2


async def test_no_tools_means_no_tool_definitions():
    p = Capture([_done("plain")])
    out = await LlmCall().run(ToolCtx(p, tools=()), {"input": "go"}, LlmCallConfig(provider="fake"))
    assert out == {"text": "plain"} and p.reqs[0].tools is None


def test_max_tool_rounds_defaults_to_8():
    assert LlmCallConfig().max_tool_rounds == 8
