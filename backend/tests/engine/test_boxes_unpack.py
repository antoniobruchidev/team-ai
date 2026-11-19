import pytest
from pydantic import BaseModel

from app.engine.boxes import BoxInput, BoxOutput, InnerGraph, UnpackError, optional_inputs, unpack
from app.engine.graph import Edge, Node, Workflow
from app.nodes.base import NodeType, Port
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
        raise AssertionError("unpacking never runs a node")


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
        _T("join", inputs=[Port("items", "text", many=True)], outputs=[Port("text", "text")]),
        _T("head", inputs=[Port("seed", "text"), Port("again", "text")], outputs=[Port("out", "text")]),
        _T("body", inputs=[Port("text", "text"), Port("extra", "text")], outputs=[Port("text", "text")]),
    ):
        r.register(t)
    return r


def edge(s, sp, t, tp):
    return Edge(id=f"{s}:{sp}->{t}:{tp}", source=s, source_port=sp, target=t, target_port=tp)


def comfy_graph() -> InnerGraph:
    """The ComfyUI shape: a reference chain feeds the render's optional reference port."""
    return InnerGraph(
        nodes=[Node(id="load_ref", type="load"), Node(id="prep", type="prep"),
               Node(id="render", type="render")],
        edges=[edge("load_ref", "image", "prep", "image"), edge("prep", "image", "render", "reference")],
        inputs=[BoxInput(name="prompt", targets=[("render", "prompt")]),
                BoxInput(name="reference", targets=[("load_ref", "path")])],
        outputs=[BoxOutput(name="image", node="render", port="image")],
    )


def box(id_, title, graph: InnerGraph) -> Node:
    return Node(id=id_, type="group", title=title, config=graph.model_dump())


def workflow(nodes, edges) -> Workflow:
    return Workflow(name="T", slug="t", nodes=nodes, edges=edges)


def test_a_workflow_without_boxes_is_unchanged(registry):
    wf = workflow([Node(id="s", type="src"), Node(id="k", type="load")], [edge("s", "text", "k", "path")])
    out = unpack(wf, registry)
    assert out.workflow == wf
    assert out.inputs == {} and out.outputs == {} and out.skipped == set()


def test_a_box_becomes_its_inner_nodes_with_path_ids_and_titles(registry):
    graph = InnerGraph(
        nodes=[Node(id="render", type="render")],
        edges=[],
        inputs=[BoxInput(name="prompt", targets=[("render", "prompt")])],
        outputs=[BoxOutput(name="image", node="render", port="image")],
    )
    wf = workflow(
        [Node(id="s", type="src"), box("b1", "Render", graph), Node(id="k", type="sink")],
        [edge("s", "text", "b1", "prompt"), edge("b1", "image", "k", "image")],
    )
    out = unpack(wf, registry)
    nodes = {n.id: n for n in out.workflow.nodes}
    assert set(nodes) == {"s", "b1.render", "k"}
    assert nodes["b1.render"].title == "Render › render"
    assert nodes["b1.render"].type == "render"
    assert out.workflow.edges == [edge("s", "text", "b1.render", "prompt"),
                                  edge("b1.render", "image", "k", "image")]
    assert out.inputs == {"b1": {"prompt": [("b1.render", "prompt")]}}
    assert out.outputs == {"b1": {"image": ("b1.render", "image")}}
    assert out.skipped == set()


def test_an_unwired_input_skips_the_steps_that_need_it_but_not_optional_ports(registry):
    wf = workflow(
        [Node(id="s", type="src"), box("b1", "Render", comfy_graph()), Node(id="k", type="sink")],
        [edge("s", "text", "b1", "prompt"), edge("b1", "image", "k", "image")],
    )
    out = unpack(wf, registry)
    assert out.skipped == {"b1.load_ref", "b1.prep"}
    assert {n.id for n in out.workflow.nodes} == {"s", "b1.render", "k"}
    assert out.workflow.edges == [edge("s", "text", "b1.render", "prompt"),
                                  edge("b1.render", "image", "k", "image")]


def test_an_output_that_needs_an_unwired_input_fails(registry):
    wf = workflow(
        [Node(id="s", type="src"), box("b1", "Render", comfy_graph()), Node(id="k", type="sink")],
        [edge("s", "text", "b1", "reference"), edge("b1", "image", "k", "image")],
    )
    with pytest.raises(UnpackError) as exc:
        unpack(wf, registry)
    assert str(exc.value) == "Render: input prompt is needed for output image"


def _nested() -> InnerGraph:
    return InnerGraph(
        nodes=[box("n", "Inner", comfy_graph())],
        edges=[],
        inputs=[BoxInput(name="prompt", targets=[("n", "prompt")]),
                BoxInput(name="reference", targets=[("n", "reference")])],
        outputs=[BoxOutput(name="image", node="n", port="image")],
    )


def test_skipping_spreads_into_a_nested_box(registry):
    wf = workflow(
        [Node(id="s", type="src"), box("o", "Outer", _nested()), Node(id="k", type="sink")],
        [edge("s", "text", "o", "prompt"), edge("o", "image", "k", "image")],
    )
    out = unpack(wf, registry)
    assert out.skipped == {"o.n.load_ref", "o.n.prep"}
    nodes = {n.id: n for n in out.workflow.nodes}
    assert set(nodes) == {"s", "o.n.render", "k"}
    assert nodes["o.n.render"].title == "Outer › Inner › render"
    assert out.workflow.edges == [edge("s", "text", "o.n.render", "prompt"),
                                  edge("o.n.render", "image", "k", "image")]
    assert out.inputs["o"] == {"prompt": [("o.n.render", "prompt")],
                               "reference": [("o.n.load_ref", "path")]}
    assert out.outputs["o.n"] == {"image": ("o.n.render", "image")}

    needs_prompt = workflow(
        [Node(id="s", type="src"), box("o", "Outer", _nested()), Node(id="k", type="sink")],
        [edge("s", "text", "o", "reference"), edge("o", "image", "k", "image")],
    )
    with pytest.raises(UnpackError) as exc:
        unpack(needs_prompt, registry)
    assert str(exc.value) == "Outer: input prompt is needed for output image"


def test_optional_inputs_are_derived(registry):
    assert optional_inputs(comfy_graph(), registry) == {"reference"}
    assert optional_inputs(_nested(), registry) == {"reference"}


def _join_box(*inputs: str, inner_wire: bool = False) -> InnerGraph:
    nodes = [Node(id="j", type="join")] + ([Node(id="s", type="src")] if inner_wire else [])
    return InnerGraph(
        nodes=nodes,
        edges=[edge("s", "text", "j", "items")] if inner_wire else [],
        inputs=[BoxInput(name=n, targets=[("j", "items")]) for n in inputs],
        outputs=[BoxOutput(name="text", node="j", port="text")],
    )


def _with_box(graph: InnerGraph, wired: list[str], title: str = "Join") -> Workflow:
    return workflow(
        [Node(id="s", type="src"), box("b1", title, graph), Node(id="k", type="load")],
        [edge("s", "text", "b1", n) for n in wired] + [edge("b1", "text", "k", "path")],
    )


def test_a_required_port_with_a_wire_left_keeps_its_node(registry):
    out = unpack(_with_box(_join_box("a", inner_wire=True), wired=[]), registry)
    assert out.skipped == set()
    assert {n.id for n in out.workflow.nodes} == {"s", "b1.j", "b1.s", "k"}
    assert optional_inputs(_join_box("a", inner_wire=True), registry) == {"a"}


def test_a_port_fed_by_two_inputs_is_lost_only_when_both_are_unwired(registry):
    out = unpack(_with_box(_join_box("a", "b"), wired=["b"]), registry)
    assert out.skipped == set()
    assert out.workflow.edges == [edge("s", "text", "b1.j", "items"), edge("b1.j", "text", "k", "path")]
    with pytest.raises(UnpackError) as exc:
        unpack(_with_box(_join_box("a", "b"), wired=[]), registry)
    assert str(exc.value) == "Join: input a is needed for output text"
    assert optional_inputs(_join_box("a", "b"), registry) == {"a", "b"}


def test_losing_a_back_edge_never_skips_a_node(registry):
    graph = InnerGraph(
        nodes=[Node(id="head", type="head"), Node(id="body", type="body")],
        edges=[edge("head", "out", "body", "text"),
               edge("body", "text", "head", "again").model_copy(update={"back": True})],
        inputs=[BoxInput(name="seed", targets=[("head", "seed")]),
                BoxInput(name="extra", targets=[("body", "extra")])],
        outputs=[BoxOutput(name="text", node="head", port="out")],
    )
    out = unpack(_with_box(graph, wired=["seed"], title="Loop"), registry)
    assert out.skipped == {"b1.body"}
    assert {n.id for n in out.workflow.nodes} == {"s", "b1.head", "k"}
    assert optional_inputs(graph, registry) == {"extra"}


def test_one_source_into_two_inputs_on_one_port_is_one_wire(registry):
    out = unpack(_with_box(_join_box("a", "b"), wired=["a", "b"]), registry)
    assert out.workflow.edges == [edge("s", "text", "b1.j", "items"), edge("b1.j", "text", "k", "path")]


def test_rewired_edges_with_one_id_get_a_suffix(registry):
    wf = _with_box(_join_box("a", "b"), wired=["a"])
    wf.edges.append(edge("s", "text", "b1", "b").model_copy(update={"back": True}))
    ids = [e.id for e in unpack(wf, registry).workflow.edges]
    assert ids == ["s:text->b1.j:items", "b1.j:text->k:path", "s:text->b1.j:items#2"]


def test_a_wire_to_a_box_port_that_does_not_exist_fails(registry):
    wf = _with_box(_join_box("a"), wired=["a", "nope"])
    with pytest.raises(UnpackError) as exc:
        unpack(wf, registry)
    assert str(exc.value) == "Join: no port nope"
    wf = _with_box(_join_box("a"), wired=["a"])
    wf.edges.append(edge("b1", "gone", "k", "path"))
    with pytest.raises(UnpackError) as exc:
        unpack(wf, registry)
    assert str(exc.value) == "Join: no port gone"
