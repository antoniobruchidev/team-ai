import asyncio
from types import SimpleNamespace

import pytest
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


async def _src(ctx, inputs):
    return {"text": "hello"}


async def _echo(ctx, inputs):
    return {"text": inputs["text"]}


async def _ask(ctx, inputs):
    return {"text": await ctx.scheduler.wait_input(ctx.node_id, "name?", {"type": "string"})}


class Harness:
    def __init__(self):
        self.registry = Registry()
        text = Port("text", "text")
        self.registry.register(_T("src", [], [text], _src))
        self.registry.register(_T("echo", [text], [text], _echo))
        self.registry.register(_T("ask", [], [text], _ask))
        self.events = []
        self.seen = asyncio.Event()

    async def emit(self, type_, payload, node_id, iteration):
        await asyncio.sleep(0)  # behave like a real (suspending) event sink
        self.events.append((type_, payload, node_id, iteration))
        self.seen.set()

    def scheduler(self, nodes, edges):
        wf = Workflow(
            name="T",
            slug="t",
            nodes=[Node(id=i, type=t) for i, t in nodes],
            edges=[
                Edge(id=f"e{k}", source=s, source_port=sp, target=t, target_port=tp)
                for k, (s, sp, t, tp) in enumerate(edges)
            ],
        )
        holder = {}
        s = Scheduler(
            wf,
            self.registry,
            lambda nid, it: SimpleNamespace(node_id=nid, iteration=it, scheduler=holder["s"]),
            self.emit,
        )
        holder["s"] = s
        return s

    def of_type(self, type_):
        return [e for e in self.events if e[0] == type_]

    async def until(self, cond):
        async with asyncio.timeout(2):  # fail instead of hanging
            while not cond():
                self.seen.clear()
                await self.seen.wait()


async def _yield_until(cond, rounds=200):
    """Yield to the event loop (no wall-clock sleeps) until cond() holds."""
    for _ in range(rounds):
        if cond():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached")


@pytest.fixture
def h():
    return Harness()


async def test_wait_input_blocks_until_provided_and_emits_events(h):
    s = h.scheduler([("q", "ask"), ("e", "echo")], [("q", "text", "e", "text")])
    with pytest.raises(KeyError):
        s.provide_input("q", "too early")
    run = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_waiting_input"))
    assert h.of_type("node_waiting_input") == [
        ("node_waiting_input", {"prompt": "name?", "schema": {"type": "string"}}, "q", 1)
    ]
    assert s.status == "waiting"
    assert h.of_type("node_finished") == []

    s.provide_input("q", "bob")
    assert await run == "completed"
    assert s.status == "completed"
    assert h.of_type("node_input_received") == [("node_input_received", {"value": "bob", "by": "owner"}, "q", 1)]
    assert ("node_finished", {"outputs": {"text": "bob"}}, "e", 1) in h.events
    with pytest.raises(KeyError):
        s.provide_input("q", "too late")


async def test_step_mode_pauses_after_each_node(h):
    s = h.scheduler([("a", "src"), ("b", "echo"), ("c", "echo")],
                    [("a", "text", "b", "text"), ("b", "text", "c", "text")])
    s.set_step_mode(True)
    run = asyncio.create_task(s.run())
    finished = lambda: [e[2] for e in h.of_type("node_finished")]  # noqa: E731

    await _yield_until(lambda: s.status == "paused")
    assert h.of_type("node_started") == []

    s.step()
    await h.until(lambda: finished() == ["a"])
    await _yield_until(lambda: s.status == "paused")
    s.step()
    await h.until(lambda: finished() == ["a", "b"])
    await _yield_until(lambda: s.status == "paused")

    assert finished() == ["a", "b"]
    assert [e[2] for e in h.of_type("node_started")] == ["a", "b"]
    assert not run.done()

    s.step()
    assert await run == "completed"
    assert finished() == ["a", "b", "c"]


async def test_stop_while_waiting_returns_stopped(h):
    s = h.scheduler([("q", "ask"), ("e", "echo")], [("q", "text", "e", "text")])
    run = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_waiting_input"))
    s.stop()
    assert await run == "stopped"
    assert s.status == "stopped"
    assert h.of_type("node_failed") == []
    assert h.of_type("node_input_received") == []
    with pytest.raises(KeyError):
        s.provide_input("q", "late")


async def test_stop_while_paused_returns_stopped(h):
    s = h.scheduler([("a", "src"), ("b", "echo")], [("a", "text", "b", "text")])
    s.set_step_mode(True)
    run = asyncio.create_task(s.run())
    await _yield_until(lambda: s.status == "paused")
    s.stop()
    assert await run == "stopped"
    assert h.of_type("node_started") == []
    assert h.events[-1] == ("run_finished", {"status": "stopped"}, None, None)


async def test_stop_reason_reaches_run_finished(h):
    s = h.scheduler([("q", "ask"), ("e", "echo")], [("q", "text", "e", "text")])
    run = asyncio.create_task(s.run())
    await h.until(lambda: h.of_type("node_waiting_input"))
    s.stop("guard:x")
    s.stop("later")  # the first reason wins
    assert await run == "stopped"
    assert h.events[-1] == ("run_finished", {"status": "stopped", "reason": "guard:x"}, None, None)
