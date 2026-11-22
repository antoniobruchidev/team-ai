import pytest

from app.engine.boxes import InnerGraph, agent_steps
from app.engine.graph import Node, Workflow, validate
from app.nodes.base import NodeType, Port
from app.nodes.builtin import register_builtin
from app.nodes.builtin.agent_step import AgentStep, AgentStepConfig
from app.nodes.registry import Registry


def _cfg(**kw):
    return AgentStepConfig.model_validate(kw)


def _reg():
    reg = Registry()
    register_builtin(reg)
    return reg


def test_ports_follow_the_config():
    ins, outs = AgentStep().ports(_cfg(inputs=["brief", "draft"], output="json"))
    assert ins == [Port("brief", "any"), Port("draft", "any")]
    assert outs == [Port("answer", "json")]
    assert AgentStep().ports(_cfg())[1] == [Port("answer", "text")]


@pytest.mark.parametrize("kw, expected", [
    ({"schema": {"type": "object"}}, "a schema needs output json"),
    ({"output": "json", "schema": {"type": 5}}, "schema is not a valid JSON Schema: "),
    ({"inputs": ["a", "a"]}, "input names must be different"),
    ({"inputs": ["a", " "]}, "an input name is empty"),
    ({"inputs": [f"i{n}" for n in range(9)]}, "at most 8 inputs"),
])
def test_problems(kw, expected):
    found = AgentStep().problems(_cfg(**kw))
    assert any(p.startswith(expected) for p in found), found


def test_no_problems_when_fine():
    assert AgentStep().problems(_cfg(output="json", schema={"type": "object"})) == []


def _wf(node):
    return Workflow(name="x", slug="x", edges=[],
                    nodes=[Node(id="goal", type="goal"), Node(id="operator", type="operator"), node])


def test_missing():
    assert AgentStep().missing(_cfg(profile="p", instructions="do")) == []
    node = Node(id="s", type="agent_step")
    saved = [i for i in validate(_wf(node), _reg())[1] if i.node_id == "s"]
    assert {i.message for i in saved} == {"pick a profile", "write its instructions"}
    assert all(i.level == "warning" for i in saved)
    run = [i for i in validate(_wf(node), _reg(), for_run=True)[1] if i.node_id == "s"]
    assert run and all(i.level == "error" for i in run)


class _Ctx:
    def __init__(self):
        self.seen = None

    async def wait_agent(self, request):
        self.seen = request
        return "fine"


async def test_run_hands_its_inputs_to_the_agent():
    ctx = _Ctx()
    config = _cfg(instructions="judge", profile="p", inputs=["brief", "draft"], output="json",
                  schema={"type": "string"})
    out = await AgentStep().run(ctx, {"brief": "b", "draft": 3}, config)
    assert out == {"answer": "fine"}
    assert ctx.seen == {"instructions": "judge", "profile": "p", "inputs": {"brief": "b", "draft": 3},
                        "output": "json", "schema": {"type": "string"}}


class _Master(NodeType):
    family = "library"
    name = "lib:m"
    title = "m"
    description = ""
    Config = AgentStepConfig  # unused

    def __init__(self, graph):
        self.graph = graph


def _step(id_):
    return Node(id=id_, type="agent_step")


def test_agent_steps_finds_them_at_any_depth():
    reg = _reg()
    reg.register(_Master(InnerGraph(nodes=[_step("judge")], edges=[], inputs=[], outputs=[])))
    group = InnerGraph(nodes=[_step("inner")], edges=[], inputs=[], outputs=[])
    wf = Workflow(name="x", slug="x", edges=[], nodes=[
        _step("top"),
        Node(id="g", type="group", config=group.model_dump(mode="json")),
        Node(id="m", type="lib:m"),
        Node(id="bad", type="group", config={"nodes": 1}),
    ])
    assert set(agent_steps(wf, reg)) == {"top", "g.inner", "m.judge"}


def test_agent_steps_can_leave_masters_closed():
    reg = _reg()
    reg.register(_Master(InnerGraph(nodes=[_step("judge")], edges=[], inputs=[], outputs=[])))
    group = InnerGraph(nodes=[_step("inner")], edges=[], inputs=[], outputs=[])
    wf = Workflow(name="x", slug="x", edges=[], nodes=[
        Node(id="g", type="group", config=group.model_dump(mode="json")), Node(id="m", type="lib:m")])
    assert set(agent_steps(wf, reg, open_masters=False)) == {"g.inner"}
