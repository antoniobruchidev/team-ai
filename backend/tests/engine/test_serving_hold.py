"""A node that holds its run keeps it live as `serving` until the hold is released."""

import asyncio
from types import SimpleNamespace

from pydantic import BaseModel

from app.engine.graph import Edge, Node, Workflow
from app.engine.scheduler import Scheduler
from app.nodes.base import NodeType, Port
from app.nodes.registry import Registry


class _Empty(BaseModel):
    pass


class _T(NodeType):
    family = "test"
    Config = _Empty

    def __init__(self, name, inputs, outputs, fn):
        self.name = self.title = name
        self.inputs, self.outputs, self.fn = list(inputs), list(outputs), fn

    async def run(self, ctx, inputs, config):
        return await self.fn(ctx, inputs)


async def _serve(ctx, inputs):
    ctx.hold()
    return {}


async def _sink(ctx, inputs):
    return {}


class Harness:
    def __init__(self):
        self.registry = Registry()
        events = Port("events", "any")
        self.registry.register(_T("serve", [], [events], _serve))
        self.registry.register(_T("sink", [events], [], _sink))
        self.events = []
        self.seen = asyncio.Event()

    async def emit(self, type_, payload, node_id, iteration):
        await asyncio.sleep(0)
        self.events.append((type_, payload, node_id, iteration))
        self.seen.set()

    def scheduler(self, nodes, edges, **kw):
        wf = Workflow(
            name="T", slug="t",
            nodes=[Node(id=i, type=t) for i, t in nodes],
            edges=[
                Edge(id=f"e{k}", source=s, source_port=sp, target=t, target_port=tp)
                for k, (s, sp, t, tp) in enumerate(edges)
            ],
        )
        holder = {}

        def make_ctx(nid, it):
            return SimpleNamespace(node_id=nid, iteration=it, hold=lambda: holder["s"].hold(nid))

        s = Scheduler(wf, self.registry, make_ctx, self.emit, **kw)
        holder["s"] = s
        return s

    def of_type(self, type_, node_id=None):
        return [e for e in self.events if e[0] == type_ and (node_id is None or e[2] == node_id)]

    async def until(self, cond):
        async with asyncio.timeout(2):
            while not cond():
                self.seen.clear()
                await self.seen.wait()


async def _held(h):
    s = h.scheduler([("svc", "serve")], [])
    task = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_finished", "svc"))
    for _ in range(20):
        await asyncio.sleep(0)
    return s, task


async def test_a_held_run_stays_live_as_serving_until_released():
    h = Harness()
    s, task = await _held(h)
    assert s.status == "serving"
    assert not task.done()
    s.release("svc")
    async with asyncio.timeout(2):
        assert await task == "completed"


async def test_a_failed_release_fails_the_run():
    h = Harness()
    s, task = await _held(h)
    s.release("svc", failed=True, error="exited with 1")
    async with asyncio.timeout(2):
        assert await task == "failed"
    failed = h.of_type("node_failed", "svc")
    assert [e[1]["error"] for e in failed] == ["exited with 1"]
    # node_failed is reported before the run finishes
    types = [e[0] for e in h.events]
    assert types.index("node_failed") < types.index("run_finished")


async def test_service_events_start_downstream_rounds_past_the_iteration_cap():
    h = Harness()
    s = h.scheduler([("svc", "serve"), ("sink", "sink")], [("svc", "events", "sink", "events")],
                    max_iterations_per_node=2)
    task = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_finished", "svc"))
    for i in range(5):
        await s.service_event("svc", "events", i)
        await h.until(lambda: len(h.of_type("node_finished", "sink")) == i + 1)
    assert [e[1] for e in h.of_type("service_event", "svc")] == [
        {"port": "events", "value": i} for i in range(5)
    ]
    assert h.of_type("node_failed") == []
    for _ in range(20):
        await asyncio.sleep(0)
    assert s.status == "serving"
    s.release("svc")
    async with asyncio.timeout(2):
        assert await task == "completed"
    assert len(h.of_type("node_started", "sink")) == 5


async def test_stop_releases_every_hold():
    h = Harness()
    s, task = await _held(h)
    s.stop("stopped by you")
    async with asyncio.timeout(2):
        assert await task == "stopped"
    assert h.of_type("run_finished")[-1][1] == {"status": "stopped", "reason": "stopped by you"}
