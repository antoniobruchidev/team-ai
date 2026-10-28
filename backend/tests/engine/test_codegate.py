from types import SimpleNamespace

import pytest

from app.engine.codegate import CodeGate, code_hash
from app.engine.graph import Edge, Node, Workflow
from app.engine.scheduler import Scheduler
from app.nodes.base import NodeError
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.store.runs import RunStore
from app.templating import render

WAITING = "code waits for the owner's approval"


@pytest.fixture
async def run_store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


@pytest.fixture
def registry():
    r = Registry()
    register_builtin(r)
    return r


def _wf(*nodes):
    return Workflow(name="T", slug="t", nodes=list(nodes), edges=[])


PY = Node(id="py", type="python_code", config={"code": "result = 1", "inputs": []})


async def _run(registry, gate, wf):
    events = []

    async def emit(type_, payload, node_id, iteration):
        events.append((type_, payload, node_id))

    async def check(nid, iteration, node_type, config, inputs):
        if any(not gate.is_approved(t) for t in node_type.code_texts(config)):
            raise NodeError(WAITING)
        return True

    ctx = lambda nid, it: SimpleNamespace(  # noqa: E731
        node_id=nid, iteration=it, goal=None, log=lambda *a, **k: None, cancelled=lambda: False
    )
    status = await Scheduler(wf, registry, ctx, emit, gate=check).run()
    return status, events


async def test_unapproved_python_code_fails_the_node_and_approved_runs(run_store, registry):
    gate = CodeGate()
    await gate.load(run_store)
    wf = _wf(PY)
    status, events = await _run(registry, gate, wf)
    assert status == "failed"
    assert ("node_failed", {"error": WAITING}, "py") in events
    await gate.approve(["effect:read\nresult = 1"], "owner")
    status, _ = await _run(registry, gate, wf)
    assert status == "completed"
    # the approval is stored, a fresh gate sees it
    again = CodeGate()
    await again.load(run_store)
    assert again.is_approved("effect:read\nresult = 1") and code_hash("effect:read\nresult = 1") in await run_store.code_approved_all()


async def test_a_refusing_gate_fails_the_node_with_the_reason(registry):
    events = []

    async def emit(type_, payload, node_id, iteration):
        events.append((type_, payload, node_id))

    async def no(*a):
        return "write rejected: no"

    ctx = lambda nid, it: SimpleNamespace(  # noqa: E731
        node_id=nid, iteration=it, goal=None, log=lambda *a, **k: None, cancelled=lambda: False
    )
    down = Node(id="down", type="python_code", config={"code": "result = 2", "inputs": ["input"]})
    wf = Workflow(
        name="T", slug="t", nodes=[PY, down],
        edges=[Edge(id="e1", source="py", source_port="result", target="down", target_port="input")],
    )
    status = await Scheduler(wf, registry, ctx, emit, gate=no).run()
    assert ("node_failed", {"error": "write rejected: no"}, "py") in events
    assert not any(t == "node_finished" for t, _, _ in events)
    assert not any(n == "down" for _, _, n in events)
    assert status == "completed"  # the outcome is the gate's (a rejected write stops the run)


def test_code_texts_cover_python_condition_loop_and_guard(registry):
    def texts(type_, config):
        t = registry.get(type_)
        return t.code_texts(registry.parse_config(type_, config))

    assert texts("python_code", {"code": "x = 1"}) == ["effect:read\nx = 1"]
    assert texts("condition", {"expression": "value > 1"}) == ["value > 1"]
    assert texts("loop", {"until": "iteration > 2"}) == ["iteration > 2"]
    rules = [{"expression": "a", "message": "m"}, {"expression": "b", "message": "n"}]
    assert texts("guard", {"rules": rules}) == ["a", "b"]
    assert registry.get("text").code_texts(registry.parse_config("text", {"text": "x"})) == []


async def test_unapproved_lists_only_waiting_texts_per_node(run_store, registry):
    gate = CodeGate()
    await gate.load(run_store)
    cond = Node(id="c", type="condition", config={"expression": "value"})
    await gate.approve(["value"], "owner")
    assert gate.unapproved(_wf(PY, cond), registry) == {"py": ["effect:read\nresult = 1"]}


def test_templates_cannot_reach_python_internals():
    with pytest.raises(NodeError):
        render("{{ ''.__class__.__mro__[1].__subclasses__() }}", {})
