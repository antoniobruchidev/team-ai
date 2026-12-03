from app.engine.boxes import GROUP_TYPE, SEP
from app.engine.graph import Edge, Workflow
from app.packager.trim import without_dangling_displays
from tests.packager.test_check import (  # noqa: F401 (fixtures)
    catalog, check, gate, node, registry, services, wf as check_wf,
)


def text(nid):
    return node(nid, "text", {"text": "hi"})


def display(nid):
    return node(nid, "display")


def edge(s, t, sp="text", tp="markdown"):
    return Edge(id=f"{s}-{t}", source=s, source_port=sp, target=t, target_port=tp)


def workflow(nodes, edges=()):
    return Workflow(name="T", slug="t", nodes=list(nodes), edges=list(edges))


def test_a_display_that_feeds_nothing_is_removed(registry):
    wf = workflow([text("t"), display("d")], [edge("t", "d")])
    out, gone = without_dangling_displays(wf, registry)
    assert [n.id for n in out.nodes] == ["t"] and out.edges == [] and gone == ["d"]
    assert [n.id for n in wf.nodes] == ["t", "d"]  # the owner's workflow is untouched
    assert len(wf.edges) == 1


def test_a_display_that_feeds_something_stays(registry):
    wf = workflow([text("t"), display("d"), text("u")],
                  [edge("t", "d"), edge("d", "u", "action", "text")])
    assert without_dangling_displays(wf, registry) == (wf, [])


def _group(inner_nodes, inner_edges, outputs=()):
    return node("g", GROUP_TYPE, {
        "nodes": [n.model_dump(mode="json") for n in inner_nodes],
        "edges": [e.model_dump(mode="json") for e in inner_edges],
        "inputs": [], "outputs": list(outputs)})


def test_a_display_inside_a_group_is_removed(registry):
    g = _group([text("a"), display("d")], [edge("a", "d")])
    wf = workflow([g])
    out, gone = without_dangling_displays(wf, registry)
    assert gone == [f"g{SEP}d"]
    inner = out.nodes[0].config
    assert [n["id"] for n in inner["nodes"]] == ["a"] and inner["edges"] == []
    assert [n["id"] for n in wf.nodes[0].config["nodes"]] == ["a", "d"]  # the original group is untouched


def test_a_display_that_feeds_a_box_output_stays(registry):
    g = _group([display("d")], [], [{"name": "o", "type": "text", "node": "d", "port": "action"}])
    wf = workflow([g])
    assert without_dangling_displays(wf, registry) == (wf, [])


def test_a_display_inside_a_published_master_stays(registry, gate, services, catalog):
    wf = workflow([node("m", "lib:master@1")])
    assert without_dangling_displays(wf, registry) == (wf, [])
    problems = check(check_wf(node("m", "lib:master@1")), registry, gate, services, catalog=catalog)
    assert any("needs a person" in p for p in problems)
