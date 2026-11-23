"""The node_failed hook runs once the failed node's step is stored."""
import asyncio

import pytest
from pydantic import BaseModel

from app.config import Settings
from app.engine.graph import Node, Workflow
from app.engine.runner import RunManager
from app.nodes.base import NodeError, NodeType, Port
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.store.runs import RunStore
from sandbox_fake import _keys


class _Empty(BaseModel):
    pass


class _Fails(NodeType):
    family = "test"
    name = title = "fails"
    Config = _Empty
    inputs: list[Port] = []
    outputs = [Port("out", "text")]

    async def run(self, ctx, inputs, config):
        raise NodeError("nope")


async def test_the_step_is_stored_when_the_hook_runs(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    registry = Registry()
    register_builtin(registry)
    manager = RunManager(registry, store, Catalog(Settings().models_yaml), _keys())
    seen = []

    async def hook(live, event):
        seen.append(await store.last_inputs(live.run_id, event.node_id))

    manager.on_node_failed = hook
    try:
        wf = Workflow(name="W", slug="w", nodes=[Node(id="a", type="fails")], edges=[])
        await manager.start(wf, types={"fails": _Fails()})
        async with asyncio.timeout(10):
            while not seen:
                await asyncio.sleep(0.01)
        assert seen == [{}]
    finally:
        await manager.shutdown()
        await store.close()
