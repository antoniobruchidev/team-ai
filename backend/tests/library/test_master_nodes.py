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
