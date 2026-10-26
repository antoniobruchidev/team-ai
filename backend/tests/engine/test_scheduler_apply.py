"""Applying a new graph to a live run: rebuilt at the next launch cycle."""

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import BaseModel
from test_scheduler import Harness, const, echo

from app.engine.graph import Edge, Node, Workflow
from app.engine.scheduler import Scheduler
from app.nodes.base import NodeType, Port


class _SuffixConfig(BaseModel):
    suffix: str = ""


class _Suffix(NodeType):
    """Appends its config suffix to the text input."""

    family = "test"
    name = "suffix"
    title = "suffix"
    inputs = [Port("text", "text")]
    outputs = [Port("text", "text")]
    Config = _SuffixConfig

    def __init__(self, calls):
        self.calls = calls

    async def run(self, ctx, inputs, config):
        self.calls.append((ctx.node_id, ctx.iteration, dict(inputs)))
        return {"text": inputs["text"] + config.suffix}


def workflow(nodes, edges, configs=None):
    configs = configs or {}
    return Workflow(
        name="T",
        slug="t",
        nodes=[Node(id=i, type=t, config=configs.get(i, {})) for i, t in nodes],
        edges=[
            Edge(id=f"e{s}.{sp}-{t}.{tp}", source=s, source_port=sp, target=t, target_port=tp)
            for s, sp, t, tp in edges
        ],
    )


def scheduler(h, wf, **kw):
    return Scheduler(
        wf,
        h.registry,
        lambda node_id, iteration: SimpleNamespace(node_id=node_id, iteration=iteration),
        h.emit,
        **kw,
    )


async def until(cond):
    async with asyncio.timeout(2):  # fail instead of hanging
        while not cond():
            await asyncio.sleep(0)


@pytest.fixture
def h():
    h = Harness()
    h.add("goal", inputs=[Port("result", "any", required=False)], outputs=[Port("goal", "json")],
          fn=const(goal={"objective": "x"}))
    h.add("src", outputs=[Port("text", "text")], fn=const(text="hello"))
    h.add("echo", inputs=[Port("text", "text")], outputs=[Port("text", "text")], fn=echo)
    h.registry.register(_Suffix(h.calls))
    return h


def gate(h, name, outputs):
    """A node type that echoes its text input once its asyncio.Event is set."""
    release = asyncio.Event()

    async def fn(ctx, inputs):
        await release.wait()
        return outputs(ctx, inputs)

    h.add(name, inputs=[Port("text", "text")],
          outputs=[Port("text", "text"), Port("retry", "any"), Port("done", "any")], fn=fn)
    return release


LOOP_NODES = [("g", "goal"), ("a", "src"), ("x", "suffix"), ("l", "loop")]
LOOP_EDGES = [("a", "text", "x", "text"), ("x", "text", "l", "text"),
              ("l", "retry", "x", "text"), ("l", "done", "g", "result")]


async def test_apply_changes_config_at_next_firing(h):
    # loop: src -> suffix -> loop(retry back to suffix), done on iteration 3.
    release = gate(h, "loop", lambda ctx, inputs: (
        {"done": inputs["text"]} if ctx.iteration >= 3 else {"retry": inputs["text"]}
    ))
    s = scheduler(h, workflow(LOOP_NODES, LOOP_EDGES, {"x": {"suffix": "+old"}}))
    run = asyncio.create_task(s.run())
    await until(lambda: any(e[0] == "node_started" and e[2] == "l" for e in h.events))
    s.apply(workflow(LOOP_NODES, LOOP_EDGES, {"x": {"suffix": "+new"}}))
    release.set()
    assert await asyncio.wait_for(run, 2) == "completed"
    outs = [e[1]["outputs"]["text"] for e in h.of_type("node_finished") if e[2] == "x"]
    assert outs == ["hello+old", "hello+old+new", "hello+old+new+new"]
    assert s.goal_result == "hello+old+new+new"
    assert [c[1] for c in h.fired("a")] == [1]  # existing sources do not re-fire


async def test_apply_new_source_fires_once(h):
    release = gate(h, "slow", lambda ctx, inputs: {"text": inputs["text"]})
    nodes = [("g", "goal"), ("a", "src"), ("b", "slow")]
    edges = [("a", "text", "b", "text")]
    s = scheduler(h, workflow(nodes, edges))
    run = asyncio.create_task(s.run())
    await until(lambda: any(e[0] == "node_started" and e[2] == "b" for e in h.events))
    s.apply(workflow([*nodes, ("c", "src"), ("d", "echo")], [*edges, ("c", "text", "d", "text")]))
    release.set()
    assert await asyncio.wait_for(run, 2) == "completed"
    assert h.fired("c") == [("c", 1, {})]
    assert h.fired("d") == [("d", 1, {"text": "hello"})]
    assert [c[1] for c in h.fired("a")] == [1]
    assert [c[1] for c in h.fired("g")] == [1]


async def test_apply_removed_running_node_outputs_are_dropped(h):
    release = gate(h, "slow", lambda ctx, inputs: {"text": inputs["text"]})
    s = scheduler(h, workflow(
        [("g", "goal"), ("a", "src"), ("b", "slow"), ("c", "echo")],
        [("a", "text", "b", "text"), ("b", "text", "c", "text")],
    ))
    run = asyncio.create_task(s.run())
    await until(lambda: any(e[0] == "node_started" and e[2] == "b" for e in h.events))
    s.apply(workflow([("g", "goal"), ("a", "src"), ("c", "echo")], [("a", "text", "c", "text")]))
    await asyncio.sleep(0.01)  # let the loop rebuild while b is still running
    release.set()
    assert await asyncio.wait_for(run, 2) == "completed"
    assert ("node_finished", {"outputs": {"text": "hello"}}, "b", 1) in h.events  # b finishes
    assert h.fired("c") == []  # c's input edge is new; nothing new arrived on it
    assert h.of_type("node_failed") == []


async def test_apply_removed_node_before_its_run_starts_is_not_a_failure(h):
    """A removed node whose task has not reached run() yet still runs with its own type."""
    release = gate(h, "slow", lambda ctx, inputs: {"text": inputs["text"]})
    s = scheduler(
        h,
        workflow([("g", "goal"), ("a", "src"), ("b", "slow"), ("c", "echo")],
                 [("a", "text", "b", "text"), ("a", "text", "c", "text")]),
        concurrency=1,
    )
    run = asyncio.create_task(s.run())
    await until(lambda: any(e[0] == "node_started" and e[2] == "b" for e in h.events))
    # c has been launched and waits on the semaphore; remove it.
    await until(lambda: "c" in s._running)
    s.apply(workflow([("g", "goal"), ("a", "src"), ("b", "slow")], [("a", "text", "b", "text")]))
    await asyncio.sleep(0.01)
    release.set()
    assert await asyncio.wait_for(run, 2) == "completed"
    assert h.of_type("node_failed") == []


async def test_apply_wakes_a_run_waiting_on_step(h):
    s = scheduler(h, workflow([("g", "goal"), ("a", "src")], []))
    s.set_step_mode(True)
    run = asyncio.create_task(s.run())
    await until(lambda: s.status == "paused")
    s.apply(workflow([("g", "goal"), ("a", "src"), ("c", "src")], []))
    # rebuilt, then paused again for a real step
    await until(lambda: s._pending_apply is None and s.status == "paused")
    assert h.calls == []
    s.set_step_mode(False)
    assert await asyncio.wait_for(run, 2) == "completed"
    assert sorted(c[0] for c in h.calls) == ["a", "c", "g"]


async def test_apply_while_a_node_runs_in_step_mode_grants_no_step(h):
    release = asyncio.Event()

    async def slow_source(ctx, inputs):
        await release.wait()
        return {"text": "hi"}

    h.add("slowsrc", outputs=[Port("text", "text")], fn=slow_source)
    wf = workflow([("g", "goal"), ("s", "slowsrc"), ("c", "echo")], [("s", "text", "c", "text")])
    s = scheduler(h, wf)
    s.set_step_mode(True)
    run = asyncio.create_task(s.run())
    await until(lambda: s.status == "paused")
    s.step()  # g
    await until(lambda: h.fired("g") and s.status == "paused")
    s.step()  # s, which blocks
    await until(lambda: h.fired("s"))
    s.apply(wf)
    await until(lambda: s._pending_apply is None)
    release.set()
    await until(lambda: s.status == "paused" and not s._tasks)
    assert h.fired("c") == []  # c waits for a real step
    s.step()
    await until(lambda: h.fired("c"))
    s.set_step_mode(False)
    assert await asyncio.wait_for(run, 2) == "completed"
