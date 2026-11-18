"""The live run's cost, stop reasons, a cancelled node's usage and finished-run cost adjustments."""

import asyncio
import json

import aiosqlite
import pytest
from pydantic import BaseModel

from sandbox_fake import _keys
from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import RunManager
from app.nodes.base import NodeType, Port
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.base import Usage
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog
from app.store.runs import RunStore

MODELS = "providers:\n  p: {kind: fake}\nmodels:\n  - {id: m, provider: p, input_per_m: 0.1}\n"
SERVICES = "services:\n  farm: {charge: unit, unit: frame, price: 0.05}\n"


class _Cfg(BaseModel):
    pass


class _Base(NodeType):
    family = "test"
    title = "Paid"
    outputs = [Port("result", "text")]
    Config = _Cfg


class Paid(_Base):
    name = "paid"

    async def run(self, ctx, inputs, config):
        ctx.usage(Usage(input_tokens=1_000_000), "m", "p")  # $0.10
        ctx.spend("farm", 1)  # $0.05
        return {"result": "ok"}


class SpendThenBlock(_Base):
    name = "spend_then_block"

    async def run(self, ctx, inputs, config):
        ctx.spend("farm", 6)  # $0.30
        await asyncio.Event().wait()


@pytest.fixture
async def run_store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


@pytest.fixture
async def manager(tmp_path, run_store):
    (tmp_path / "m.yaml").write_text(MODELS)
    (tmp_path / "s.yaml").write_text(SERVICES)
    registry = Registry()
    register_builtin(registry)
    registry.register(Paid())
    registry.register(SpendThenBlock())
    m = RunManager(registry, run_store, Catalog(tmp_path / "m.yaml"), _keys(),
                   ServiceCatalog(tmp_path / "s.yaml", tmp_path / "none.yaml"))
    yield m
    await m.shutdown()


def _wf(node_type):
    return Workflow(
        name="Flow", slug="flow",
        nodes=[Node(id="goal", type="goal", config={"objective": "o"}), Node(id="n", type=node_type)],
        edges=[Edge(id="e", source="n", source_port="result", target="goal", target_port="result")],
    )


async def _until(pred, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not await pred():
            await asyncio.sleep(0.01)


async def _started(manager, run_id):
    async def started():
        return any(e.type == "node_started" and e.node_id == "n"
                   for e in await manager.run_store.events(run_id))
    await _until(started)


async def _finished(manager, run_id):
    async def done():
        return not manager.is_live(run_id)
    await _until(done)
    return await manager.run_store.get_run(run_id)


async def test_live_cost_tracks_usage_and_spend(manager):
    seen = []
    manager.on_cost = lambda live: seen.append(live.cost)
    record = await manager.start(_wf("paid"))
    live = manager._live[record.id]
    run = await _finished(manager, record.id)
    assert run.status == "completed"
    assert live.cost == pytest.approx(0.15)
    assert seen == [pytest.approx(0.10), pytest.approx(0.15)]
    assert run.cost == pytest.approx(0.15)


async def test_a_failing_on_cost_does_not_break_the_run(manager):
    def boom(live):
        raise RuntimeError("boom")
    manager.on_cost = boom
    record = await manager.start(_wf("paid"))
    run = await _finished(manager, record.id)
    assert run.status == "completed" and run.cost == pytest.approx(0.15)


async def test_stop_reason_stored(manager):
    record = await manager.start(_wf("spend_then_block"))
    await _started(manager, record.id)
    await manager.stop(record.id, "stopped by you")
    run = await _finished(manager, record.id)
    assert run.status == "stopped"
    assert run.stop_reason == "stopped by you"


async def test_shutdown_stops_runs_with_its_reason(manager, run_store):
    record = await manager.start(_wf("spend_then_block"))
    await _started(manager, record.id)
    await manager.shutdown()
    run = await run_store.get_run(record.id)
    assert run.status == "stopped"
    assert run.stop_reason == "TeamAI shut down"


async def test_a_completed_run_has_no_stop_reason(manager):
    record = await manager.start(_wf("paid"))
    run = await _finished(manager, record.id)
    assert run.status == "completed" and run.stop_reason is None


async def test_cancelled_node_usage_saved(manager):
    record = await manager.start(_wf("spend_then_block"))
    live = manager._live[record.id]
    await _started(manager, record.id)
    await _until(lambda: _true(live.usage.get(("n", 1))))
    await manager.stop(record.id, "stopped by you")
    run = await _finished(manager, record.id)
    assert run.cost == pytest.approx(0.30)
    [step] = await manager.run_store.node_history("flow", "n")
    assert step["status"] == "cancelled"
    assert step["usage"]["cost"] == pytest.approx(0.30)
    assert step["usage"]["services"] == {"farm": {"quantity": 6, "cost": pytest.approx(0.30)}}
    assert step["started_at"] is not None and step["finished_at"] is not None


async def _true(value):
    return bool(value)


async def test_add_node_cost_adds_a_service_line_to_a_live_run(manager):
    seen = []
    manager.on_cost = lambda live: seen.append(live.cost)
    record = await manager.start(_wf("spend_then_block"))
    live = manager._live[record.id]
    await _started(manager, record.id)
    assert await manager.add_node_cost(record.id, "n", 1, "runpod-gpu", 0.5, 0.2) is True
    assert await manager.add_node_cost(record.id, "n", 1, "runpod-gpu", 0.25, 0.1) is True
    acc = live.usage[("n", 1)]
    assert acc["services"]["runpod-gpu"] == {"quantity": 0.75, "cost": pytest.approx(0.3)}
    assert live.cost == pytest.approx(acc["cost"])
    assert seen[-1] == pytest.approx(live.cost)
    events = await manager.run_store.events(record.id)
    usage = [e for e in events if e.type == "usage" and e.payload.get("service") == "runpod-gpu"]
    assert [(e.node_id, e.iteration) for e in usage] == [("n", 1), ("n", 1)]
    assert usage[0].payload == {"tokens_in": 0, "tokens_out": 0, "model": None, "service": "runpod-gpu",
                                "quantity": 0.5, "cost": pytest.approx(0.2)}
    await manager.stop(record.id, "stopped by you")
    run = await _finished(manager, record.id)
    assert run.cost == pytest.approx(0.6)  # 0.30 spent by the node, 0.30 of pod time
    assert await manager.add_node_cost(record.id, "n", 1, "runpod-gpu", 1, 1.0) is False
    assert (await manager.run_store.get_run(record.id)).cost == pytest.approx(0.6)


async def test_adjust_cost_finished_run(manager):
    record = await manager.start(_wf("paid"))
    await _finished(manager, record.id)
    await manager.run_store.adjust_cost(record.id, "n", 1, "farm", 0.25, 1.5)
    run = await manager.run_store.get_run(record.id)
    assert run.cost == pytest.approx(0.40)
    [step] = await manager.run_store.node_history("flow", "n")
    assert step["usage"]["services"]["farm"] == {"quantity": 1.5, "cost": pytest.approx(0.30)}
    assert step["usage"]["cost"] == pytest.approx(0.40)


async def test_adjust_cost_creates_a_line_and_keeps_quantity_when_none(manager):
    record = await manager.start(_wf("paid"))
    await _finished(manager, record.id)
    await manager.run_store.adjust_cost(record.id, "n", 1, "runpod-gpu", 0.5, 2.0)
    await manager.run_store.adjust_cost(record.id, "n", 1, "runpod-gpu", -0.1, None)
    [step] = await manager.run_store.node_history("flow", "n")
    assert step["usage"]["services"]["runpod-gpu"] == {"quantity": 2.0, "cost": pytest.approx(0.4)}
    assert step["usage"]["cost"] == pytest.approx(0.55)
    assert (await manager.run_store.get_run(record.id)).cost == pytest.approx(0.55)


async def test_stop_reason_column_added_to_an_old_database(tmp_path):
    path = tmp_path / "old.sqlite"
    async with aiosqlite.connect(path) as db:
        await db.execute(
            "CREATE TABLE runs (id TEXT PRIMARY KEY, workflow_slug TEXT NOT NULL, parent_run_id TEXT,"
            " status TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL, goal_result TEXT,"
            " cost REAL NOT NULL DEFAULT 0, tokens_in INTEGER NOT NULL DEFAULT 0,"
            " tokens_out INTEGER NOT NULL DEFAULT 0, workflow_snapshot TEXT NOT NULL)")
        await db.execute("INSERT INTO runs (id, workflow_slug, status, started_at, workflow_snapshot)"
                         " VALUES ('r1', 'flow', 'completed', 1.0, ?)",
                         (json.dumps(_wf("paid").model_dump(mode="json")),))
        await db.commit()
    store = RunStore(path)
    await store.open()
    try:
        assert (await store.get_run("r1")).stop_reason is None
    finally:
        await store.close()
