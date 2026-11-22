"""Runs unpack their boxes: inner nodes run under path ids and keep their gates, mounts and logs."""
import asyncio

import pytest
from pydantic import BaseModel

import app.sandbox
from sandbox_fake import RecordingSandbox, _keys
from app.config import Settings
from app.engine.boxes import BoxInput, BoxOutput, InnerGraph, unpack
from app.engine.codegate import CodeGate, node_texts
from app.engine.graph import Edge, Node, Workflow, validate
from app.engine.runner import CODE_WAITS, RunManager, RunNotLive
from app.nodes.base import NodeType, Port
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.sandbox import Mount
from app.store.runs import RunStore


class InsideRecording(RecordingSandbox):
    """Records spawns and shows code the inside path, as the real sandbox does."""

    def path_inside(self, mount: Mount) -> str:
        return mount.inside


class FakeEscalations:
    def __init__(self):
        self.opened = []

    async def open(self, slug, text, run_id=None, *, kind="page", ref=None):
        self.opened.append({"text": text, "kind": kind, "ref": ref})
        return len(self.opened)

    async def close_ref(self, kind, ref, via):
        pass


@pytest.fixture
def settings(tmp_path):
    (tmp_path / "tokens").mkdir()
    return Settings(data_dir=tmp_path / "data", tokens_dir=tmp_path / "tokens")


@pytest.fixture
async def manager(tmp_path, settings):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    r = Registry()
    register_builtin(r)
    m = RunManager(r, s, Catalog(Settings().models_yaml), _keys())
    m.settings = settings
    g = CodeGate()
    await g.load(s)
    m.code_gate = g
    m.escalations = FakeEscalations()
    yield m
    await m.shutdown()
    await s.close()


def edge(s, sp, t, tp):
    return Edge(id=f"{s}:{sp}->{t}:{tp}", source=s, source_port=sp, target=t, target_port=tp)


def py(id_, code, *, title="", inputs=("input",), storage=(), effect="read"):
    return Node(id=id_, type="python_code", title=title,
                config={"code": code, "inputs": list(inputs), "storage": list(storage), "effect": effect})


def box(id_, title, graph: InnerGraph) -> Node:
    return Node(id=id_, type="group", title=title, config=graph.model_dump(mode="json"))


def one_step_box(inner: Node, *, port="input", type_="any") -> Node:
    """A box `b1` titled Box: input `input` feeds `inner`, output `result` is its result."""
    return box("b1", "Box", InnerGraph(
        nodes=[inner], edges=[],
        inputs=[BoxInput(name="input", type=type_, targets=[(inner.id, port)])],
        outputs=[BoxOutput(name="result", node=inner.id, port="result")],
    ))


def flow(inner: Node) -> Workflow:
    """goal <- b1 <- src: the text "hi" goes through the box to the goal."""
    return Workflow(
        name="Flow", slug="flow",
        nodes=[Node(id="goal", type="goal", config={"objective": "o"}),
               Node(id="src", type="text", config={"text": "hi"}),
               one_step_box(inner)],
        edges=[edge("src", "text", "b1", "input"), edge("b1", "result", "goal", "result")],
    )


async def approve(manager, wf):
    """What an owner's save approves: the texts the code gate reads from the saved workflow."""
    await manager.code_gate.approve_workflow(wf, manager.registry, "owner")


async def approve_seeded(manager, wf, wired):
    """A box whose inputs the run seeds (a test) unpacks only with them counted as wired."""
    unpacked = unpack(wf, manager.registry, wired=wired).workflow
    await manager.code_gate.approve([t for _, ts in node_texts(unpacked, manager.registry) for t in ts], "owner")


async def until(pred, timeout=10.0):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


async def finished(manager, run_id):
    await until(lambda: not manager.is_live(run_id))
    return await manager.run_store.get_run(run_id), await manager.run_store.events(run_id)


async def test_a_run_with_a_box_runs_its_inner_nodes_and_logs_them_by_path(manager):
    wf = flow(py("render", "print('drawing')\nresult = inputs['input'] + '!'"))
    await approve(manager, wf)
    record = await manager.start(wf)
    run, events = await finished(manager, record.id)
    assert run.status == "completed" and run.goal_result == "hi!"
    [done] = [e for e in events if e.type == "node_finished" and e.node_id == "b1.render"]
    assert done.payload == {"outputs": {"result": "hi!"}}
    assert any(e.type == "log" and e.node_id == "b1.render" and "drawing" in e.payload["message"] for e in events)
    assert not any(e.node_id == "b1" for e in events)
    # The snapshot is the unpacked graph; the box maps are kept with the run.
    assert [n["id"] for n in run.workflow_snapshot["nodes"]] == ["goal", "src", "b1.render"]
    assert [n["title"] for n in run.workflow_snapshot["nodes"]][2] == "Box › render"
    assert run.boxes == {"b1": {"inputs": {"input": [["b1.render", "input"]]},
                                "outputs": {"result": ["b1.render", "result"]}}}


async def test_storage_wired_to_a_box_input_mounts_at_the_inner_node(manager, settings, monkeypatch):
    sb = InsideRecording()
    monkeypatch.setattr(app.sandbox, "_sandbox", sb)
    inner = py("save", "assert inputs['media'] == '/storage/media'\nresult = 1", inputs=(), storage=("media",))
    wf = Workflow(
        name="T", slug="t",
        nodes=[Node(id="s1", type="storage", config={"kind": "managed", "access": "read-write"}),
               one_step_box(inner, port="media", type_="storage"),
               Node(id="goal", type="goal", config={"objective": "o"})],
        edges=[edge("s1", "files", "b1", "input"), edge("b1", "result", "goal", "result")],
    )
    assert [i for i in validate(wf, manager.registry)[1] if i.level == "error" and i.node_id] == []
    await approve(manager, wf)
    record = await manager.start(wf)
    run, events = await finished(manager, record.id)
    assert [e.payload.get("error") for e in events if e.type == "node_failed"] == []
    assert run.status == "completed"
    host = settings.data_dir / "storage" / "t" / "s1"
    [call] = sb.calls
    assert call["mounts"] == [Mount(host.resolve(), "/storage/media", True)]


async def test_a_write_node_inside_a_box_still_asks_and_names_its_path(manager):
    wf = flow(py("send", "result = inputs['input'] + '!'", title="Send", effect="write"))
    await approve(manager, wf)
    record = await manager.start(wf)
    async with asyncio.timeout(10):
        while not (req := [e for e in await manager.run_store.events(record.id)
                           if e.type == "write_approval_requested"]):
            await asyncio.sleep(0.01)
    assert req[0].node_id == "b1.send"
    [page] = manager.escalations.opened
    assert page["text"].startswith("Flow: Box › Send wants to run.")
    await manager.decide_write(record.id, req[0].payload["approval_id"], True, None, "canvas")
    run, _ = await finished(manager, record.id)
    assert run.status == "completed" and run.goal_result == "hi!"


async def test_an_unapproved_code_node_inside_a_box_waits_for_its_code(manager):
    wf = flow(py("calc", "result = inputs['input'] + '?'"))
    record = await manager.start(wf)  # nothing approved
    run, events = await finished(manager, record.id)
    assert run.status == "failed"
    [failed] = [e for e in events if e.type == "node_failed"]
    assert failed.node_id == "b1.calc" and failed.payload["error"] == CODE_WAITS


async def test_inputs_for_a_box_seed_its_inner_nodes(manager):
    # a and b take the box input; c follows a. The box's input is wired nowhere: the inputs feed it.
    graph = InnerGraph(
        nodes=[py("a", "result = inputs['input'] + '1'"), py("b", "result = inputs['input'] + '2'"),
               py("c", "result = inputs['input'] + '3'")],
        edges=[edge("a", "result", "c", "input")],
        inputs=[BoxInput(name="input", targets=[("a", "input"), ("b", "input")])],
        outputs=[BoxOutput(name="out", node="c", port="result"), BoxOutput(name="side", node="b", port="result")],
    )
    wf = Workflow(name="Flow", slug="flow", nodes=[
        box("b1", "Box", graph), py("after", "result = inputs['input'] + '4'")],
        edges=[edge("b1", "out", "after", "input")])
    await approve_seeded(manager, wf, {("b1", "input")})
    with pytest.raises(ValueError, match="exactly one"):
        await manager.start(wf, inputs={"b1": {"input": "x"}, "after": {"input": "y"}})
    record = await manager.start(wf, inputs={"b1": {"input": "x"}})
    run, events = await finished(manager, record.id)
    assert run.status == "completed"
    outputs = {e.node_id: e.payload["outputs"]["result"] for e in events if e.type == "node_finished"}
    assert outputs == {"b1.a": "x1", "b1.b": "x2", "b1.c": "x13"}  # nothing after the box runs
    assert run.boxes["b1"]["outputs"] == {"out": ["b1.c", "result"], "side": ["b1.b", "result"]}


async def test_validate_reports_an_inner_issue_on_the_box(manager):
    bad = Node(id="render", type="python_code", config={"code": "result = 1", "lan": True})  # lan needs network
    wf = flow(bad)
    _, issues = validate(wf, manager.registry)
    errors = [(i.node_id, i.message) for i in issues if i.level == "error"]
    assert ("b1", "b1.render: invalid config: 1 error(s)") in errors
    assert not any(nid == "b1.render" for nid, _ in errors)


async def test_validate_reports_an_unpack_error_on_the_box(manager):
    graph = InnerGraph(
        nodes=[py("render", "result = inputs['input']")], edges=[],
        inputs=[BoxInput(name="input", targets=[("render", "input")])],
        outputs=[BoxOutput(name="result", node="render", port="result")],
    )
    wf = Workflow(name="Flow", slug="flow", nodes=[
        Node(id="goal", type="goal", config={"objective": "o"}), box("b1", "Box", graph)],
        edges=[edge("b1", "result", "goal", "result")])  # the box's input is wired nowhere
    # Saved as a warning: a box is added first and wired after (ticket 39). A run refuses it.
    _, issues = validate(wf, manager.registry)
    assert [(i.level, i.node_id, i.message) for i in issues if i.node_id == "b1"] == [
        ("warning", "b1", "Box: input input is needed for output result")]
    _, issues = validate(wf, manager.registry, for_run=True)
    assert [(i.level, i.node_id, i.message) for i in issues if i.node_id == "b1"] == [
        ("error", "b1", "Box: input input is needed for output result")]



async def test_a_live_edit_of_a_running_workflow_with_a_box_is_unpacked(manager):
    wf = flow(py("render", "result = inputs['input'] + '!'"))
    edited = flow(py("paint", "result = inputs['input'] + '?'"))
    await approve(manager, wf)
    await approve(manager, edited)
    record = await manager.start(wf, step=True)
    async with asyncio.timeout(10):
        while manager.overlay(await manager.run_store.get_run(record.id)).status != "paused":
            await asyncio.sleep(0.01)
    await manager.apply(record.id, edited, "owner")
    snapshot = (await manager.run_store.get_run(record.id)).workflow_snapshot
    assert [n["id"] for n in snapshot["nodes"]] == ["goal", "src", "b1.paint"]
    async with asyncio.timeout(10):
        while manager.is_live(record.id):
            try:
                await manager.step(record.id)
            except RunNotLive:
                break
            await asyncio.sleep(0.02)
    run, events = await finished(manager, record.id)
    assert run.status == "completed" and run.goal_result == "hi?"
    assert any(e.type == "node_finished" and e.node_id == "b1.paint" for e in events)
    assert run.boxes["b1"]["outputs"] == {"result": ["b1.paint", "result"]}


async def test_from_node_naming_a_box_reruns_its_entry_nodes(manager):
    graph = InnerGraph(
        nodes=[py("a", "result = inputs['input'] + '1'"), py("c", "result = inputs['input'] + '3'")],
        edges=[edge("a", "result", "c", "input")],
        inputs=[BoxInput(name="input", targets=[("a", "input")])],
        outputs=[BoxOutput(name="out", node="c", port="result")],
    )
    wf = Workflow(name="Flow", slug="flow", nodes=[
        Node(id="src", type="text", config={"text": "x"}), box("b1", "Box", graph),
        py("after", "result = inputs['input'] + '4'")],
        edges=[edge("src", "text", "b1", "input"), edge("b1", "out", "after", "input")])
    await approve(manager, wf)
    parent, _ = await finished(manager, (await manager.start(wf)).id)
    assert parent.status == "completed"
    record = await manager.start(wf, from_node="b1", parent_run_id=parent.id, continue_downstream=False)
    run, events = await finished(manager, record.id)
    assert run.status == "completed"
    outputs = {e.node_id: e.payload["outputs"]["result"] for e in events if e.type == "node_finished"}
    assert outputs == {"b1.a": "x1", "b1.c": "x13"}  # the box again, nothing before or after it


class _Blocks(NodeType):
    """A library-named type that runs until the run stops."""
    family = "library"
    name = "lib:x@1"
    title = "X"

    class Config(BaseModel):
        pass

    def ports(self, config):
        return [], [Port("result", "any")]

    async def run(self, ctx, inputs, config):
        await asyncio.Event().wait()


async def test_a_live_run_is_using_the_types_inside_its_boxes_and_the_box_type(manager):
    manager.registry.register(_Blocks())
    inner = Node(id="x", type="lib:x@1")
    wf = Workflow(name="Flow", slug="flow", nodes=[
        Node(id="goal", type="goal", config={"objective": "o"}),
        box("b1", "Box", InnerGraph(nodes=[inner], edges=[], inputs=[],
                                    outputs=[BoxOutput(name="result", node="x", port="result")]))],
        edges=[edge("b1", "result", "goal", "result")])
    record = await manager.start(wf)
    async with asyncio.timeout(10):
        while not any(e.type == "node_started" and e.node_id == "b1.x"
                      for e in await manager.run_store.events(record.id)):
            await asyncio.sleep(0.01)
    assert manager.live_using_type("lib:x@1") == [record.id]
    assert manager.live_using_type("group") == [record.id]
    assert manager.live_using_type("python_code") == []
    await manager.stop(record.id, "done")
    await finished(manager, record.id)


async def test_an_unpack_error_no_single_box_shows_goes_on_every_box(manager, monkeypatch):
    import app.engine.boxes as boxes

    real = boxes.unpack

    def fails_together(wf, registry, **kw):
        if sum(n.type == "group" for n in wf.nodes) > 1:
            raise boxes.UnpackError("the boxes clash")
        return real(wf, registry, **kw)

    monkeypatch.setattr(boxes, "unpack", fails_together)
    inner = py("render", "result = 1", inputs=())
    graph = InnerGraph(nodes=[inner], edges=[], inputs=[],
                       outputs=[BoxOutput(name="result", node="render", port="result")])
    wf = Workflow(name="Flow", slug="flow",
                  nodes=[box("b1", "One", graph), box("b2", "Two", graph)], edges=[])
    _, issues = validate(wf, manager.registry)
    assert [(i.node_id, i.message) for i in issues if i.node_id in ("b1", "b2")] == [
        ("b1", "the boxes clash"), ("b2", "the boxes clash")]
