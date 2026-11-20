import pytest
from pydantic import BaseModel

from app.engine.boxes import (
    GROUP_TYPE, BoxInput, BoxOutput, InnerGraph, UnpackError, group, ungroup, unpack,
)
from app.engine.graph import Edge, Node, Position, Workflow
from app.nodes.base import NodeType, Port
from app.nodes.group import GroupNodeType
from app.nodes.registry import Registry


class _Empty(BaseModel):
    pass


class _T(NodeType):
    family = "test"
    Config = _Empty

    def __init__(self, name, inputs=(), outputs=()):
        self.name = name
        self.title = name
        self.inputs = list(inputs)
        self.outputs = list(outputs)

    async def run(self, ctx, inputs, config):
        raise AssertionError("grouping never runs a node")


@pytest.fixture
def registry():
    r = Registry()
    for t in (
        _T("src", outputs=[Port("text", "text")]),
        _T("load", inputs=[Port("path", "text")], outputs=[Port("image", "any")]),
        _T("prep", inputs=[Port("image", "any")], outputs=[Port("image", "any")]),
        _T("render", inputs=[Port("prompt", "text"), Port("reference", "any", required=False)],
           outputs=[Port("image", "any")]),
        _T("sink", inputs=[Port("image", "any")]),
        _T("llm", inputs=[Port("input", "text")], outputs=[Port("text", "text")]),
        _T("writer", inputs=[Port("files", "storage"), Port("text", "text")], outputs=[Port("text", "text")]),
        _T("storage", outputs=[Port("files", "storage")]),
        _T("loop", inputs=[Port("value", "any")], outputs=[Port("done", "any"), Port("retry", "any")]),
        _T("operator"),
        _T("goal", inputs=[Port("result", "any")]),
    ):
        r.register(t)
    r.register(GroupNodeType(r))
    return r


def edge(s, sp, t, tp, id=None, **kw):
    return Edge(id=id or f"{s}:{sp}->{t}:{tp}", source=s, source_port=sp, target=t, target_port=tp, **kw)


def node(id, type, x=0.0, y=0.0, **kw):
    return Node(id=id, type=type, position=Position(x=x, y=y), **kw)


def wf_of(nodes, edges):
    return Workflow(name="Flow", slug="flow", nodes=nodes, edges=edges)


def comfy_workflow() -> Workflow:
    """Two sources outside; load -> prep -> render inside; a sink outside."""
    return wf_of(
        [node("s1", "src", 0, 0), node("s2", "src", 0, 200),
         node("load", "load", 100, 0), node("prep", "prep", 200, 0), node("render", "render", 300, 200),
         node("out", "sink", 500, 0)],
        [edge("s1", "text", "render", "prompt", id="e1"),
         edge("s2", "text", "load", "path", id="e2"),
         edge("load", "image", "prep", "image", id="e3"),
         edge("prep", "image", "render", "reference", id="e4"),
         edge("render", "image", "out", "image", id="e5")],
    )


def by_id(wf: Workflow, nid: str) -> Node:
    return next(n for n in wf.nodes if n.id == nid)


def test_group_makes_one_box_with_crossing_wires_as_ports(registry):
    wf, box_id = group(comfy_workflow(), ["load", "prep", "render"], registry)

    assert box_id.startswith("group-")
    assert [n.id for n in wf.nodes] == ["s1", "s2", "out", box_id]
    box = by_id(wf, box_id)
    assert box.type == GROUP_TYPE
    assert box.title == "Group"
    assert box.position == Position(x=200, y=100)  # the selection's centre
    g = InnerGraph.model_validate(box.config)
    assert [n.id for n in g.nodes] == ["load", "prep", "render"]
    assert [n.position for n in g.nodes] == [Position(x=-100, y=-100), Position(x=0, y=-100),
                                             Position(x=100, y=100)]
    assert [e.id for e in g.edges] == ["e3", "e4"]
    assert g.inputs == [BoxInput(name="prompt", type="text", targets=[("render", "prompt")]),
                        BoxInput(name="path", type="text", targets=[("load", "path")])]
    assert g.outputs == [BoxOutput(name="image", type="any", node="render", port="image")]
    assert {(e.source, e.source_port, e.target, e.target_port) for e in wf.edges} == {
        ("s1", "text", box_id, "prompt"),
        ("s2", "text", box_id, "path"),
        (box_id, "image", "out", "image"),
    }
    assert registry.ports_for(GROUP_TYPE, box.config)[1] == [Port("image", "any")]

    titled, _ = group(comfy_workflow(), ["load", "prep"], registry, title="Loader")
    assert titled.nodes[-1].title == "Loader"


def test_crossing_port_names_get_a_suffix_on_a_clash(registry):
    wf = wf_of(
        [node("s1", "src"), node("s2", "src"), node("r1", "render"), node("r2", "render"),
         node("o1", "sink"), node("o2", "sink")],
        [edge("s1", "text", "r1", "prompt"), edge("s2", "text", "r2", "prompt"),
         edge("r1", "image", "o1", "image"), edge("r2", "image", "o2", "image")],
    )
    wf, box_id = group(wf, ["r1", "r2"], registry)
    g = InnerGraph.model_validate(by_id(wf, box_id).config)
    assert [i.name for i in g.inputs] == ["prompt", "prompt-2"]
    assert [o.name for o in g.outputs] == ["image", "image-2"]
    assert {(e.source, e.source_port, e.target, e.target_port) for e in wf.edges} == {
        ("s1", "text", box_id, "prompt"), ("s2", "text", box_id, "prompt-2"),
        (box_id, "image", "o1", "image"), (box_id, "image-2", "o2", "image"),
    }


def shared_workflow() -> Workflow:
    """s feeds two renders inside; the first render feeds two sinks outside."""
    return wf_of(
        [node("s", "src", 0, 0), node("r1", "render", 100, 0), node("r2", "render", 100, 100),
         node("o1", "sink", 300, 0), node("o2", "sink", 300, 100), node("o3", "sink", 300, 200)],
        [edge("s", "text", "r1", "prompt"), edge("s", "text", "r2", "prompt"),
         edge("r1", "image", "o1", "image", id="out1"), edge("r1", "image", "o2", "image", id="out2"),
         edge("r2", "image", "o3", "image")],
    )


def test_a_shared_outside_source_is_one_input_and_a_shared_inner_output_is_one_output(registry):
    wf, box_id = group(shared_workflow(), ["r1", "r2"], registry)
    g = InnerGraph.model_validate(by_id(wf, box_id).config)
    assert g.inputs == [BoxInput(name="prompt", type="text", targets=[("r1", "prompt"), ("r2", "prompt")])]
    assert g.outputs == [BoxOutput(name="image", type="any", node="r1", port="image"),
                         BoxOutput(name="image-2", type="any", node="r2", port="image")]
    assert sorted((e.source, e.source_port, e.target, e.target_port) for e in wf.edges) == sorted([
        ("s", "text", box_id, "prompt"),
        (box_id, "image", "o1", "image"), (box_id, "image", "o2", "image"),
        (box_id, "image-2", "o3", "image"),
    ])


def test_a_storage_node_in_the_selection_stays_outside_and_wired(registry):
    wf = wf_of(
        [node("st", "storage", 0, 0), node("s", "src", 0, 100), node("w", "writer", 100, 0),
         node("l", "llm", 200, 0)],
        [edge("st", "files", "w", "files"), edge("s", "text", "w", "text"), edge("w", "text", "l", "input")],
    )
    wf, box_id = group(wf, ["st", "w", "l"], registry)
    assert {n.id for n in wf.nodes} == {"st", "s", box_id}
    g = InnerGraph.model_validate(by_id(wf, box_id).config)
    assert [n.id for n in g.nodes] == ["w", "l"]
    assert g.inputs[0] == BoxInput(name="files", type="storage", targets=[("w", "files")])
    assert ("st", "files", box_id, "files") in {(e.source, e.source_port, e.target, e.target_port)
                                                for e in wf.edges}


def test_group_refuses_tool_wires_back_wires_and_never_inside_types(registry):
    def refusal(wf, ids):
        with pytest.raises(UnpackError) as exc:
            group(wf, ids, registry)
        return str(exc.value)

    base = [node("s", "src"), node("l1", "llm"), node("l2", "llm"), node("o", "sink")]
    plain = [edge("s", "text", "l1", "input"), edge("l1", "text", "l2", "input")]

    assert refusal(wf_of(base, plain), ["l1"]) == "select two or more nodes"
    assert refusal(wf_of([*base, node("st", "storage")], plain), ["l1", "st"]) == "select two or more nodes"

    tool = wf_of(base, [*plain, edge("o", "image", "l1", "tools", id="t1", kind="tool")])
    assert refusal(tool, ["l1", "l2"]) == "a tool wire crosses the selection: t1"

    back = wf_of(base, [*plain, edge("l2", "text", "s", "x", id="b1", back=True)])
    assert refusal(back, ["l1", "l2"]) == "a loop's back wire crosses the selection: b1"

    retry = wf_of([*base, node("lp", "loop")], [*plain, edge("lp", "retry", "l1", "input", id="r1")])
    assert refusal(retry, ["l1", "l2"]) == "a loop's back wire crosses the selection: r1"

    for nid, ntype, title, copy in [
        ("op", "operator", "Boss", "Boss cannot go in a box"),
        ("goal", "goal", "", "goal cannot go in a box"),
        ("lp", "loop", "", "lp cannot go in a box"),
    ]:
        wf = wf_of([*base, node(nid, ntype, title=title)], plain)
        assert refusal(wf, ["l1", nid]) == copy


def test_group_lets_a_back_wire_to_the_operator_cross_and_keeps_its_mark(registry):
    # A tool and its review: the review's answer goes back to the Operator on a back wire.
    before = wf_of(
        [node("op", "operator"), node("l1", "llm"), node("l2", "llm")],
        [edge("op", "x", "l1", "input"), edge("l1", "text", "l2", "input"),
         edge("l2", "text", "op", "review", id="b1", back=True)])
    grouped, box_id = group(before, ["l1", "l2"], registry)
    g = InnerGraph.model_validate(by_id(grouped, box_id).config)
    assert g.outputs == [BoxOutput(name="text", type="text", node="l2", port="text")]
    out = next(e for e in grouped.edges if e.id == "b1")
    assert (out.source, out.source_port, out.target, out.target_port, out.back) == (box_id, "text", "op", "review", True)

    after = ungroup(grouped, box_id, registry)
    assert sorted(after.edges, key=lambda e: e.id) == sorted(before.edges, key=lambda e: e.id)

    # A run opens the box: the review's wire reaches the Operator as a back wire again.
    flat = unpack(grouped, registry).workflow
    assert {(e.source, e.target, e.target_port, e.back) for e in flat.edges if e.target == "op"} == {
        (f"{box_id}.l2", "op", "review", True)}


def test_ungroup_puts_the_nodes_back_wired_as_they_were(registry):
    for before, ids in [(comfy_workflow(), ["load", "prep", "render"]),
                        (shared_workflow(), ["r1", "r2"])]:
        grouped, box_id = group(before, ids, registry)
        after = ungroup(grouped, box_id, registry)
        assert sorted(after.nodes, key=lambda n: n.id) == sorted(before.nodes, key=lambda n: n.id)
        assert sorted(after.edges, key=lambda e: e.id) == sorted(before.edges, key=lambda e: e.id)


def test_ungroup_renames_a_clashing_inner_node_and_its_wires(registry):
    grouped, box_id = group(comfy_workflow(), ["load", "prep", "render"], registry)
    grouped = grouped.model_copy(update={"nodes": [*grouped.nodes, node("prep", "prep", 900, 900)]})
    after = ungroup(grouped, box_id, registry)
    assert sorted(n.id for n in after.nodes) == ["load", "out", "prep", "prep-2", "render", "s1", "s2"]
    assert by_id(after, "prep-2").position == Position(x=200, y=0)
    wires = {(e.source, e.source_port, e.target, e.target_port) for e in after.edges}
    assert ("load", "image", "prep-2", "image") in wires
    assert ("prep-2", "image", "render", "reference") in wires
    assert len({e.id for e in after.edges}) == len(after.edges)


def test_ungroup_refuses_a_node_that_is_not_a_box(registry):
    with pytest.raises(UnpackError):
        ungroup(comfy_workflow(), "prep", registry)


def test_group_ports_mark_optional_inputs_not_required(registry):
    wf, box_id = group(comfy_workflow(), ["load", "prep", "render"], registry)
    inputs, _ = registry.ports_for(GROUP_TYPE, by_id(wf, box_id).config)
    assert inputs == [Port("prompt", "text", required=True), Port("path", "text", required=False)]


def test_a_group_never_runs_itself(registry):
    import asyncio
    with pytest.raises(RuntimeError, match="a group runs unpacked"):
        asyncio.run(registry.get(GROUP_TYPE).run(None, {}, None))


def test_ungroup_gives_a_renamed_nodes_crossing_wires_fresh_ids(registry):
    grouped, box_id = group(comfy_workflow(), ["load", "prep", "render"], registry)
    grouped = grouped.model_copy(update={"nodes": [*grouped.nodes, node("render", "render", 900, 900)]})
    # The wire into the box's prompt keeps the canvas id of its pre-group ends, as a canvas-made wire would.
    grouped = grouped.model_copy(update={"edges": [
        e.model_copy(update={"id": "s1:text->render:prompt"}) if e.id == "e1" else e for e in grouped.edges]})
    after = ungroup(grouped, box_id, registry)
    wire = next(e for e in after.edges if e.target == "render-2" and e.target_port == "prompt")
    assert wire.id == "s1:text->render-2:prompt"
    assert len({e.id for e in after.edges}) == len(after.edges)


def test_group_then_ungroup_keeps_fractional_positions_exactly(registry):
    wf = wf_of(
        [node("s", "src", 0.3, 0.1), node("l", "load", 100.5, 33.25), node("p", "prep", 233.7, 71.9),
         node("o", "sink", 400.1, 0.7)],
        [edge("s", "text", "l", "path"), edge("l", "image", "p", "image"), edge("p", "image", "o", "image")],
    )
    grouped, box_id = group(wf, ["l", "p"], registry)
    box = by_id(grouped, box_id)
    assert box.position.x == int(box.position.x) and box.position.y == int(box.position.y)
    after = ungroup(grouped, box_id, registry)
    assert sorted(after.nodes, key=lambda n: n.id) == sorted(wf.nodes, key=lambda n: n.id)
