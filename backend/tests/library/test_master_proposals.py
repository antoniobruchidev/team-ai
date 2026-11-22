"""Master proposals: one proposal publishes a master node, the drafts it changed inside and the
unpublished groups it holds, and moves the proposing workflow's box to it."""

import sys
import time

import pytest

from app.library.node import publish_version
from app.library.node_tests import spec_hash
from app.library.registry_index import Entry
from app.library.spec import LibrarySpec, MasterSpec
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
def lib(client, monkeypatch):
    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    client.said = []

    async def say(slug, text):  # the bot is not paired in tests: keep what it would send
        client.said.append(text)

    monkeypatch.setattr(client.app.state.proposals.escalations, "say", say)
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


_SHOWN = object()


def _approve(client, pid, versions=_SHOWN):
    """Approve as the dashboard does: with the numbers the row shows, unless `versions` says otherwise."""
    if versions is _SHOWN:
        versions = client.get(f"/api/proposals/{pid}").json()["body"]["versions"]
    body = {} if versions is None else {"versions": versions}
    r = client.post(f"/api/proposals/{pid}/approve", json=body)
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
    assert "Inside: up (Shout): Effect: read. Secrets: SHOUT_KEY. Packages: none. " in text
    assert "Inside: g.in (unsorted[shout][v1]): Effect: read. Secrets: none. " in text
    assert ("In this workflow: box b moves to test-boxes[loud] v1; other workflows keep their version."
            in text)


def test_a_failure_midway_undoes_what_was_published(lib, operator, monkeypatch):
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
    # Saving the workflow fails, the last step: everything published before it is undone.
    monkeypatch.setattr(state.workflow_store, "save", lambda wf: (_ for _ in ()).throw(OSError("disk full")))
    row = _approve(lib, pid)
    assert row["status"] == "pending" and row["not_applied"].startswith("disk full")
    assert "was not applied: disk full" in lib.said[-1]
    assert state.library.latest("shout").version == 1
    assert state.library.latest("loud-core") is None and state.library.latest("loud") is None
    for key in ("lib:shout@2", "lib:loud-core@1", "lib:loud@1"):
        with pytest.raises(KeyError):
            state.registry.get(key)
    assert state.registry_index.entry("loud") is None and state.registry_index.entry("loud-core") is None
    assert "test-boxes" not in state.registry_index.families()
    assert {x["id"] for x in _wf(lib, "flow")["nodes"]} >= {"t", "a"}


def test_the_page_lists_every_grant_of_every_node_inside(lib, operator):
    state = lib.app.state
    state.service_store.add_if_missing("free", {"title": "Free lookup", "charge": "unit", "unit": "call", "price": 0})
    r = lib.put("/api/settings/services/local/redis", json={"address": "127.0.0.1:6379", "create": True,
                                                             "tests": "open"})
    assert r.status_code == 200, r.text
    near = {**SHOUT, "name": "near", "title": "Near", "network": True, "lan": True, "host_ports": [5000],
            "services": ["redis"]}
    assert lib.post("/api/library", json=near).status_code == 201
    graph = {
        "nodes": [n("up", "draft:louder", title="Up"), n("nb", "lib:near@1")],
        "edges": [edge(1, "up", "out", "nb", "text")],
        "inputs": [{"name": "text", "type": "text", "targets": [["up", "text"]]}],
        "outputs": [{"name": "out", "type": "text", "node": "nb", "port": "out"}],
    }
    draft = {**LOUDER, "network": True, "services": ["free"], "packages": ["six==1.16.0"], "timeout_minutes": 9}
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    r = propose(operator, lib, master(graph, drafts={"louder": draft}), box="b",
                draft_names={"louder": {"name": "shout"}})
    assert r.status_code == 201, r.text
    text = _page(lib)
    assert ("Inside: up (Shout): Effect: read. network: on. Time limit: 9 min. Secrets: none. "
            "Packages: six==1.16.0. Services: Free lookup, $0.00 per call. ") in text
    assert ("Inside: nb (unsorted[near][v1]): Effect: read. network: on. home network: on. "
            "this machine's ports: 5000. Secrets: none. Services: redis (local, this machine). ") in text


def test_a_draft_the_box_does_not_use_is_refused(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    spec = master(one("lib:shout@1"), drafts={"louder": LOUDER})
    r = propose(operator, lib, spec, box="b", draft_names={"louder": {"name": "shout"}})
    assert r.status_code == 422
    assert r.json()["detail"] == "draft louder is not used in the box"


def test_a_name_taken_meanwhile_rejects_the_proposal(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    r = propose(operator, lib, master(one("lib:shout@1")), box="b")
    assert r.status_code == 201, r.text
    publish(lib, master(one("lib:shout@1")))  # the owner published a loud meanwhile
    row = _approve(lib, r.json()["id"])
    assert row["status"] == "rejected"
    assert row["reason"] == "a master node named loud exists: say which version this replaces"
    assert lib.app.state.library.latest("loud").version == 1


def _grouping_flow(client):
    save(client, "Flow", [n("t", "text", config={"text": "hi"}), n("a", "lib:shout@1"), n("c", "lib:shout@1")],
         [edge(1, "t", "text", "a", "text"), edge(2, "a", "out", "c", "text"),
          edge(3, "c", "out", "goal", "result")])


def _grouping_master(operator, client):
    graph = {
        "nodes": [n("a", "draft:louder"), n("c", "group", config=one("lib:shout@1", "in"))],
        "edges": [edge(2, "a", "out", "c", "text")],
        "inputs": [{"name": "text", "type": "text", "targets": [["a", "text"]]}],
        "outputs": [{"name": "out", "type": "text", "node": "c", "port": "out"}],
    }
    names = {"draft_names": {"louder": {"name": "shout"}},
             "group_names": {"c": {"name": "loud-core", "family": "test-boxes", "variant": "core"}}}
    return propose(operator, client, master(graph, drafts={"louder": LOUDER}), group_nodes=["a", "c"],
                   **names).json()["id"]


def test_a_failure_sends_a_new_page_with_the_numbers_a_retry_publishes(lib, operator, monkeypatch):
    state = lib.app.state
    _grouping_flow(lib)
    pid = _grouping_master(operator, lib)
    [old] = lib.portal.call(state.run_store.esc_open, "flow", "proposal")
    assert "Draft louder: publishes unsorted[shout] v2. Group c: publishes test-boxes[core] v1. " in old["text"]
    with monkeypatch.context() as m:
        m.setattr(state.workflow_store, "save", lambda wf: (_ for _ in ()).throw(OSError("disk full")))
        row = _approve(lib, pid)
    assert row["status"] == "pending"
    assert row["not_applied"] == "disk full; the page now shows the numbers a retry publishes"

    # The undone numbers are never given again: a new page, and the row, say what a retry publishes.
    [new] = lib.portal.call(state.run_store.esc_open, "flow", "proposal")
    assert new["id"] != old["id"] and new["ref"] == pid
    assert "Draft louder: publishes unsorted[shout] v3. Group c: publishes test-boxes[core] v2. " in new["text"]
    assert "nodes a, c go into one box, test-boxes[loud] v2. " in new["text"]
    shown = lib.get(f"/api/proposals/{pid}").json()
    assert shown["registry_name"] == "test-boxes[loud][v2]"
    assert shown["versions"] == [{"registry_name": "unsorted[shout][v3]", "version": 3},
                                 {"registry_name": "test-boxes[core][v2]", "version": 2},
                                 {"registry_name": "test-boxes[loud][v2]", "version": 2}]
    assert shown["moves"] == "In this workflow: nodes a, c go into one box, test-boxes[loud] v2."
    # Approve on the old message, which showed the old numbers, decides nothing.
    assert lib.portal.call(state.escalations.on_callback, f"prop:a:{pid}:{old['id']}") == "Already decided"
    assert lib.get(f"/api/proposals/{pid}").json()["status"] == "pending"
    assert state.library.latest("loud") is None

    assert _approve(lib, pid)["status"] == "approved"
    assert state.library.latest("shout").version == 3
    assert state.library.latest("loud-core").version == 2
    loud = state.library.latest("loud")
    assert loud.version == 2
    assert [x.type for x in loud.spec.graph.nodes] == ["lib:shout@3", "lib:loud-core@2"]
    assert any(x["type"] == "lib:loud@2" for x in _wf(lib, "flow")["nodes"])


def test_an_approve_with_the_numbers_a_tab_showed_before_a_renumber_publishes_nothing(lib, operator, monkeypatch):
    state = lib.app.state
    _grouping_flow(lib)
    pid = _grouping_master(operator, lib)
    shown = lib.get(f"/api/proposals/{pid}").json()["body"]["versions"]  # a tab loaded now
    with monkeypatch.context() as m:
        m.setattr(state.workflow_store, "save", lambda wf: (_ for _ in ()).throw(OSError("disk full")))
        assert _approve(lib, pid, shown)["status"] == "pending"  # undone: renumbered
    now = lib.get(f"/api/proposals/{pid}").json()["body"]["versions"]
    assert now != shown

    # The old tab, still showing the old numbers, is clicked: nothing is published.
    row = _approve(lib, pid, shown)
    assert row["status"] == "pending"
    assert row["not_applied"] == "the numbers changed; the page shows the new ones"
    assert state.library.latest("shout").version == 1
    assert state.library.latest("loud") is None and state.library.latest("loud-core") is None
    assert lib.get(f"/api/proposals/{pid}").json()["body"]["versions"] == now

    # Approving with the numbers shown now publishes exactly those.
    assert _approve(lib, pid, now)["status"] == "approved"
    assert state.library.latest("shout").version == now["drafts"]["louder"] == 3
    assert state.library.latest("loud-core").version == now["groups"]["c"] == 2
    assert state.library.latest("loud").version == now["master"] == 2


def test_approving_a_master_without_the_numbers_publishes_nothing(lib, operator):
    state = lib.app.state
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    pid = propose(operator, lib, master(one("lib:shout@1")), box="b").json()["id"]
    row = _approve(lib, pid, None)
    assert row["status"] == "pending"
    assert row["not_applied"] == "approve from the page that shows the numbers"
    assert state.library.latest("loud") is None
    r = lib.post(f"/api/proposals/{pid}/approve")  # no body at all
    assert r.status_code == 200 and r.json()["not_applied"] == "approve from the page that shows the numbers"
    assert state.library.latest("loud") is None
    assert _approve(lib, pid)["status"] == "approved"


def test_a_tap_on_a_page_superseded_after_the_tap_was_checked_publishes_nothing(lib, operator):
    state = lib.app.state
    service = state.proposals
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    pid = propose(operator, lib, master(one("lib:shout@1")), box="b").json()["id"]
    [old] = lib.portal.call(state.run_store.esc_open, "flow", "proposal")
    decide = state.escalations.on_decision

    async def renumber_then_decide(kind, ref, approved, page=None):
        # The tap passed the page check; a renumber sends a new page before the decision starts.
        row = await state.run_store.proposal_get(pid)
        await service._new_page(row, "a newer page", row["body"]["versions"])
        return await decide(kind, ref, approved, page)

    state.escalations.on_decision = renumber_then_decide
    try:
        assert lib.portal.call(state.escalations.on_callback, f"prop:a:{pid}:{old['id']}") == "Already decided"
    finally:
        state.escalations.on_decision = decide

    async def settle():
        import asyncio
        await asyncio.gather(*service._background)

    lib.portal.call(settle)
    assert lib.get(f"/api/proposals/{pid}").json()["status"] == "pending"
    assert state.library.latest("loud") is None

    # The inner path with the stale page id: nothing is published either.
    row = lib.portal.call(lambda: service.decide(pid, True, None, "telegram", page=old["id"]))
    assert row["status"] == "pending" and row["not_applied"]
    assert state.library.latest("loud") is None
    # The page that is open now approves.
    [new] = lib.portal.call(state.run_store.esc_open, "flow", "proposal")
    assert lib.portal.call(state.escalations.on_callback, f"prop:a:{pid}:{new['id']}").startswith("Approving")
    lib.portal.call(settle)
    assert lib.get(f"/api/proposals/{pid}").json()["status"] == "approved"
    assert state.library.latest("loud").version == 1


def test_numbers_taken_meanwhile_send_a_new_page_instead_of_publishing(lib, operator):
    state = lib.app.state
    _grouping_flow(lib)
    pid = _grouping_master(operator, lib)
    [old] = lib.portal.call(state.run_store.esc_open, "flow", "proposal")
    taken = publish(lib, LibrarySpec.model_validate(LOUDER))  # shout v2, then deleted: v2 is never given again
    state.library.delete("shout", taken.version)
    state.registry.unregister(taken.type_key)
    row = _approve(lib, pid)
    assert row["status"] == "pending" and "version numbers" in row["not_applied"]
    assert state.library.latest("loud") is None
    [new] = lib.portal.call(state.run_store.esc_open, "flow", "proposal")
    assert new["id"] != old["id"] and "Draft louder: publishes unsorted[shout] v3. " in new["text"]
    assert _approve(lib, pid)["status"] == "approved"
    assert state.library.latest("shout").version == 3


def test_a_retry_after_a_crash_writes_the_registry_and_moves_the_box(lib, operator, monkeypatch):
    state = lib.app.state
    service = state.proposals
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    pid = propose(operator, lib, master(one("lib:shout@1")), box="b").json()["id"]
    # A crash after the master node is published: nothing is undone, the box has not moved.
    with monkeypatch.context() as m:
        m.setattr(service, "_undo", lambda published, indexed: None)
        m.setattr(service, "_move_box", lambda *a: (_ for _ in ()).throw(OSError("killed")))
        assert _approve(lib, pid)["status"] == "pending"
    state.registry_index.remove("loud")
    # The repair's own move fails too: the master stays published, the proposal pending.
    with monkeypatch.context() as m:
        m.setattr(service, "_move_box", lambda *a: (_ for _ in ()).throw(OSError("killed again")))
        row = _approve(lib, pid)
    assert row["status"] == "pending" and row["not_applied"] == "killed again"
    assert state.library.latest("loud").version == 1

    row = _approve(lib, pid)
    assert row["status"] == "approved" and row["result"] == {"type": "lib:loud@1", "version": 1}
    assert state.library.latest("loud").version == 1
    assert state.registry_index.entry("loud") == Entry(family="test-boxes", variant="loud")
    assert _node(lib, "flow", "b")["type"] == "lib:loud@1"


def test_a_master_page_and_row_name_every_service_inside(lib, operator):
    store = lib.app.state.service_store
    ids = [f"svc-{i}" for i in range(12)]
    for sid in ids:
        store.add_if_missing(sid, {"title": f"A rather long service title number {sid}", "charge": "hour",
                                   "price": 1.0})
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    spec = master(one("draft:louder"), drafts={"louder": {**LOUDER, "services": ids}})
    r = propose(operator, lib, spec, box="b", draft_names={"louder": {"name": "shout"}})
    assert r.status_code == 201, r.text
    text = _page(lib)
    for sid in ids:
        assert f"A rather long service title number {sid}, $1.00 per hour" in text
    assert "more (see the proposal" not in text
    row = lib.get(f"/api/proposals/{r.json()['id']}").json()
    assert [s["id"] for s in row["services"]] == ids


def _with_render(prompt):
    """one(lib:shout@1) plus an unwired text node `render` holding `prompt`."""
    graph = one("lib:shout@1")
    graph["nodes"].append(n("render", "text", config={"text": prompt}))
    return graph


_OLD, _NEW = "old " + "words " * 30, "new " + "words " * 30


def test_the_page_and_row_show_a_changed_setting_inside(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=_with_render(_OLD)))
    r = propose(operator, lib, master(_with_render(_NEW)), box="b")
    assert r.status_code == 201, r.text
    text = _page(lib)
    start = text.index("Changes inside: ")
    line = text[start:text.index(". ", start)]
    assert line.startswith('Changes inside: render: text "old words') and '…" → "new words' in line
    row = lib.get(f"/api/proposals/{r.json()['id']}").json()
    [change] = row["changes"]
    assert change.startswith('render: text "old words') and change.endswith('…"')


def test_the_page_lists_every_node_a_proposal_replaces(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    r = propose(operator, lib, master(one("lib:shout@1", "other")), box="b")
    assert r.status_code == 201, r.text
    text = _page(lib)
    assert ("Changes inside: removed node up (lib:shout@1); added node other (lib:shout@1); "
            "input text: feeds other:text (was up:text); output out: from other:out (was up:out). ") in text
    row = lib.get(f"/api/proposals/{r.json()['id']}").json()
    assert row["changes"][:2] == ["removed node up (lib:shout@1)", "added node other (lib:shout@1)"]


def test_an_identical_inside_says_no_changes(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    r = propose(operator, lib, master(one("lib:shout@1")), box="b")
    assert r.status_code == 201, r.text
    assert "Changes inside: none. " in _page(lib)
    assert lib.get(f"/api/proposals/{r.json()['id']}").json()["changes"] == []


def test_a_master_with_no_base_says_a_new_box(lib, operator):
    save(lib, "Flow", [], [])
    r = propose(operator, lib, master(one("lib:shout@1")))
    assert r.status_code == 201, r.text
    assert "Changes inside: a new box. " in _page(lib)
    assert lib.get(f"/api/proposals/{r.json()['id']}").json()["changes"] is None


def test_a_new_version_is_compared_with_the_version_it_replaces(lib, operator):
    publish(lib, master(_with_render("before")))
    save(lib, "Flow", [], [])
    r = propose(operator, lib, master(_with_render("after")), replaces=1)
    assert r.status_code == 201, r.text
    assert 'Changes inside: render: text "before" → "after". ' in _page(lib)


def test_a_box_the_owner_edits_after_the_proposal_is_not_replaced(lib, operator):
    state = lib.app.state
    flow_with_box(lib, n("b", "group", title="Loud", config=_with_render("mine")))
    pid = propose(operator, lib, master(_with_render("theirs")), box="b").json()["id"]
    [old] = lib.portal.call(state.run_store.esc_open, "flow", "proposal")
    assert 'Changes inside: render: text "mine" → "theirs". ' in old["text"]

    wf = _wf(lib, "flow")
    box = next(x for x in wf["nodes"] if x["id"] == "b")
    next(x for x in box["config"]["nodes"] if x["id"] == "render")["config"]["text"] = "edited"
    assert lib.put("/api/workflows/flow", json=wf).status_code == 200

    row = _approve(lib, pid)
    assert row["status"] == "pending"
    assert row["not_applied"] == "the box changed since this was proposed; the page shows the new changes"
    assert state.library.latest("loud") is None
    assert _node(lib, "flow", "b")["type"] == "group"
    [new] = lib.portal.call(state.run_store.esc_open, "flow", "proposal")
    assert new["id"] != old["id"]
    assert 'Changes inside: render: text "edited" → "theirs". ' in new["text"]
    assert row["changes"] == ['render: text "edited" → "theirs"']

    assert _approve(lib, pid)["status"] == "approved"
    assert _node(lib, "flow", "b")["type"] == "lib:loud@1"


def test_moving_a_node_inside_the_box_is_not_a_change(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=_with_render("mine")))
    pid = propose(operator, lib, master(_with_render("theirs")), box="b").json()["id"]
    wf = _wf(lib, "flow")
    box = next(x for x in wf["nodes"] if x["id"] == "b")
    next(x for x in box["config"]["nodes"] if x["id"] == "render")["position"] = {"x": 40, "y": 70}
    assert lib.put("/api/workflows/flow", json=wf).status_code == 200
    assert _approve(lib, pid)["status"] == "approved"


def test_a_master_row_names_each_draft_where_it_is_and_what_it_replaces(lib, operator):
    graph = nested_graph()
    graph["nodes"].append(n("fresh", "draft:new", title="New"))
    graph["edges"].append(edge(5, "up", "out", "fresh", "text"))
    new_draft = {**SHOUT, "name": "whisper", "code": "out = inputs['text'].lower()"}
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    names = {**_NAMES, "draft_names": {"louder": {"name": "shout"}, "new": {"name": "whisper", "family": "test-boxes", "variant": "whisper"}}}
    r = propose(operator, lib, master(graph, drafts={"louder": LOUDER, "new": new_draft}), box="b", **names)
    assert r.status_code == 201, r.text
    row = lib.get(f"/api/proposals/{r.json()['id']}").json()
    picked = [{k: d[k] for k in ("key", "paths", "name", "registry_name", "against")} for d in row["drafts"]]
    assert picked == [
        {"key": "louder", "paths": ["up"], "name": "shout", "registry_name": "unsorted[shout][v2]",
         "against": [{"paths": ["up"], "version": 1, "source": "box"}]},
        {"key": "new", "paths": ["fresh"], "name": "whisper", "registry_name": "test-boxes[whisper][v1]",
         "against": []},
    ]
    assert _approve(lib, r.json()["id"])["status"] == "approved"
    row = lib.get(f"/api/proposals/{r.json()['id']}").json()
    assert [d["against"] for d in row["drafts"]] == [[{"paths": ["up"], "version": 1, "source": "box"}], []]


def _shout_versions(client, *codes):
    for code in codes:
        publish(client, LibrarySpec.model_validate({**SHOUT, "code": code}))


def test_a_draft_is_compared_with_the_version_the_box_runs_not_the_latest(lib, operator):
    _shout_versions(lib, "out = inputs['text'] + '2'", "out = inputs['text'] + '3'")  # shout v2, v3
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    r = propose(operator, lib, master(one("draft:louder"), drafts={"louder": LOUDER}), box="b",
                draft_names={"louder": {"name": "shout"}})
    assert r.status_code == 201, r.text
    # the box runs new code at `up`, so the change list says so even on a page with no code
    assert "Changes inside: up: new code: lib:shout@1 (in this box) → draft louder (shout v4). " in _page(lib)
    row = lib.get(f"/api/proposals/{r.json()['id']}").json()
    assert row["changes"] == ["up: new code: lib:shout@1 (in this box) → draft louder (shout v4)"]
    [draft] = row["drafts"]
    assert draft["registry_name"] == "unsorted[shout][v4]"
    assert draft["against"] == [{"paths": ["up"], "version": 1, "source": "box"}]


def test_a_draft_at_a_new_path_is_compared_with_the_latest(lib, operator):
    _shout_versions(lib, "out = inputs['text'] + '2'")  # shout v2
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    graph = one("lib:shout@1")
    graph["nodes"].append(n("extra", "draft:louder"))
    graph["edges"].append(edge(9, "up", "out", "extra", "text"))
    r = propose(operator, lib, master(graph, drafts={"louder": LOUDER}), box="b",
                draft_names={"louder": {"name": "shout"}})
    assert r.status_code == 201, r.text
    [draft] = lib.get(f"/api/proposals/{r.json()['id']}").json()["drafts"]
    assert draft["against"] == [{"paths": ["extra"], "version": 2, "source": "latest"}]


def test_a_draft_row_carries_its_grants(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    draft = {**LOUDER, "limits": {"memory_mb": 2048}, "timeout_minutes": 9}
    r = propose(operator, lib, master(one("draft:louder"), drafts={"louder": draft}), box="b",
                draft_names={"louder": {"name": "shout"}})
    assert r.status_code == 201, r.text
    [row] = lib.get(f"/api/proposals/{r.json()['id']}").json()["drafts"]
    assert row["limits"].startswith("limits: memory") and row["time_limit"] == "Time limit: 9 min"
    assert row["services"] == []


def _keeper(client):
    r = client.put("/api/agent-profiles/keeper", json={"actions": ["run_tests", "stop_service"], "tools": ["web"]})
    assert r.status_code == 200, r.text


def _step(id_="judge"):
    return n(id_, "agent_step", title="Judge", config={"profile": "keeper", "instructions": "judge"})


def _step_graph(box_node):
    return {"nodes": [n("up", "lib:shout@1", title="Up"), box_node], "edges": [],
            "inputs": [{"name": "text", "type": "text", "targets": [["up", "text"], [box_node["id"], "input"]]}],
            "outputs": [{"name": "out", "type": "text", "node": "up", "port": "out"}]}


def test_a_master_page_lists_each_inner_agent_step(lib, operator):
    _keeper(lib)
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    r = propose(operator, lib, master(_step_graph(_step())), box="b")
    assert r.status_code == 201, r.text
    assert ('Inside: judge (agent step "Judge"): profile keeper (web), 2 actions. ') in _page(lib)


def test_an_agent_step_in_a_nested_published_box_shows_its_full_path(lib, operator):
    _keeper(lib)
    inner = publish(lib, master(_step_graph(_step()), name="inner"))
    outer = {"nodes": [n("m", inner.type_key, title="M"), n("up", "lib:shout@1", title="Up")], "edges": [],
             "inputs": [{"name": "text", "type": "text", "targets": [["up", "text"], ["m", "text"]]}],
             "outputs": [{"name": "out", "type": "text", "node": "up", "port": "out"}]}
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    r = propose(operator, lib, master(outer), box="b")
    assert r.status_code == 201, r.text
    assert 'Inside: m.judge (agent step "Judge"): profile keeper (web), 2 actions. ' in _page(lib)


def test_a_master_with_a_step_that_has_no_profile_says_so(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    step = n("judge", "agent_step", title="Judge", config={"profile": "", "instructions": "judge"})
    r = propose(operator, lib, master(_step_graph(step)), box="b")
    assert r.status_code >= 400
    assert r.json()["detail"] == "agent step judge needs a profile: ask the owner to set one before proposing"


def test_a_master_with_a_step_of_an_unknown_profile_names_the_step(lib, operator):
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    step = n("judge", "agent_step", title="Judge", config={"profile": "nope", "instructions": "judge"})
    r = propose(operator, lib, master(_step_graph(step)), box="b")
    assert r.status_code >= 400
    assert r.json()["detail"] == "agent step judge: unknown profile nope"
