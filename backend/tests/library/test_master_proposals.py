"""Master proposals: one proposal publishes a master node, the drafts it changed inside and the
unpublished groups it holds, and moves the proposing workflow's box to it."""

import sys
import time

import pytest

from app.library.node import publish_version
from app.library.node_tests import spec_hash
from app.library.registry_index import Entry
from app.library.spec import MasterSpec
from tests.api.runs_helpers import edge, save

_WHY = "because the owner asked for this and it cannot be done with the nodes that exist today. " * 3
_CASE = {"why": _WHY, "reach": "nothing outside", "effect": "read"}
_FAMILY = {"family": "test-boxes", "family_description": "Boxes the tests propose."}

SHOUT = {
    "name": "shout", "title": "Shout", "description": "upper-cases", "effect": "read",
    "inputs": [{"name": "text", "type": "text", "description": "in"}],
    "outputs": [{"name": "out", "type": "text"}],
    "code": "out = inputs['text'].upper()",
}
LOUDER = {**SHOUT, "code": "out = inputs['text'].upper() + '!'"}


class _NoEnvs:
    async def ensure(self, packages, **kw):
        return sys.executable

    def purge(self, keep):
        pass


@pytest.fixture
def lib(client):
    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    r = client.post("/api/library", json=SHOUT)
    assert r.status_code == 201, r.text
    return client


def n(id_, type_, **kw):
    return {"id": id_, "type": type_, "position": {"x": 0, "y": 0}, **kw}


def one(type_, inner="up"):
    """A graph of one node `inner` of `type_`, its text in and out the box's."""
    return {
        "nodes": [n(inner, type_, title="Up")], "edges": [],
        "inputs": [{"name": "text", "type": "text", "targets": [[inner, "text"]]}],
        "outputs": [{"name": "out", "type": "text", "node": inner, "port": "out"}],
    }


def nested_graph():
    """draft:louder -> a nested group `g` holding lib:shout@1."""
    return {
        "nodes": [n("up", "draft:louder", title="Up"), n("g", "group", title="Core", config=one("lib:shout@1", "in"))],
        "edges": [edge(1, "up", "out", "g", "text")],
        "inputs": [{"name": "text", "type": "text", "targets": [["up", "text"]]}],
        "outputs": [{"name": "out", "type": "text", "node": "g", "port": "out"}],
    }


def master(graph, name="loud", **kw):
    return MasterSpec.model_validate({"name": name, "title": "Loud", "description": "shouts, boxed",
                                      "graph": graph, **kw})


def passed_master(client, spec: MasterSpec, slug="flow", status="passed") -> int:
    async def add(store):
        body = {"target": {"master": spec.model_dump(mode="json")}, "inputs": {"text": "hi"},
                "expected": {"out": {"present": True}}}
        id = await store.test_add(slug, body, spec_hash(spec), "running")
        await store.test_update(id, status=status, outputs={"out": "HI"}, reached=[], log="", cost=0.0,
                                checks=[{"output": "out", "expected": {"present": True}, "actual": "HI",
                                         "ok": True, "note": ""}])
        return id
    return client.portal.call(add, client.app.state.run_store)


def propose(operator, client, spec, *, test_id=None, **kw):
    body = {"kind": "master", "case": _CASE, "spec": spec.model_dump(mode="json"),
            "test_id": passed_master(client, spec) if test_id is None else test_id, **kw}
    if "replaces" not in kw:
        body = {**_FAMILY, "variant": spec.name, **body}
    return operator.post("/api/workflows/flow/proposals", json=body)


def publish(client, spec):
    state = client.app.state
    return publish_version(state.library, state.library_envs, state.registry, state.secrets, spec,
                           proposal=None, proposed_by="owner", proposed_at=time.time(), approved_by="owner",
                           services=state.service_catalog, index=state.registry_index)


def flow_with_box(client, box):
    return save(client, "Flow", [n("t", "text", config={"text": "hi"}), {**box, "id": "b"}],
                [edge(1, "t", "text", "b", "text"), edge(2, "b", "out", "goal", "result")])


def _page(client):
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    return page["text"]


def _approve(client, pid):
    r = client.post(f"/api/proposals/{pid}/approve")
    assert r.status_code == 200, r.text
    return r.json()


def _wf(client, slug):
    return client.get(f"/api/workflows/{slug}").json()["workflow"]


def _node(client, slug, id_):
    return next(x for x in _wf(client, slug)["nodes"] if x["id"] == id_)


_NAMES = {
    "draft_names": {"louder": {"name": "shout"}},
    "group_names": {"g": {"name": "loud-core", "family": "test-boxes", "variant": "core", "title": "Loud core"}},
}


def test_a_master_proposal_needs_a_passing_test_of_exactly_that_spec(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    spec = master(one("lib:shout@1"))
    other = master(one("lib:shout@1"), title="Louder")
    r = propose(operator, lib, spec, test_id=passed_master(lib, other), box="b")
    assert r.status_code == 422
    assert "is not a passing test" in r.json()["detail"]
    r = propose(operator, lib, spec, test_id=passed_master(lib, spec, status="failed"), box="b")
    assert r.status_code == 422
    r = propose(operator, lib, spec, test_id=passed_master(lib, spec, slug="elsewhere"), box="b")
    assert r.status_code == 422
    r = propose(operator, lib, spec, box="b")
    assert r.status_code == 201, r.text
    row = lib.get(f"/api/proposals/{r.json()['id']}").json()
    assert row["kind"] == "master" and row["status"] == "pending"


def test_approving_publishes_drafts_then_nested_groups_then_the_master(lib, operator):
    state = lib.app.state
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    spec = master(nested_graph(), drafts={"louder": LOUDER})
    r = propose(operator, lib, spec, box="b", **_NAMES)
    assert r.status_code == 201, r.text
    row = _approve(lib, r.json()["id"])
    assert row["status"] == "approved", row
    assert row["result"] == {"type": "lib:loud@1", "version": 1}

    draft = state.library.get("shout", 2)
    assert draft.spec.code == LOUDER["code"]
    core = state.library.get("loud-core", 1)
    assert core.spec.kind == "master" and core.spec.title == "Loud core"
    assert [(x.id, x.type) for x in core.spec.graph.nodes] == [("in", "lib:shout@1")]
    loud = state.library.get("loud", 1)
    assert loud.spec.drafts == {}
    assert [(x.id, x.type, x.config) for x in loud.spec.graph.nodes] == [
        ("up", "lib:shout@2", {}), ("g", "lib:loud-core@1", {})]
    assert loud.spec.graph.edges == spec.graph.edges
    assert draft.approved_at <= core.approved_at <= loud.approved_at
    for key in ("lib:shout@2", "lib:loud-core@1", "lib:loud@1"):
        state.registry.get(key)
    index = state.registry_index
    assert index.entry("loud") == Entry(family="test-boxes", variant="loud")
    assert index.entry("loud-core") == Entry(family="test-boxes", variant="core")


def test_approving_retypes_the_proposing_box_and_leaves_other_workflows(lib, operator):
    publish(lib, master(one("lib:shout@1")))
    flow = flow_with_box(lib, n("b", "lib:loud@1", title="Loud"))
    save(lib, "Other", [n("t", "text", config={"text": "hi"}), n("m", "lib:loud@1")],
         [edge(1, "t", "text", "m", "text"), edge(2, "m", "out", "goal", "result")])
    spec = master(one("draft:louder"), drafts={"louder": LOUDER})
    r = propose(operator, lib, spec, replaces=1, box="b", draft_names={"louder": {"name": "shout"}})
    assert r.status_code == 201, r.text
    assert _approve(lib, r.json()["id"])["status"] == "approved"
    moved = _wf(lib, "flow")
    assert moved["revision"] == flow["revision"] + 1
    box = next(x for x in moved["nodes"] if x["id"] == "b")
    assert box["type"] == "lib:loud@2" and box["config"] == {} and box["title"] == "Loud"
    assert _node(lib, "other", "m")["type"] == "lib:loud@1"


def test_group_nodes_are_grouped_into_the_new_master_on_approval(lib, operator):
    save(lib, "Flow", [n("t", "text", config={"text": "hi"}), n("a", "lib:shout@1"), n("c", "lib:shout@1")],
         [edge(1, "t", "text", "a", "text"), edge(2, "a", "out", "c", "text"),
          edge(3, "c", "out", "goal", "result")])
    graph = {
        "nodes": [n("a", "lib:shout@1"), n("c", "lib:shout@1")], "edges": [edge(2, "a", "out", "c", "text")],
        "inputs": [{"name": "text", "type": "text", "targets": [["a", "text"]]}],
        "outputs": [{"name": "out", "type": "text", "node": "c", "port": "out"}],
    }
    r = propose(operator, lib, master(graph), group_nodes=["a", "c"])
    assert r.status_code == 201, r.text
    assert _approve(lib, r.json()["id"])["status"] == "approved"
    wf = _wf(lib, "flow")
    ids = {x["id"] for x in wf["nodes"]}
    assert "a" not in ids and "c" not in ids
    [box] = [x for x in wf["nodes"] if x["type"] == "lib:loud@1"]
    assert box["config"] == {}
    wires = {(e["source"], e["source_port"], e["target"], e["target_port"]) for e in wf["edges"]}
    assert ("t", "text", box["id"], "text") in wires and (box["id"], "out", "goal", "result") in wires


def test_group_nodes_whose_box_has_other_ports_are_refused(lib, operator):
    save(lib, "Flow", [n("t", "text", config={"text": "hi"}), n("a", "lib:shout@1"), n("c", "lib:shout@1")],
         [edge(1, "t", "text", "a", "text"), edge(2, "a", "out", "c", "text"),
          edge(3, "c", "out", "goal", "result")])
    graph = one("lib:shout@1")
    graph["outputs"][0]["name"] = "shouted"
    r = propose(operator, lib, master(graph), group_nodes=["a", "c"])
    assert r.status_code == 422
    assert "Loud has no output out, which box" in r.json()["detail"]


def test_the_page_lists_inner_grants_and_what_moves(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    spec = master(nested_graph(), drafts={"louder": {**LOUDER, "secrets": ["SHOUT_KEY"]}})
    r = propose(operator, lib, spec, box="b", **_NAMES)
    assert r.status_code == 201, r.text
    text = _page(lib)
    assert "wants to add master node loud. Registry: test-boxes[loud][v1]. " in text
    assert "Draft louder: publishes unsorted[shout] v2. " in text
    assert "Group g: publishes test-boxes[core] v1. " in text
    assert "Inside: up (Shout): Keys: SHOUT_KEY. " in text
    assert ("In this workflow: box b moves to test-boxes[loud] v1; other workflows keep their version."
            in text)


def test_a_failure_midway_undoes_what_was_published(lib, operator):
    state = lib.app.state
    save(lib, "Flow", [n("t", "text", config={"text": "hi"}), n("a", "lib:shout@1"), n("c", "lib:shout@1")],
         [edge(1, "t", "text", "a", "text"), edge(2, "a", "out", "c", "text"),
          edge(3, "c", "out", "goal", "result")])
    graph = {
        "nodes": [n("a", "draft:louder"), n("c", "group", config=one("lib:shout@1", "in"))],
        "edges": [edge(2, "a", "out", "c", "text")],
        "inputs": [{"name": "text", "type": "text", "targets": [["a", "text"]]}],
        "outputs": [{"name": "out", "type": "text", "node": "c", "port": "out"}],
    }
    names = {"draft_names": {"louder": {"name": "shout"}},
             "group_names": {"c": {"name": "loud-core", "family": "test-boxes", "variant": "core"}}}
    r = propose(operator, lib, master(graph, drafts={"louder": LOUDER}), group_nodes=["a", "c"], **names)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    # The workflow loses node c before the owner approves: grouping fails after the publishes.
    wf = _wf(lib, "flow")
    wf["nodes"] = [x for x in wf["nodes"] if x["id"] != "c"]
    wf["edges"] = [e for e in wf["edges"] if "c" not in (e["source"], e["target"])]
    assert lib.put("/api/workflows/flow", json=wf).status_code == 200

    row = _approve(lib, pid)
    assert row["status"] == "pending" and row["not_applied"] == "no node c"
    assert state.library.latest("shout").version == 1
    assert state.library.latest("loud-core") is None and state.library.latest("loud") is None
    for key in ("lib:shout@2", "lib:loud-core@1", "lib:loud@1"):
        with pytest.raises(KeyError):
            state.registry.get(key)
    assert state.registry_index.entry("loud") is None and state.registry_index.entry("loud-core") is None
    assert "test-boxes" not in state.registry_index.families()
    assert {x["id"] for x in _wf(lib, "flow")["nodes"]} >= {"t", "a"}
