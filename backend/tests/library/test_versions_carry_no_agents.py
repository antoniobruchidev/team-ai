"""A library version carries no box agents: an agent belongs to a box of one workflow, never to
every workflow that uses a version."""

import json
import time

from app.library.node import library_node_type
from tests.api.runs_helpers import edge, save
from tests.library.test_master_proposals import (_NAMES, LOUDER, _approve, flow_with_box, lib, master,  # noqa: F401
                                                 n, nested_graph, one, propose, publish)

AGENT = {"profile": "watch", "instructions": "keep it loud"}


def _profile(client):
    assert client.put("/api/agent-profiles/watch", json={"actions": []}).status_code == 200


def _add(graph: dict, node: dict) -> None:
    """`node`, fed from the graph's text input, its output unused."""
    graph["nodes"].append(node)
    graph["inputs"][0]["targets"].append([node["id"], "text"])


def _agents(value) -> list:
    """Every `agent` key anywhere in a dumped structure."""
    if isinstance(value, dict):
        return [*(value["agent"] for _ in [0] if "agent" in value),
                *(a for v in value.values() for a in _agents(v))]
    if isinstance(value, list):
        return [a for v in value for a in _agents(v)]
    return []


def _stored(client, name, version) -> dict:
    return json.loads((client.app.state.library.dir / name / f"v{version}.json").read_text())


def test_a_master_proposal_publishes_versions_without_the_agents_inside(lib, operator):
    _profile(lib)
    flow_with_box(lib, n("b", "group", title="Loud", config=one("lib:shout@1")))
    graph = nested_graph()
    graph["nodes"][1]["agent"] = AGENT  # the inner group `g`, published as loud-core
    publish(lib, master(one("lib:shout@1"), name="core"))
    _add(graph["nodes"][1]["config"], n("deep", "lib:core@1", agent=AGENT))  # inside loud-core
    spec = master(graph, drafts={"louder": LOUDER})
    r = propose(operator, lib, spec, box="b", **_NAMES)
    assert r.status_code == 201, r.text
    assert _approve(lib, r.json()["id"])["status"] == "approved"
    for name in ("loud", "loud-core"):
        version = lib.app.state.library.get(name, 1)
        assert all(x.agent is None for x in version.spec.graph.nodes), name
        assert _agents(_stored(lib, name, 1)) == [], name


def test_a_master_published_directly_keeps_no_agent(lib):
    publish(lib, master(one("lib:shout@1"), name="core"))
    inner = one("lib:shout@1")
    _add(inner, n("deep", "lib:core@1", agent=AGENT))
    version = publish(lib, master(inner))
    assert _agents(version.spec.model_dump(mode="json")) == []
    assert _agents(_stored(lib, "loud", version.version)) == []


def test_ungrouping_a_master_whose_stored_version_has_an_agent_places_none(lib):
    """A version stored before versions dropped their agents."""
    _profile(lib)
    state = lib.app.state
    publish(lib, master(one("lib:shout@1"), name="core"))
    graph = one("lib:shout@1")
    _add(graph, n("inbox", "lib:core@1", title="Inner", agent=AGENT))
    version = state.library.add(master(graph), proposal=None, proposed_by="owner", proposed_at=time.time(),
                                approved_by="owner")
    assert version.spec.graph.nodes[1].agent is not None  # stored as an old version would be
    state.registry.register_library(library_node_type(version, state.library_envs, state.registry, state.secrets,
                                                      state.service_catalog, state.registry_index))
    save(lib, "Uses", [n("t", "text", config={"text": "hi"}), n("m", "lib:loud@1")],
         [edge(1, "t", "text", "m", "text"), edge(2, "m", "out", "goal", "result")])
    r = lib.post("/api/workflows/uses/ungroup", json={"node": "m"})
    assert r.status_code == 200, r.text
    nodes = r.json()["workflow"]["nodes"]
    assert "inbox" in {x["id"] for x in nodes}
    assert _agents(nodes) == []


def test_ungrouping_a_plain_group_keeps_the_agents_inside(lib):
    _profile(lib)
    inner = one("lib:shout@1")
    inner["nodes"].append(n("inbox", "group", agent=AGENT, config={"nodes": [], "edges": [], "inputs": [],
                                                                    "outputs": []}))
    save(lib, "Uses", [n("t", "text", config={"text": "hi"}), n("b", "group", config=inner)],
         [edge(1, "t", "text", "b", "text"), edge(2, "b", "out", "goal", "result")])
    r = lib.post("/api/workflows/uses/ungroup", json={"node": "b"})
    assert r.status_code == 200, r.text
    assert _agents(r.json()["workflow"]["nodes"]) == [AGENT]
