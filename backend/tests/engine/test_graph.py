import pytest
from pydantic import BaseModel

from app.engine.graph import (
    Edge,
    Node,
    Workflow,
    back_edge_ports,
    goal_node,
    slugify,
    validate,
)
from app.nodes.base import NodeType, Port
from app.nodes.registry import Registry


class _Empty(BaseModel):
    pass


def _make(type_name, inputs=(), outputs=()):
    cls = type(
        f"T_{type_name}",
        (NodeType,),
        {
            "family": "test",
            "name": type_name,
            "title": type_name,
            "inputs": list(inputs),
            "outputs": list(outputs),
            "Config": _Empty,
        },
    )
    return cls()


@pytest.fixture
def registry():
    r = Registry()
    r.register(_make("goal", outputs=[Port("goal", "json")]))
    r.register(_make("src", outputs=[Port("text", "text")]))
    r.register(
        _make("sink", inputs=[Port("text", "text"), Port("fb", "text", required=False)])
    )
    r.register(
        _make(
            "loop",
            inputs=[Port("value", "any")],
            outputs=[Port("done", "any"), Port("retry", "any")],
        )
    )
    r.register(_make("num", outputs=[Port("n", "number")]))
    r.register(_make("operator"))
    return r


def wf(nodes, edges):
    return Workflow(
        name="T",
        slug="t",
        nodes=[Node(id=i, type=t) for i, t in nodes]
        + [Node(id="operator", type="operator")],  # exactly one, so only operator tests vary it
        edges=[
            Edge(id=f"e{k}", source=s, source_port=sp, target=t, target_port=tp)
            for k, (s, sp, t, tp) in enumerate(edges)
        ],
    )


def test_valid_workflow_no_issues(registry):
    w = wf(
        [("g", "goal"), ("s", "src"), ("k", "sink")],
        [("s", "text", "k", "text")],
    )
    out, issues = validate(w, registry)
    assert issues == []
    assert out == w


def test_unknown_type_is_error(registry):
    w = wf([("g", "goal"), ("x", "nope")], [])
    _, issues = validate(w, registry)
    assert any(i.level == "error" and i.node_id == "x" for i in issues)


def test_edge_to_missing_port_is_warning_and_dropped(registry):
    w = wf(
        [("g", "goal"), ("s", "src"), ("k", "sink")],
        [("s", "text", "k", "text"), ("s", "text", "k", "ghost")],
    )
    out, issues = validate(w, registry)
    warnings = [i for i in issues if i.level == "warning"]
    assert len(warnings) == 1 and warnings[0].edge_id == "e1"
    assert [e.id for e in out.edges] == ["e0"]
    assert len(w.edges) == 2  # input not mutated


def test_type_mismatch_is_error(registry):
    w = wf(
        [("g", "goal"), ("n", "num"), ("k", "sink")],
        [("n", "n", "k", "text")],
    )
    _, issues = validate(w, registry)
    assert any(i.level == "error" and i.edge_id == "e0" for i in issues)


def test_any_matches_everything(registry):
    w = wf(
        [("g", "goal"), ("n", "num"), ("l", "loop")],
        [("n", "n", "l", "value")],
    )
    _, issues = validate(w, registry)
    assert issues == []


def test_goal_required_exactly_once(registry):
    _, none = validate(wf([("s", "src")], []), registry)
    assert any(i.level == "error" for i in none)
    two = wf([("g1", "goal"), ("g2", "goal")], [])
    _, issues = validate(two, registry)
    assert any(i.level == "error" for i in issues)
    with pytest.raises(ValueError):
        goal_node(two)
    assert goal_node(wf([("g", "goal")], [])).id == "g"


def test_duplicate_id_and_missing_node_and_port_already_connected(registry):
    w = wf([("g", "goal"), ("g", "src")], [])
    _, issues = validate(w, registry)
    assert any(i.level == "error" and "duplicate" in i.message for i in issues)
    w = wf([("g", "goal")], [("g", "goal", "zz", "text")])
    _, issues = validate(w, registry)
    assert any(i.level == "error" and i.edge_id == "e0" for i in issues)
    w = wf(
        [("g", "goal"), ("a", "src"), ("b", "src"), ("k", "sink")],
        [("a", "text", "k", "text"), ("b", "text", "k", "text")],
    )
    _, issues = validate(w, registry)
    assert any(i.message == "port already connected" for i in issues)


def test_back_edge_ports_detects_loop_retry(registry):
    w = wf(
        [("g", "goal"), ("s", "src"), ("l", "loop"), ("k", "sink")],
        [("s", "text", "l", "value"), ("l", "retry", "k", "fb"), ("l", "done", "k", "text")],
    )
    assert back_edge_ports(w, registry) == {("k", "fb")}
    w.edges[0].back = True
    assert back_edge_ports(w, registry) == {("k", "fb"), ("l", "value")}


def test_slugify():
    assert slugify("My Flow!") == "my-flow"


def test_back_edge_does_not_count_toward_fan_in(registry):
    w = wf(
        [("g", "goal"), ("s", "src"), ("l", "loop"), ("k", "sink")],
        [("s", "text", "k", "text"), ("l", "retry", "k", "text")],
    )
    _, issues = validate(w, registry)
    assert [i for i in issues if i.level == "error"] == []
    w.edges[0].back = False
    w2 = wf(
        [("g", "goal"), ("a", "src"), ("b", "src"), ("l", "loop"), ("k", "sink")],
        [("a", "text", "k", "text"), ("b", "text", "k", "text"), ("l", "retry", "k", "text")],
    )
    _, issues = validate(w2, registry)
    assert [i.message for i in issues if i.level == "error"] == ["port already connected"]


def test_node_notes_roundtrip():
    node = Node(id="a", type="t", notes="remember to tune the prompt")
    assert Node.model_validate(node.model_dump()).notes == "remember to tune the prompt"
    assert Node(id="b", type="t").notes == ""


def _op_registry():
    from app.nodes.builtin import register_builtin

    reg = Registry()
    register_builtin(reg)
    return reg


def _goal():
    return Node(id="goal", type="goal")


def test_validate_requires_exactly_one_operator():
    reg = _op_registry()
    for nodes, found in (
        ([_goal()], 0),
        ([_goal(), Node(id="o1", type="operator"), Node(id="o2", type="operator")], 2),
    ):
        _, issues = validate(Workflow(name="x", slug="x", nodes=nodes, edges=[]), reg)
        msgs = [i for i in issues if i.message == f"expected exactly one operator node, found {found}"]
        assert len(msgs) == 1 and msgs[0].level == "error" and msgs[0].node_id is None


def test_validate_one_operator_ok():
    wf = Workflow(name="x", slug="x", nodes=[_goal(), Node(id="operator", type="operator")], edges=[])
    _, issues = validate(wf, _op_registry())
    assert not [i for i in issues if "operator" in i.message]
