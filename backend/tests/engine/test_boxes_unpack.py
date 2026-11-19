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
