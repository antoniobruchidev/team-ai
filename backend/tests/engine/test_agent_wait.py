"""A node can wait for an agent's answer: its own wait, apart from a human's input."""
import asyncio

import pytest
from pydantic import BaseModel

from app.config import Settings
from app.engine.graph import Node, Workflow
from app.engine.runner import RunManager, RunNotLive
from app.nodes.base import NodeType, Port
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.store.runs import RunStore
from sandbox_fake import _keys

REQ = {"instructions": "Summarise.", "profile": "thinker", "inputs": {"text": "hi"}, "output": "text", "schema": None}


class _Empty(BaseModel):
    pass


class _AgentWaiter(NodeType):
    family = "test"
    name = title = "agent_waiter"
    Config = _Empty
    inputs: list[Port] = []
    outputs = [Port("answer", "text")]

    async def run(self, ctx, inputs, config):
        return {"answer": await ctx.wait_agent(REQ)}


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


async def _start(manager):
    wf = Workflow(name="W", slug="w", nodes=[Node(id="a", type="agent_waiter")], edges=[])
    rec = await manager.start(wf, types={"agent_waiter": _AgentWaiter()})
    run_id = rec.id

    async def types():
        return [e.type for e in await manager.run_store.events(run_id)]

    async def has(t):
        while t not in await types():
            await asyncio.sleep(0.01)

    async with asyncio.timeout(10):
        await has("agent_step_waiting")
    return run_id, types


async def test_a_waiting_step_is_answered(manager):
    run_id, types = await _start(manager)
    assert manager.agent_request(run_id, "a") == REQ
    await manager.answer_agent(run_id, "a", "ok")
    await _until(lambda: not manager.is_live(run_id))
    events = await manager.run_store.events(run_id)
    answered = [e for e in events if e.type == "agent_step_answered"]
    assert [e.payload for e in answered] == [{"by": "agent"}]
    waiting = [e for e in events if e.type == "agent_step_waiting"]
    assert [e.payload for e in waiting] == [{"profile": "thinker"}]
    finished = [e for e in events if e.type == "node_finished" and e.node_id == "a"]
    assert finished[0].payload["outputs"]["answer"] == "ok"


async def test_a_second_answer_is_refused(manager):
    run_id, _ = await _start(manager)
    await manager.answer_agent(run_id, "a", "ok")
    with pytest.raises(KeyError):
        await manager.answer_agent(run_id, "a", "again")


async def test_stopping_the_run_ends_the_wait(manager):
    run_id, _ = await _start(manager)
    await manager.stop(run_id)
    await _until(lambda: not manager.is_live(run_id))
    with pytest.raises(RunNotLive):
        manager.agent_request(run_id, "a")


async def test_an_agent_wait_is_no_human_input(manager):
    run_id, types = await _start(manager)
    await manager.answer_agent(run_id, "a", "ok")
    await _until(lambda: not manager.is_live(run_id))
    assert "node_waiting_input" not in await types()
