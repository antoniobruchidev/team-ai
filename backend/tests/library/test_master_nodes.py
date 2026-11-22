"""Master nodes: library versions that hold a graph of pinned nodes, registered as one box."""

import hashlib
import json
import sys
import time

import pytest

from app.engine.boxes import UnpackError
from app.library.node import MasterNodeType, publish_version
from app.library.node_tests import spec_hash
from app.library.spec import LibrarySpec, LibraryVersion, MasterSpec
from app.nodes.base import Port
from tests.api.runs_helpers import edge, save, start, wait_event, wait_status
from tests.library.passed_test import passed_test_id

SHOUT = {
    "name": "shout", "title": "Shout", "description": "upper-cases", "effect": "read",
    "inputs": [{"name": "text", "type": "text", "description": "in"}],
    "outputs": [{"name": "out", "type": "text"}],
    "code": "out = inputs['text'].upper()",
}


def loud_graph(inner_type="lib:shout@1"):
    return {
        "nodes": [{"id": "up", "type": inner_type, "title": "Up", "position": {"x": 0, "y": 0}}],
        "edges": [],
        "inputs": [{"name": "text", "type": "text", "targets": [["up", "text"]]}],
        "outputs": [{"name": "out", "type": "text", "node": "up", "port": "out"}],
    }


def master(name="loud", graph=None, **kw):
    return MasterSpec.model_validate({"name": name, "title": name.title(), "description": "shouts, boxed",
                                      "graph": graph or loud_graph(), **kw})


class _NoEnvs:
    def __init__(self):
        self.purged = None

    async def ensure(self, packages, **kw):
        return sys.executable

    def purge(self, keep):
        self.purged = keep


@pytest.fixture
def lib(client):
    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    r = client.post("/api/library", json=SHOUT)
    assert r.status_code == 201, r.text
    return client


def publish(client, spec):
    state = client.app.state
    return publish_version(
        state.library, state.library_envs, state.registry, state.secrets, spec, proposal=None,
        proposed_by="owner", proposed_at=time.time(), approved_by="owner",
        services=state.service_catalog, index=state.registry_index,
    )


def uses_master(client, name="Uses", type_key="lib:loud@1"):
    return save(
        client, name,
        [{"id": "t", "type": "text", "config": {"text": "hi"}}, {"id": "m", "type": type_key, "title": "Loud"}],
        [edge(1, "t", "text", "m", "text"), edge(2, "m", "out", "goal", "result")],
    )


def test_a_master_version_round_trips_and_registers_with_its_ports(lib):
    state = lib.app.state
    version = publish(lib, master())
    assert version.type_key == "lib:loud@1"
    stored = state.library.get("loud", 1)
    assert isinstance(stored.spec, MasterSpec) and stored.spec.kind == "master"
    assert stored.spec.graph == master().graph and stored.spec.drafts == {}
    node_type = state.registry.get("lib:loud@1")
    assert isinstance(node_type, MasterNodeType)
    assert node_type.family == "library" and node_type.graph == master().graph
    assert node_type.ports(None) == ([Port("text", "text")], [Port("out", "text")])
    row = next(n for n in lib.get("/api/nodes").json() if n["name"] == "lib:loud@1")
    assert row["inputs"] == [{"name": "text", "type": "text", "required": True, "many": False}]
    meta = row["library"]
    assert meta["master"] is True and meta["inside"] == 1 and meta["version"] == 1
    assert meta["registry_name"] and meta["name"] == "loud"
    # The library list and registry show it next to single nodes.
    listed = {r["type"]: r for r in lib.get("/api/library").json()}
    assert listed["lib:loud@1"]["kind"] == "master" and listed["lib:shout@1"]["kind"] == "node"
    registry = lib.get("/api/library/registry").json()
    assert any(v["name"] == "loud" for f in registry["families"] for v in f["variants"])


def test_a_published_master_holds_no_drafts_or_groups(lib):
    draft = LibrarySpec.model_validate({**SHOUT, "name": "whisper"})
    with pytest.raises(ValueError, match="draft"):
        publish(lib, master(drafts={"whisper": draft}))
    with pytest.raises(ValueError, match="draft"):
        publish(lib, master(graph=loud_graph("draft:whisper")))
    with pytest.raises(ValueError, match="group"):
        group = {"id": "g", "type": "group", "position": {"x": 0, "y": 0}, "config": loud_graph()}
        publish(lib, master(graph={**loud_graph(), "nodes": [*loud_graph()["nodes"], group]}))
    assert lib.app.state.library.latest("loud") is None
    # Before publishing, a master spec may hold drafts and use them.
    assert master(graph=loud_graph("draft:whisper"), drafts={"whisper": draft}).drafts["whisper"] == draft


def test_old_versions_without_kind_still_load(lib):
    state = lib.app.state
    path = state.library.dir / "shout" / "v1.json"
    record = json.loads(path.read_text())
    record["spec"].pop("kind", None)
    old_spec = dict(record["spec"])
    path.write_text(json.dumps(record))
    found = state.library.get("shout", 1)
    assert isinstance(found.spec, LibrarySpec) and found.spec.kind == "node"
    assert LibraryVersion.model_validate(record).spec == found.spec
    # A spec's hash is what it was before `kind`, so tests that passed on it still count.
    assert spec_hash(found.spec) == hashlib.sha256(json.dumps(old_spec, sort_keys=True).encode()).hexdigest()


def test_a_run_of_a_workflow_using_a_master_node_unpacks_it(lib):
    publish(lib, master())
    uses_master(lib)
    run = start(lib, "uses")
    done = wait_status(lib, run["id"], "completed", "failed")
    assert done["run"]["status"] == "completed", done
    assert done["run"]["goal_result"] == "HI"
    assert "m.up" in json.dumps(done)


def test_deleting_a_version_a_master_pins_is_refused(lib):
    publish(lib, master())
    name = lib.app.state.registry.get("lib:loud@1").library()["registry_name"]
    r = lib.delete("/api/library/shout/1")
    assert r.status_code == 409 and r.json() == {"pinned_by": [name]}
    assert lib.app.state.library.get("shout", 1)


def test_deleting_a_master_version_leaves_its_inner_versions(lib):
    state = lib.app.state
    publish(lib, master())
    assert lib.delete("/api/library/loud/1").status_code == 204
    with pytest.raises(KeyError):
        state.registry.get("lib:loud@1")
    assert state.library.get("shout", 1) and state.registry.get("lib:shout@1")
    assert state.library_envs.purged is not None
    # With the master gone, nothing pins the inner version.
    assert lib.delete("/api/library/shout/1").status_code == 204


def test_a_version_used_only_inside_a_saved_group_cannot_be_deleted(lib):
    group = {"id": "g", "type": "group", "title": "G", "config": loud_graph()}
    save(lib, "Grouped", [{"id": "t", "type": "text", "config": {"text": "hi"}}, group],
         [edge(1, "t", "text", "g", "text"), edge(2, "g", "out", "goal", "result")])
    r = lib.delete("/api/library/shout/1")
    assert r.status_code == 409 and r.json() == {"used_by": ["grouped"]}


def test_a_master_used_by_a_live_run_cannot_be_deleted(lib):
    publish(lib, master())
    save(lib, "Waits",
         [{"id": "ask", "type": "human_input", "config": {"prompt": "Go?"}}, {"id": "m", "type": "lib:loud@1"}],
         [edge(1, "ask", "value", "m", "text"), edge(2, "m", "out", "goal", "result")])
    run = start(lib, "waits")
    wait_event(lib, run["id"], "node_waiting_input")
    lib.app.state.workflow_store.delete("waits")  # only the live run uses it now
    r = lib.delete("/api/library/loud/1")
    assert r.status_code == 409 and r.json() == {"used_by": [f"run {run['id']}"]}


def test_get_library_version_returns_the_master_graph(lib):
    publish(lib, master())
    body = lib.get("/api/library/loud/1").json()
    assert body["version"] == 1 and body["spec"]["kind"] == "master"
    assert body["spec"]["graph"]["nodes"][0]["type"] == "lib:shout@1"
    assert body["spec"]["graph"]["inputs"] == [{"name": "text", "type": "text", "targets": [["up", "text"]]}]


def test_a_master_that_contains_itself_is_refused(lib):
    with pytest.raises(UnpackError, match="a box cannot contain itself"):
        publish(lib, master("loop", graph=loud_graph("lib:loop@1")))
    state = lib.app.state
    assert state.library.latest("loop") is None
    with pytest.raises(KeyError):
        state.registry.get("lib:loop@1")
    # Through another master: inner pins the outer's next version.
    publish(lib, master("inner", graph=loud_graph("lib:outer@1")))
    with pytest.raises(UnpackError, match="a box cannot contain itself"):
        publish(lib, master("outer", graph=loud_graph("lib:inner@1")))
    assert state.library.latest("outer") is None


def test_a_name_holds_one_kind(lib):
    with pytest.raises(ValueError, match="shout is a single node"):
        publish(lib, master("shout"))
    publish(lib, master())
    with pytest.raises(ValueError, match="loud is a master node"):
        lib.app.state.library.add(LibrarySpec.model_validate({**SHOUT, "name": "loud"}), proposal=None,
                                  proposed_by="owner", proposed_at=0.0, approved_by="owner")


def _paid_nodes(client, slug):
    r = client.get(f"/api/workflows/{slug}/limits")
    assert r.status_code == 200, r.text
    return r.json()["paid_nodes"]


def test_a_master_holding_a_paid_node_is_a_paid_node_at_any_depth(lib):
    from app.engine.paid import paid_nodes

    state = lib.app.state
    assert lib.post("/api/library", json={**SHOUT, "name": "bill", "services": ["paid-api"]}).status_code == 201
    publish(lib, master("billed", graph=loud_graph("lib:bill@1")))
    publish(lib, master("outer", graph=loud_graph("lib:billed@1")))
    publish(lib, master())  # holds only the free shout
    for slug, type_key in (("one", "lib:billed@1"), ("two", "lib:outer@1"), ("free", "lib:loud@1")):
        uses_master(lib, slug, type_key)
    assert _paid_nodes(lib, "one") == ["m"] and _paid_nodes(lib, "two") == ["m"]
    assert _paid_nodes(lib, "free") == []
    wf = state.workflow_store.load("two")
    assert paid_nodes(wf, state.registry, state.catalog, state.service_catalog) == ["m"]
    row = next(n for n in lib.get("/api/nodes").json() if n["name"] == "lib:outer@1")
    assert row["spends_money"] is True and row["services"] == ["paid-api"]


@pytest.mark.parametrize("bad", ["python_code", "llm_call", "human_input", "operator", "loop"])
def test_a_published_master_holds_only_library_nodes_text_condition_and_guard(lib, bad):
    graph = loud_graph()
    graph["nodes"].append({"id": "x", "type": bad, "position": {"x": 0, "y": 0}})
    with pytest.raises(ValueError, match=f"{bad} cannot be in a tested box: only library nodes, boxes, "
                                         "text, condition, guard and agent_step"):
        publish(lib, master(graph=graph))
    assert lib.app.state.library.latest("loud") is None
    ok = loud_graph()
    ok["nodes"] += [{"id": k, "type": k, "position": {"x": 0, "y": 0}} for k in ("text", "condition", "guard")]
    assert publish(lib, master(graph=ok)).version == 1


def test_posting_a_node_under_a_master_name_is_409(lib):
    publish(lib, master())
    r = lib.post("/api/library", json={**SHOUT, "name": "loud"})
    assert r.status_code == 409 and r.json() == {"error": "loud is a master node"}


def test_an_approval_that_meets_the_other_kind_is_rejected(lib, operator, monkeypatch):
    state = lib.app.state
    save(lib, "Flow", [], [])
    spec = {**SHOUT, "name": "fresh"}
    case = {"why": "because the owner asked for this and nothing that exists does it. " * 4,
            "reach": "https://example.com", "effect": "read"}
    r = operator.post("/api/workflows/flow/proposals", json={
        "kind": "node", "case": case, "spec": spec, "test_id": passed_test_id(operator, "flow", spec),
        "family": "loudness", "variant": "fresh", "family_description": "Makes text loud."})
    assert r.status_code == 201, r.text
    add = state.library.add

    def master_meanwhile(spec, **kw):  # a master of that name lands between the checks and the store
        add(master("fresh"), proposal=None, proposed_by="owner", proposed_at=0.0, approved_by="owner")
        return add(spec, **kw)

    monkeypatch.setattr(state.library, "add", master_meanwhile)
    done = lib.portal.call(state.proposals.decide, r.json()["id"], True, None, "canvas")
    assert done["status"] == "rejected" and done["reason"] == "fresh is a master node"
    assert isinstance(state.library.latest("fresh").spec, MasterSpec)


def test_a_master_is_tested_as_a_box_not_replaced_as_a_single_node(lib, operator):
    publish(lib, master())
    save(lib, "Flow", [], [])
    r = operator.post("/api/workflows/flow/tests", json={
        "target": {"library": {"name": "loud", "version": 1}}, "inputs": {}, "expected": {"out": {"present": True}}})
    assert r.status_code == 400 and r.json()["detail"] == "Loud: input text is needed for output out"
    r = operator.post("/api/workflows/flow/tests", json={
        "target": {"library": {"name": "loud", "version": 1}}, "inputs": {"text": "hi"},
        "expected": {"out": {"equals": "HI"}}})
    assert r.status_code == 201 and r.json()["status"] == "running", r.text
    spec = {**SHOUT, "name": "loud"}
    case = {"why": "because the owner asked for this and nothing that exists does it. " * 4,
            "reach": "https://example.com", "effect": "read"}
    r = operator.post("/api/workflows/flow/proposals", json={
        "kind": "node", "case": case, "spec": spec, "test_id": passed_test_id(operator, "flow", spec),
        "replaces": 1})
    assert r.status_code == 422 and "loud is a master node, not a single node" in r.text


def test_a_failed_rollback_is_logged_and_the_refusal_stands(lib, monkeypatch, caplog):
    state = lib.app.state

    def broken_delete(name, version):
        raise OSError("disk gone")

    monkeypatch.setattr(state.library, "delete", broken_delete)
    with caplog.at_level("ERROR"):
        with pytest.raises(UnpackError, match="a box cannot contain itself"):
            publish(lib, master("loop", graph=loud_graph("lib:loop@1")))
    assert "lib:loop@1" in caplog.text and "disk gone" in caplog.text


SAVER = {
    "name": "saver", "title": "Saver", "description": "writes into its folder", "effect": "read",
    "inputs": [{"name": "text", "type": "text", "description": "in"},
               {"name": "media", "type": "storage", "description": "a folder"}],
    "outputs": [{"name": "out", "type": "text"}],
    "code": "out = inputs['text'].upper()",
}


@pytest.mark.parametrize("fan_out", [False, True])
def test_a_master_with_storage_wired_inside_runs(lib, fan_out):
    """Ticket 38: a published box fed a Storage folder failed its inner node with 'code waits for
    the owner's approval', while a plain group with the same wiring ran."""
    assert lib.post("/api/library", json=SAVER).status_code == 201
    graph = {
        "nodes": [{"id": "up", "type": "lib:saver@1", "title": "Up", "position": {"x": 0, "y": 0}},
                  {"id": "up2", "type": "lib:saver@1", "title": "Up 2", "position": {"x": 0, "y": 0}}][:1 + fan_out],
        "edges": [],
        "inputs": [{"name": "text", "type": "text", "targets": [["up", "text"], ["up2", "text"]][:1 + fan_out]},
                   {"name": "media", "type": "storage", "targets": [["up", "media"], ["up2", "media"]][:1 + fan_out]}],
        "outputs": [{"name": "out", "type": "text", "node": "up", "port": "out"}],
    }
    publish(lib, master("boxed", graph=graph))
    save(lib, "Boxed", [
        {"id": "t", "type": "text", "config": {"text": "hi"}},
        {"id": "s1", "type": "storage", "config": {"kind": "managed", "access": "read-write"}},
        {"id": "m", "type": "lib:boxed@1", "title": "Boxed"},
    ], [edge(1, "t", "text", "m", "text"), edge(2, "s1", "files", "m", "media"),
        edge(3, "m", "out", "goal", "result")])
    run = start(lib, "boxed")
    done = wait_status(lib, run["id"], "completed", "failed")
    errors = [e["payload"].get("error") for e in done["events"] if e["type"] == "node_failed"]
    assert done["run"]["status"] == "completed", errors


def test_a_code_proposal_for_a_box_names_the_inner_nodes_that_wait(lib, operator):
    """Ticket 38: a code proposal naming a master node approved the master's own wiring, which no
    run checks (a master runs unpacked), and the inner nodes kept waiting. It is refused, naming
    the inner paths to propose instead; proposing those lets the run through."""
    assert lib.post("/api/library", json=SAVER).status_code == 201
    graph = {
        "nodes": [{"id": "up", "type": "lib:saver@1", "title": "Up", "position": {"x": 0, "y": 0}}],
        "edges": [],
        "inputs": [{"name": "text", "type": "text", "targets": [["up", "text"]]},
                   {"name": "media", "type": "storage", "targets": [["up", "media"]]}],
        "outputs": [{"name": "out", "type": "text", "node": "up", "port": "out"}],
    }
    publish(lib, master("boxed", graph=graph))
    wf = save(lib, "Flow", [{"id": "t", "type": "text", "config": {"text": "hi"}}],
              [edge(1, "t", "text", "goal", "result")])
    # The Operator wires the box in: its inner storage wiring is new and waits for the owner.
    wf["nodes"] += [{"id": "s1", "type": "storage", "config": {"kind": "managed", "access": "read-write"}},
                    {"id": "m", "type": "lib:boxed@1", "title": "Boxed"}]
    wf["edges"] = [edge(1, "t", "text", "m", "text"), edge(2, "s1", "files", "m", "media"),
                   edge(3, "m", "out", "goal", "result")]
    r = operator.put("/api/workflows/flow", json=wf)
    assert r.status_code == 200, r.text
    case = {"why": "because the owner asked for this and it cannot be done otherwise. " * 4,
            "reach": "nothing outside", "effect": "read"}
    r = operator.post("/api/workflows/flow/proposals", json={"kind": "code", "case": case, "node_id": "m"})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == ("node m is a box: it never runs, its inner nodes do. "
                                  "Propose the code of each that waits: m.up")
    r = operator.post("/api/workflows/flow/proposals", json={"kind": "code", "case": case, "node_id": "m.up"})
    assert r.status_code == 201, r.text
    assert lib.post(f"/api/proposals/{r.json()['id']}/approve").status_code == 200
    run = start(lib, "flow")
    done = wait_status(lib, run["id"], "completed", "failed")
    assert done["run"]["status"] == "completed", done
