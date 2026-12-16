"""The nodes waiting for the owner: wait_input only, listed with what the phone shows."""
import asyncio

import pytest
from pydantic import BaseModel

from app.config import Settings
from app.engine.codegate import CodeGate
from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import RunManager
from app.nodes.base import NodeType, Port
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.store.runs import RunStore
from sandbox_fake import _keys

CLIP = {"storage": "s1", "path": "a.png"}


class _Empty(BaseModel):
    pass


class _Source(NodeType):
    family = "test"
    name = title = "source"
    Config = _Empty
    inputs: list[Port] = []
    outputs = [Port("clip", "json")]

    async def run(self, ctx, inputs, config):
        return {"clip": CLIP}


class _AgentWaiter(NodeType):
    family = "test"
    name = title = "agent_waiter"
    Config = _Empty
    inputs: list[Port] = []
    outputs = [Port("answer", "text")]

    async def run(self, ctx, inputs, config):
        return {"answer": await ctx.wait_agent(
            {"instructions": "x", "profile": "thinker", "inputs": {}, "output": "text", "schema": None})}


@pytest.fixture
async def manager(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    r = Registry()
    register_builtin(r)
    m = RunManager(r, s, Catalog(Settings().models_yaml), _keys())
    yield m
    await m.shutdown()
    await s.close()


async def _until(pred, timeout=10.0):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


def _human(slug="w", title="Ask", node_id="ask"):
    return Workflow(name="W", slug=slug, nodes=[Node(
        id=node_id, type="human_input", title=title, config={"prompt": "Hello {{ 1 + 1 }}?"})], edges=[])


async def _waiting(manager, wf, types=None):
    rec = await manager.start(wf, types=types)
    live = manager.live_run(rec.id)
    await _until(lambda: live.scheduler.open_waits() or not manager.is_live(rec.id))
    return rec.id, live


async def test_open_waits_lists_a_human_input_with_prompt_and_iteration(manager):
    _, live = await _waiting(manager, _human())
    [w] = live.scheduler.open_waits()
    assert w["node_id"] == "ask" and w["prompt"] == "Hello 2?"
    assert w["schema"] == {"type": "string"} and w["iteration"] == 1 and w["since"] > 0


async def test_open_waits_drops_a_wait_once_answered(manager):
    run_id, live = await _waiting(manager, _human())
    await manager.provide_input(run_id, "ask", "yes")
    assert live.scheduler.open_waits() == []


async def test_agent_wait_is_not_an_owner_wait(manager):
    wf = Workflow(name="W", slug="w", nodes=[Node(id="a", type="agent_waiter")], edges=[])
    rec = await manager.start(wf, types={"agent_waiter": _AgentWaiter()})
    live = manager.live_run(rec.id)
    await _until(lambda: live.scheduler._agent_waits)
    assert live.scheduler.open_waits() == []
    assert manager.owner_waits("w") == [] and manager.slugs_waiting_for_owner() == set()


async def test_owner_waits_oldest_first_across_runs(manager):
    first, _ = await _waiting(manager, _human(title="Ask"))
    wf = Workflow(name="W", slug="w", nodes=[Node(id="ask", type="human_input", config={"prompt": "p"})], edges=[])
    second, _ = await _waiting(manager, wf)
    waits = manager.owner_waits("w")
    assert [(w["run_id"], w["name"], w["type"]) for w in waits] == [
        (first, "Ask", "human_input"), (second, "Human input", "human_input")]
    assert waits[0]["since"] <= waits[1]["since"] and waits[0]["display"] is None
    assert manager.owner_waits("other") == [] and manager.slugs_waiting_for_owner() == {"w"}


async def test_owner_waits_display_carries_clip_and_html(manager):
    wf = Workflow(
        name="W", slug="w",
        nodes=[Node(id="src", type="source"), Node(id="show", type="display", config={"buttons": ["ok"]})],
        edges=[Edge(id="e1", source="src", source_port="clip", target="show", target_port="clip")])
    await _waiting(manager, wf, {"source": _Source()})
    [w] = manager.owner_waits("w")
    assert w["type"] == "display" and w["name"] == "Display"
    assert w["display"] == {"clip": CLIP, "html": None}
    assert w["schema"]["enum"] == ["ok"]


async def test_same_node_waiting_again_has_next_iteration(manager):
    wf = Workflow(
        name="W", slug="w",
        nodes=[Node(id="txt", type="text", config={"text": "go"}),
               Node(id="ask", type="human_input", config={"prompt": "again?"}),
               Node(id="lp", type="loop", config={"max": 2})],
        edges=[Edge(id="e0", source="txt", source_port="text", target="ask", target_port="context"),
               Edge(id="e1", source="ask", source_port="value", target="lp", target_port="value"),
               Edge(id="e2", source="lp", source_port="retry", target="ask", target_port="context")])
    manager.code_gate = CodeGate()
    await manager.code_gate.load(manager.run_store)
    await manager.code_gate.approve_workflow(wf, manager.registry, "owner")
    run_id, live = await _waiting(manager, wf)
    [a] = live.scheduler.open_waits()
    await manager.provide_input(run_id, "ask", "x")
    await _until(lambda: live.scheduler.open_waits())
    [b] = live.scheduler.open_waits()
    assert b["iteration"] > a["iteration"] and b["since"] >= a["since"]
