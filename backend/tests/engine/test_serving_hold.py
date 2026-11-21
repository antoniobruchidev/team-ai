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


async def _pass(ctx, inputs):
    return {"events": inputs["events"]}


async def _kick(ctx, inputs):
    return {"events": 0}


async def _tick(ctx, inputs):
    return {"n": (inputs.get("n") or 0) + 1}


class Harness:
    def __init__(self):
        self.registry = Registry()
        events = Port("events", "any")
        self.seen_values = []
        self.gate = None  # an asyncio.Event the sink waits on, when set

        async def sink(ctx, inputs):
            if self.gate is not None:
                await self.gate.wait()
            self.seen_values.append(inputs["events"])
            return {}

        self.registry.register(_T("serve", [], [events], _serve))
        self.registry.register(_T("sink", [events], [], sink))
        self.registry.register(_T("pass", [events], [events], _pass))
        self.registry.register(_T("kick", [], [events], _kick))
        self.registry.register(_T("tick", [events, Port("n", "any", required=False)], [Port("n", "any")], _tick))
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


async def test_hold_says_whether_it_was_taken():
    h = Harness()
    s, task = await _held(h)
    assert s.hold("svc") is True
    s.stop("stopped by you")
    assert s.hold("svc") is False  # a stopping run takes no new hold
    async with asyncio.timeout(2):
        assert await task == "stopped"
    assert s.hold("svc") is False


async def test_service_rounds_skip_the_cap_all_the_way_down():
    h = Harness()
    s = h.scheduler(
        [("svc", "serve"), ("a", "pass"), ("b", "sink")],
        [("svc", "events", "a", "events"), ("a", "events", "b", "events")],
        max_iterations_per_node=2,
    )
    task = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_finished", "svc"))
    for i in range(5):
        await s.service_event("svc", "events", i)
        await h.until(lambda: len(h.of_type("node_finished", "b")) == i + 1)
    assert h.of_type("node_failed") == []
    assert h.seen_values == [0, 1, 2, 3, 4]
    s.release("svc")
    async with asyncio.timeout(2):
        assert await task == "completed"


async def test_a_loop_not_downstream_of_a_hold_still_hits_the_cap():
    h = Harness()
    s = h.scheduler(
        [("svc", "serve"), ("k", "kick"), ("t", "tick")],
        [("k", "events", "t", "events"), ("t", "n", "t", "n")],
        max_iterations_per_node=2,
    )
    async with asyncio.timeout(2):
        assert await s.run() == "failed"
    assert [e[1] for e in h.of_type("node_failed", "t")] == [{"error": "max iterations (2) exceeded"}]


async def test_each_record_gets_its_own_round_while_downstream_is_busy():
    h = Harness()
    h.gate = asyncio.Event()
    s = h.scheduler([("svc", "serve"), ("sink", "sink")], [("svc", "events", "sink", "events")])
    task = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_finished", "svc"))
    await s.service_event("svc", "events", 0)  # returns once sink has launched with 0
    sends = [asyncio.create_task(s.service_event("svc", "events", i)) for i in (1, 2, 3)]
    for _ in range(20):
        await asyncio.sleep(0)
    assert not any(t.done() for t in sends)  # sink still busy with 0: back-pressure
    h.gate.set()
    async with asyncio.timeout(2):
        await asyncio.gather(*sends)
    await h.until(lambda: len(h.seen_values) == 4)
    assert h.seen_values == [0, 1, 2, 3]
    s.release("svc")
    async with asyncio.timeout(2):
        assert await task == "completed"


async def test_a_waiting_service_event_returns_when_the_run_stops():
    h = Harness()
    h.gate = asyncio.Event()
    s = h.scheduler([("svc", "serve"), ("sink", "sink")], [("svc", "events", "sink", "events")])
    task = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_finished", "svc"))
    await s.service_event("svc", "events", 0)
    send = asyncio.create_task(s.service_event("svc", "events", 1))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not send.done()
    s.stop("stopped by you")
    async with asyncio.timeout(2):
        await send
        assert await task == "stopped"


async def test_a_service_event_for_an_unknown_node_is_ignored():
    h = Harness()
    s, task = await _held(h)
    await s.service_event("gone", "events", 1)
    s.release("svc")
    async with asyncio.timeout(2):
        assert await task == "completed"


async def test_a_service_event_after_stop_returns_quietly():
    h = Harness()
    s, task = await _held(h)
    s.stop("stopped by you")
    assert await s.service_event("svc", "events", 1) is None  # stopped, still ending
    async with asyncio.timeout(2):
        assert await task == "stopped"
    assert await s.service_event("svc", "events", 2) is None  # finished
    assert h.of_type("service_event") == []


async def test_rounds_still_draining_after_release_stay_uncapped():
    h = Harness()
    s = h.scheduler(
        [("svc", "serve"), ("a", "pass"), ("b", "sink")],
        [("svc", "events", "a", "events"), ("a", "events", "b", "events")],
        max_iterations_per_node=2,
    )
    task = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_finished", "svc"))
    for i in range(5):
        await s.service_event("svc", "events", i)
    s.release("svc")
    async with asyncio.timeout(2):
        assert await task == "completed"
    assert h.of_type("node_failed") == []
    assert h.seen_values == [0, 1, 2, 3, 4]  # b ran 5 times, past the cap of 2, some after release


async def test_a_cancelled_caller_does_not_cancel_another_callers_wait():
    h = Harness()
    h.gate = asyncio.Event()
    s = h.scheduler([("svc", "serve"), ("sink", "sink"), ("sink2", "sink")],
                    [("svc", "events", "sink", "events"), ("svc", "events", "sink2", "events")])
    task = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_finished", "svc"))
    await s.service_event("svc", "events", 0)
    first = asyncio.create_task(s.service_event("svc", "events", 1))
    for _ in range(20):
        await asyncio.sleep(0)
    shared = list(s._consumed.values())
    assert shared and not first.done()
    first.cancel()
    for _ in range(20):
        await asyncio.sleep(0)
    assert not any(f.cancelled() for f in shared)
    h.gate.set()
    s.release("svc")
    async with asyncio.timeout(2):
        assert await task == "completed"


async def test_an_apply_that_disconnects_the_target_frees_a_waiting_service_event():
    h = Harness()
    h.gate = asyncio.Event()
    s = h.scheduler([("svc", "serve"), ("sink", "sink")], [("svc", "events", "sink", "events")])
    task = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_finished", "svc"))
    await s.service_event("svc", "events", 0)
    send = asyncio.create_task(s.service_event("svc", "events", 1))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not send.done()
    s.apply(Workflow(name="T", slug="t", nodes=[Node(id="svc", type="serve"), Node(id="sink", type="sink")],
                     edges=[]))
    async with asyncio.timeout(2):
        await send
    h.gate.set()
    s.release("svc")
    async with asyncio.timeout(2):
        assert await task == "completed"


async def test_a_stop_during_a_service_event_never_leaves_it_waiting():
    h = Harness()
    blocked, unblock = asyncio.Event(), asyncio.Event()
    plain_emit = h.emit

    async def emit(type_, payload, node_id, iteration):
        if type_ == "service_event":
            blocked.set()
            await unblock.wait()
        await plain_emit(type_, payload, node_id, iteration)

    h.emit = emit
    s = h.scheduler([("svc", "serve"), ("sink", "sink")], [("svc", "events", "sink", "events")])
    task = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_finished", "svc"))
    send = asyncio.create_task(s.service_event("svc", "events", 1))
    async with asyncio.timeout(2):
        await blocked.wait()
    s.stop("stopped by you")
    async with asyncio.timeout(2):
        assert await task == "stopped"  # the loop's finally has released every waiter
    unblock.set()
    assert await asyncio.wait_for(send, timeout=1) is None
    assert s._consumed == {}


async def test_an_only_node_run_records_service_events_but_runs_nothing_downstream():
    h = Harness()
    s = h.scheduler([("svc", "serve"), ("sink", "sink")], [("svc", "events", "sink", "events")])
    task = asyncio.create_task(s.run(start_node="svc", only_node=True))
    await h.until(lambda: h.of_type("node_finished", "svc"))
    for _ in range(20):
        await asyncio.sleep(0)
    assert s.status == "serving"
    async with asyncio.timeout(2):  # returns at once: nothing downstream will take the value
        await s.service_event("svc", "events", 1)
    for _ in range(20):
        await asyncio.sleep(0)
    assert [e[1] for e in h.of_type("service_event", "svc")] == [{"port": "events", "value": 1}]
    assert h.of_type("node_started", "sink") == [] and h.seen_values == []
    s.release("svc")
    async with asyncio.timeout(2):
        assert await task == "completed"
    assert h.of_type("node_started", "sink") == []
