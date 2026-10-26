"""The operator node: arrivals wake it, the run waits while a wake is open, emit and done."""

import asyncio
from types import SimpleNamespace

import pytest
from test_scheduler import Harness, const, echo

from app.engine.graph import Edge, Node, Workflow
from app.engine.scheduler import Scheduler
from app.nodes.base import Port
from app.nodes.builtin.operator import Operator


class OperatorHarness(Harness):
    def __init__(self):
        super().__init__()
        self.registry.register(Operator())

    def scheduler(self, nodes, edges, configs=None, **kw):
        configs = configs or {}
        wf = Workflow(
            name="T",
            slug="t",
            nodes=[Node(id=i, type=t, config=configs.get(i, {})) for i, t in nodes],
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


async def until(cond):
    async with asyncio.timeout(2):  # fail instead of hanging
        while not cond():
            await asyncio.sleep(0)


@pytest.fixture
def h():
    h = OperatorHarness()
    h.add("goal", inputs=[Port("result", "any", required=False)], outputs=[Port("goal", "json")],
          fn=const(goal={"objective": "x"}))
    h.add("src", outputs=[Port("text", "text")], fn=const(text="hello"))
    h.add("echo", inputs=[Port("text", "text")], outputs=[Port("text", "text")], fn=echo)
    return h


OP = {"op": {"inputs": ["brief"], "outputs": ["answer"]}}


async def test_arrival_wakes_operator_and_run_waits(h):
    s = h.scheduler([("g", "goal"), ("a", "src"), ("op", "operator")], [("a", "text", "op", "brief")],
                    configs=OP)
    run = asyncio.create_task(s.run())
    await until(lambda: any(e[0] == "operator_woken" for e in h.events))
    assert s.status == "waiting"
    woken = h.of_type("operator_woken")[0]
    assert woken[1] == {"port": "brief", "value": "hello"}
    assert woken[2] == "op" and woken[3] == 1
    await asyncio.sleep(0.01)
    assert not run.done()
    s.operator_done()
    assert await asyncio.wait_for(run, 2) == "completed"
    types = [e[0] for e in h.events]
    assert types.index("operator_done") < types.index("run_finished")
    assert h.fired("op") == []  # the operator node type is never run


async def test_emit_drives_downstream(h):
    s = h.scheduler(
        [("g", "goal"), ("a", "src"), ("op", "operator"), ("b", "echo")],
        [("a", "text", "op", "brief"), ("op", "answer", "b", "text")],
        configs=OP,
    )
    run = asyncio.create_task(s.run())
    await until(lambda: h.of_type("operator_woken"))
    await s.emit_output("answer", "x")
    assert await asyncio.wait_for(run, 2) == "completed"
    assert h.fired("b") == [("b", 1, {"text": "x"})]
    assert ("operator_emitted", {"port": "answer", "value": "x"}, "op", 1) in h.events
    assert h.of_type("operator_done") == []


async def test_emit_unknown_port_raises_keyerror(h):
    s = h.scheduler([("g", "goal"), ("a", "src"), ("op", "operator")], [("a", "text", "op", "brief")],
                    configs=OP)
    run = asyncio.create_task(s.run())
    await until(lambda: h.of_type("operator_woken"))
    with pytest.raises(KeyError):
        await s.emit_output("brief", "x")  # an input port, not an output
    assert s.status == "waiting"
    s.operator_done()
    assert await asyncio.wait_for(run, 2) == "completed"
    with pytest.raises(RuntimeError, match="run finished"):
        await s.emit_output("answer", "late")


async def test_operator_without_inputs_is_not_a_source(h):
    s = h.scheduler([("g", "goal"), ("op", "operator"), ("b", "echo")], [("op", "answer", "b", "text")],
                    configs={"op": {"outputs": ["answer"]}})
    assert await asyncio.wait_for(s.run(), 2) == "completed"
    assert h.of_type("operator_woken") == []
    assert h.fired("b") == []


async def test_two_arrivals_are_two_wakes(h):
    s = h.scheduler(
        [("g", "goal"), ("a", "src"), ("op", "operator"), ("b", "echo")],
        [("a", "text", "op", "brief"), ("op", "answer", "b", "text"), ("b", "text", "op", "brief")],
        configs=OP,
    )
    run = asyncio.create_task(s.run())
    await until(lambda: len(h.of_type("operator_woken")) == 1)
    await s.emit_output("answer", "again")
    await until(lambda: len(h.of_type("operator_woken")) == 2)
    assert [e[3] for e in h.of_type("operator_woken")] == [1, 2]
    assert h.of_type("operator_woken")[1][1] == {"port": "brief", "value": "again"}
    assert s.status == "waiting"
    s.operator_done()
    assert await asyncio.wait_for(run, 2) == "completed"


async def test_stop_while_waiting_on_operator_ends_stopped(h):
    s = h.scheduler([("g", "goal"), ("a", "src"), ("op", "operator")], [("a", "text", "op", "brief")],
                    configs=OP)
    run = asyncio.create_task(s.run())
    await until(lambda: h.of_type("operator_woken"))
    assert s.status == "waiting"
    s.stop()
    assert await asyncio.wait_for(run, 2) == "stopped"
    assert s.status == "stopped"
    assert h.events[-1] == ("run_finished", {"status": "stopped"}, None, None)


async def test_emit_is_not_held_back_by_a_running_node(h):
    gate = asyncio.Event()

    async def slow(ctx, inputs):
        await gate.wait()
        return {}

    h.add("slow", outputs=[], fn=slow)
    s = h.scheduler(
        [("g", "goal"), ("a", "src"), ("z", "slow"), ("op", "operator"), ("b", "echo")],
        [("a", "text", "op", "brief"), ("op", "answer", "b", "text")],
        configs=OP,
    )
    run = asyncio.create_task(s.run())
    await until(lambda: h.of_type("operator_woken"))
    await s.emit_output("answer", "x")
    await until(lambda: h.fired("b"))  # b runs while z is still blocked
    gate.set()
    assert await asyncio.wait_for(run, 2) == "completed"


async def test_wake_arriving_during_an_emit_stays_open(h):
    slow_gate, store_gate = asyncio.Event(), asyncio.Event()

    async def slow(ctx, inputs):
        await slow_gate.wait()
        return {"text": "late"}

    async def store_value(nid, iteration, port, value):
        if port == "answer":
            await store_gate.wait()
        return value

    h.add("slow", outputs=[Port("text", "text")], fn=slow)
    s = h.scheduler(
        [("g", "goal"), ("a", "src"), ("z", "slow"), ("op", "operator")],
        [("a", "text", "op", "brief"), ("z", "text", "op", "brief")],
        configs=OP,
        store_value=store_value,
    )
    run = asyncio.create_task(s.run())
    await until(lambda: len(h.of_type("operator_woken")) == 1)
    emitting = asyncio.create_task(s.emit_output("answer", "x"))
    await asyncio.sleep(0)
    slow_gate.set()
    await until(lambda: len(h.of_type("operator_woken")) == 2)  # wake 2 lands mid-emit
    store_gate.set()
    await emitting
    await asyncio.sleep(0.01)
    assert s.status == "waiting"  # wake 2 is still open: not lost
    assert not run.done()
    s.operator_done()
    assert await asyncio.wait_for(run, 2) == "completed"


async def test_failure_while_waking_the_operator_is_explained(h):
    async def store_value(nid, iteration, port, value):
        if nid == "op":
            raise OSError("disk full")
        return value

    s = h.scheduler([("g", "goal"), ("a", "src"), ("op", "operator")], [("a", "text", "op", "brief")],
                    configs=OP, store_value=store_value)
    assert await asyncio.wait_for(s.run(), 2) == "failed"
    failed = h.of_type("node_failed")
    assert [(e[2], e[3]) for e in failed] == [("op", 1)]
    assert "disk full" in failed[0][1]["error"]


async def test_each_wake_is_answered_on_its_own(h):
    """Two values arrive before the operator answers: done for the first keeps the run
    waiting on the second; answering the second completes it."""
    s = h.scheduler(
        [("g", "goal"), ("a", "src"), ("b", "src"), ("op", "operator")],
        [("a", "text", "op", "x"), ("b", "text", "op", "y")],
        configs={"op": {"inputs": ["x", "y"], "outputs": ["answer"]}},
    )
    run = asyncio.create_task(s.run())
    await until(lambda: len(h.of_type("operator_woken")) == 2)
    assert s.status == "waiting"
    s.operator_done(iteration=1)
    await asyncio.sleep(0.05)
    assert not run.done() and s.status == "waiting"
    s.operator_done()  # the oldest open wake: iteration 2
    assert await run == "completed"
    assert [e[3] for e in h.of_type("operator_done")] == [1, 2]
