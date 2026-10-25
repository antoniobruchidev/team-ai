import asyncio
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.engine.graph import Edge, Node, Workflow
from app.engine.scheduler import Scheduler
from app.nodes.base import NodeError, NodeType, Port
from app.nodes.registry import Registry


class _Empty(BaseModel):
    pass


class _T(NodeType):
    family = "test"
    Config = _Empty

    def __init__(self, name, inputs=(), outputs=(), fn=None):
        self.name = name
        self.title = name
        self.inputs = list(inputs)
        self.outputs = list(outputs)
        self.fn = fn
        self.calls = None  # set by fixture

    async def run(self, ctx, inputs, config):
        self.calls.append((ctx.node_id, ctx.iteration, dict(inputs)))
        return await self.fn(ctx, inputs)


class Harness:
    def __init__(self):
        self.registry = Registry()
        self.calls: list[tuple[str, int, dict]] = []
        self.events: list[tuple[str, dict, str | None, int | None]] = []

    def add(self, name, inputs=(), outputs=(), fn=None):
        t = _T(name, inputs, outputs, fn)
        t.calls = self.calls
        self.registry.register(t)

    async def emit(self, type_, payload, node_id, iteration):
        self.events.append((type_, payload, node_id, iteration))

    def scheduler(self, nodes, edges, **kw):
        wf = Workflow(
            name="T",
            slug="t",
            nodes=[Node(id=i, type=t) for i, t in nodes],
            edges=[
                Edge(id=f"e{k}", source=s, source_port=sp, target=t, target_port=tp)
                for k, (s, sp, t, tp) in enumerate(edges)
            ],
        )
        return Scheduler(
            wf,
            self.registry,
            lambda node_id, iteration: SimpleNamespace(node_id=node_id, iteration=iteration),
            self.emit,
            **kw,
        )

    def fired(self, node_id):
        return [c for c in self.calls if c[0] == node_id]

    def of_type(self, type_):
        return [e for e in self.events if e[0] == type_]


def const(**out):
    async def fn(ctx, inputs):
        return dict(out)

    return fn


async def echo(ctx, inputs):
    return {"text": inputs["text"]}


@pytest.fixture
def h():
    h = Harness()
    h.add("goal", inputs=[Port("result", "any", required=False)], outputs=[Port("goal", "json")],
          fn=const(goal={"objective": "x"}))
    h.add("src", outputs=[Port("text", "text")], fn=const(text="hello"))
    h.add("echo", inputs=[Port("text", "text")], outputs=[Port("text", "text")], fn=echo)
    return h


async def test_linear_chain_runs_each_node_once_in_order(h):
    s = h.scheduler([("g", "goal"), ("a", "src"), ("b", "echo"), ("c", "echo")],
                    [("a", "text", "b", "text"), ("b", "text", "c", "text")])
    status = await s.run()
    assert status == "completed"
    assert [c[0] for c in h.calls] == ["g", "a", "b", "c"]
    assert h.fired("c") == [("c", 1, {"text": "hello"})]
    assert h.events[0][0] == "run_started"
    assert h.events[-1] == ("run_finished", {"status": "completed"}, None, None)
    assert ("node_finished", {"outputs": {"text": "hello"}}, "b", 1) in h.events


async def test_fan_in_waits_for_required_and_ignores_missing_optional(h):
    async def slow(ctx, inputs):
        await asyncio.sleep(0.02)
        return {"text": "slow"}

    async def nothing(ctx, inputs):
        return {}

    h.add("slow", outputs=[Port("text", "text")], fn=slow)
    h.add("silent", outputs=[Port("text", "text")], fn=nothing)
    h.add("join", inputs=[Port("a", "text"), Port("b", "text"), Port("opt", "text", required=False),
                          Port("free", "text")],
          outputs=[], fn=const())
    s = h.scheduler(
        [("g", "goal"), ("fast", "src"), ("slow", "slow"), ("q", "silent"), ("j", "join")],
        [("fast", "text", "j", "a"), ("slow", "text", "j", "b"), ("q", "text", "j", "opt")],
    )
    assert await s.run() == "completed"
    assert h.fired("j") == [("j", 1, {"a": "hello", "b": "slow", "opt": None, "free": None})]


async def test_partial_emission_only_triggers_connected_branch(h):
    h.add("cond", inputs=[Port("text", "text")],
          outputs=[Port("true", "text"), Port("false", "text")], fn=const(true="yes"))
    s = h.scheduler(
        [("g", "goal"), ("a", "src"), ("c", "cond"), ("t", "echo"), ("f", "echo")],
        [("a", "text", "c", "text"), ("c", "true", "t", "text"), ("c", "false", "f", "text")],
    )
    assert await s.run() == "completed"
    assert h.fired("t") == [("t", 1, {"text": "yes"})]
    assert h.fired("f") == []
    assert ("node_finished", {"outputs": {"true": "yes"}}, "c", 1) in h.events


def _loop_harness(h, retries):
    async def worker(ctx, inputs):
        return {"text": f"draft{ctx.iteration}"}

    async def loop(ctx, inputs):
        if ctx.iteration <= retries:
            return {"retry": "again"}
        return {"done": inputs["value"]}

    h.add("worker", inputs=[Port("text", "text"), Port("fb", "text")],
          outputs=[Port("text", "text")], fn=worker)
    h.add("loop", inputs=[Port("value", "any")],
          outputs=[Port("done", "any"), Port("retry", "any")], fn=loop)
    return h.scheduler(
        [("g", "goal"), ("a", "src"), ("w", "worker"), ("l", "loop"), ("out", "echo")],
        [("a", "text", "w", "text"), ("w", "text", "l", "value"),
         ("l", "retry", "w", "fb"), ("l", "done", "out", "text")],
        max_iterations_per_node=5,
    )


async def test_loop_refires_upstream_until_done(h):
    s = _loop_harness(h, retries=2)
    assert await s.run() == "completed"
    assert h.fired("w") == [
        ("w", 1, {"text": "hello", "fb": None}),
        ("w", 2, {"text": "hello", "fb": "again"}),
        ("w", 3, {"text": "hello", "fb": "again"}),
    ]
    assert [c[1] for c in h.fired("l")] == [1, 2, 3]
    assert h.fired("out") == [("out", 1, {"text": "draft3"})]


async def test_max_iterations_guard_fails_run(h):
    s = _loop_harness(h, retries=10**6)
    assert await s.run() == "failed"
    assert len(h.fired("w")) == 5
    failed = h.of_type("node_failed")
    assert len(failed) == 1
    assert failed[0][1] == {"error": "max iterations (5) exceeded"}
    assert failed[0][2:] == ("w", 6)
    assert h.events[-1] == ("run_finished", {"status": "failed"}, None, None)


async def test_concurrency_limit(h):
    state = {"now": 0, "peak": 0}

    async def sleeper(ctx, inputs):
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        await asyncio.sleep(0.05)
        state["now"] -= 1
        return {}

    h.add("sleep", outputs=[], fn=sleeper)
    s = h.scheduler([("g", "goal")] + [(f"s{i}", "sleep") for i in range(6)], [], concurrency=2)
    assert await s.run() == "completed"
    assert len(h.calls) == 7
    assert state["peak"] == 2


async def test_stop_cancels_inflight_and_status_stopped(h):
    started = asyncio.Event()

    async def block(ctx, inputs):
        started.set()
        await asyncio.Event().wait()

    h.add("block", outputs=[Port("text", "text")], fn=block)
    s = h.scheduler([("g", "goal"), ("b", "block"), ("e", "echo")], [("b", "text", "e", "text")])
    run = asyncio.create_task(s.run())
    await started.wait()
    s.stop()
    assert await run == "stopped"
    assert h.of_type("node_failed") == []
    assert [e for e in h.of_type("node_finished") if e[2] == "b"] == []
    assert h.fired("e") == []
    assert h.events[-1] == ("run_finished", {"status": "stopped"}, None, None)


async def test_node_exception_fails_run_and_emits_node_failed(h):
    started = asyncio.Event()

    async def block(ctx, inputs):
        started.set()
        await asyncio.Event().wait()

    async def boom(ctx, inputs):
        await started.wait()
        raise NodeError("boom")

    h.add("block", outputs=[], fn=block)
    h.add("boom", outputs=[Port("text", "text")], fn=boom)
    s = h.scheduler([("g", "goal"), ("b", "block"), ("x", "boom"), ("e", "echo")],
                    [("x", "text", "e", "text")])
    assert await s.run() == "failed"
    assert h.of_type("node_failed") == [("node_failed", {"error": "boom"}, "x", 1)]
    assert [e for e in h.of_type("node_finished") if e[2] == "b"] == []
    assert h.fired("e") == []


async def test_goal_result_captured_without_refiring_goal(h):
    s = h.scheduler(
        [("g", "goal"), ("a", "src"), ("b", "echo")],
        [("a", "text", "b", "text"), ("b", "text", "g", "result")],
    )
    assert await s.run() == "completed"
    assert s.goal_result == "hello"
    assert len(h.fired("g")) == 1


async def test_seed_and_start_node_skip_sources(h):
    s = h.scheduler(
        [("g", "goal"), ("a", "src"), ("b", "echo"), ("c", "echo")],
        [("a", "text", "b", "text"), ("b", "text", "c", "text")],
    )
    assert await s.run(seed={"b": {"text": "seeded"}}, start_node="b") == "completed"
    assert [c[0] for c in h.calls] == ["b", "c"]
    assert h.fired("b") == [("b", 1, {"text": "seeded"})]
    assert h.fired("c") == [("c", 1, {"text": "seeded"})]


async def test_emit_exception_in_node_finished_fails_run(h):
    async def emit(type_, payload, node_id, iteration):
        await asyncio.sleep(0)
        if type_ == "node_finished" and node_id == "a":
            raise RuntimeError("emit broke")
        h.events.append((type_, payload, node_id, iteration))

    h.emit = emit
    s = h.scheduler([("g", "goal"), ("a", "src"), ("b", "echo")], [("a", "text", "b", "text")])
    assert await s.run() == "failed"
    assert h.of_type("node_failed") == [("node_failed", {"error": "emit broke"}, "a", 1)]
    assert h.fired("b") == []


async def test_node_failed_event_is_delivered_when_other_tasks_complete_concurrently(h):
    failing = asyncio.Event()
    other_finished = asyncio.Event()

    async def emit(type_, payload, node_id, iteration):
        await asyncio.sleep(0)
        if type_ == "node_failed":
            failing.set()
            await other_finished.wait()
            for _ in range(5):  # let the other task complete and the loop wake
                await asyncio.sleep(0)
        h.events.append((type_, payload, node_id, iteration))
        if type_ == "node_finished" and node_id == "y":
            other_finished.set()

    async def boom(ctx, inputs):
        raise NodeError("boom")

    async def waits(ctx, inputs):
        await failing.wait()
        return {}

    h.emit = emit
    h.add("boom", outputs=[], fn=boom)
    h.add("waits", outputs=[], fn=waits)
    s = h.scheduler([("g", "goal"), ("x", "boom"), ("y", "waits")], [])
    assert await s.run() == "failed"
    assert h.of_type("node_failed") == [("node_failed", {"error": "boom"}, "x", 1)]


async def test_node_finished_precedes_downstream_node_started(h):
    a_finishing = asyncio.Event()
    z_done = asyncio.Event()

    async def emit(type_, payload, node_id, iteration):
        await asyncio.sleep(0)
        if type_ == "node_finished" and node_id == "a":
            a_finishing.set()
            await z_done.wait()
            for _ in range(5):  # let z's task complete and the loop wake
                await asyncio.sleep(0)
        h.events.append((type_, payload, node_id, iteration))
        if type_ == "node_finished" and node_id == "z":
            z_done.set()

    async def waits(ctx, inputs):
        await a_finishing.wait()
        return {}

    h.emit = emit
    h.add("waits", outputs=[], fn=waits)
    s = h.scheduler([("g", "goal"), ("a", "src"), ("z", "waits"), ("b", "echo"), ("c", "echo")],
                    [("a", "text", "b", "text"), ("b", "text", "c", "text")])
    assert await s.run() == "completed"
    seq = [(e[0], e[2]) for e in h.events]
    for up, down in [("a", "b"), ("b", "c")]:
        assert seq.index(("node_finished", up)) < seq.index(("node_started", down))


async def test_start_node_seed_not_dirty_only_start_fires_first(h):
    s = h.scheduler(
        [("g", "goal"), ("a", "src"), ("b", "echo"), ("c", "echo")],
        [("a", "text", "b", "text"), ("b", "text", "c", "text")],
    )
    seed = {"b": {"text": "seeded"}, "c": {"text": "stale"}}
    assert await s.run(seed=seed, start_node="b") == "completed"
    assert [c[0] for c in h.calls] == ["b", "c"]
    assert h.fired("c") == [("c", 1, {"text": "seeded"})]
    assert ("node_started", {"inputs": {"text": "seeded"}}, "b", 1) in h.events


async def test_only_node_stops_after_start_node(h):
    s = h.scheduler(
        [("g", "goal"), ("a", "src"), ("b", "echo"), ("c", "echo")],
        [("a", "text", "b", "text"), ("b", "text", "c", "text")],
    )
    status = await s.run(seed={"b": {"text": "seeded"}}, start_node="b", only_node=True)
    assert status == "completed"
    assert [c[0] for c in h.calls] == ["b"]
    assert h.events[-1] == ("run_finished", {"status": "completed"}, None, None)


async def test_large_output_delivered_downstream_unreffed(h):
    big = "x" * 50

    async def store_value(nid, iteration, port, value):
        return {"$blob": f"{nid}/{port}"} if isinstance(value, str) and len(value) > 10 else value

    h.add("big", outputs=[Port("text", "text")], fn=const(text=big))
    s = h.scheduler([("g", "goal"), ("a", "big"), ("b", "echo")], [("a", "text", "b", "text")],
                    store_value=store_value)
    assert await s.run() == "completed"
    assert h.fired("b") == [("b", 1, {"text": big})]
    assert ("node_finished", {"outputs": {"text": {"$blob": "a/text"}}}, "a", 1) in h.events
    assert ("node_started", {"inputs": {"text": {"$blob": "b/in:text"}}}, "b", 1) in h.events
    assert ("node_finished", {"outputs": {"text": {"$blob": "b/text"}}}, "b", 1) in h.events
