from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import _arg_schema
from app.engine.scheduler import Scheduler
from app.nodes.base import NodeError, NodeType, Port
from app.nodes.builtin.display import HTML_MAX, Display
from app.nodes.registry import Registry


def test_html_is_a_port_like_markdown():
    node = Display()
    assert [(p.name, p.required) for p in node.inputs] == [("markdown", True), ("html", True), ("clip", False)]
    assert [p.type for p in node.inputs[:2]] == ["text", "text"]


async def test_html_over_the_cap_fails_the_node():
    node = Display()
    with pytest.raises(NodeError, match="2 MB"):
        await node.run(SimpleNamespace(), {"html": "x" * (HTML_MAX + 1)}, node.Config(buttons=[]))


async def test_html_at_the_cap_passes():
    node = Display()
    assert await node.run(SimpleNamespace(), {"html": "x" * HTML_MAX}, node.Config(buttons=[])) == {}


def test_a_tool_call_need_not_fill_html():
    node = Display()
    schema = _arg_schema(list(node.inputs), {}, node.tool_optional)
    assert schema["required"] == ["markdown"]
    assert "html" in schema["properties"]


class _Empty(BaseModel):
    pass


class _Src(NodeType):
    family = "test"
    name = "src"
    title = "src"
    outputs = [Port("out", "text")]
    Config = _Empty

    async def run(self, ctx, inputs, config):
        return {"out": "v"}


async def _display_fired_with(port):
    """The inputs Display ran with when only `port` is wired, from a source that emits "v"."""
    seen = []

    class Watched(Display):
        async def run(self, ctx, inputs, config):
            seen.append(dict(inputs))
            return await super().run(ctx, inputs, config)

    async def emit(*args):
        pass

    reg = Registry()
    reg.register(_Src())
    reg.register(Watched())
    wf = Workflow(name="T", slug="t", nodes=[Node(id="a", type="src"), Node(id="d", type="display")],
                  edges=[Edge(id="e", source="a", source_port="out", target="d", target_port=port)])
    sched = Scheduler(wf, reg, lambda n, i: SimpleNamespace(node_id=n, iteration=i), emit)
    assert await sched.run() == "completed"
    return seen


async def test_html_only_display_fires():
    seen = await _display_fired_with("html")
    assert len(seen) == 1 and seen[0]["html"] == "v"


async def test_markdown_only_display_still_fires():
    seen = await _display_fired_with("markdown")
    assert len(seen) == 1 and seen[0]["markdown"] == "v"
