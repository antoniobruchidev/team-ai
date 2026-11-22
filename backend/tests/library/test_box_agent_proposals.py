"""Box agent and profile proposals: the Operator cannot set a box's agent or change a profile, so it
proposes and the owner approves; a profile change that only narrows applies at once."""

from types import SimpleNamespace

import httpx
import pytest

from app.agents import definitions
from app.operator.mcp_server import TOOLS, HarnessMcp
from tests.api.runs_helpers import edge, save

GOAL = {"id": "goal", "type": "goal", "config": {"objective": "o", "criteria": ["c"]}}
OPERATOR = {"id": "operator", "type": "operator"}


def _graph(*nodes):
    return {"nodes": list(nodes), "edges": [], "inputs": [], "outputs": []}


def _box(bid, *nodes, agent=None, title=""):
    box = {"id": bid, "type": "group", "title": title, "config": _graph(*nodes)}
    if agent is not None:
        box["agent"] = agent
    return box


def _text(nid):
    return {"id": nid, "type": "text", "config": {"text": "hi"}}


@pytest.fixture
def flow(client, tmp_path, monkeypatch):
    """flow, its Operator a running Claude Code (faked): box b1 (no agent), box g holding box b2,
    text t; profiles `watch` (read only) and `keeper` (run_tests, stop_service)."""
    monkeypatch.setattr(definitions, "AGENTS_DIR", tmp_path / "agents")
    live = SimpleNamespace(agent=SimpleNamespace(name="claude_code"))
    monkeypatch.setattr(client.app.state.operator, "session_for", lambda slug: live if slug == "flow" else None)
    for name, actions in (("watch", []), ("keeper", ["run_tests", "stop_service"])):
        assert client.put(f"/api/agent-profiles/{name}", json={"actions": actions}).status_code == 200
    wf = client.post("/api/workflows", json={"name": "Flow"}).json()
    wf["nodes"] = [GOAL, OPERATOR, _box("b1", _text("a"), title="Checks"),
                   _box("g", _box("b2", _text("c"), title="Inner"), title="Outer"), _text("t")]
    r = client.put("/api/workflows/flow", json=wf)
    assert r.status_code == 200, r.text
    return client


def _md(client) -> dict[str, str]:
    folder = definitions.AGENTS_DIR / "flow"
    return {p.stem: p.read_text() for p in folder.glob("*.md")} if folder.is_dir() else {}


def _wf(client):
    return client.get("/api/workflows/flow").json()["workflow"]


def _node(wf, path):
    nodes = wf["nodes"]
    *outer, last = path.split(".")
    for part in outer:
        nodes = next(n for n in nodes if n["id"] == part)["config"]["nodes"]
    return next(n for n in nodes if n["id"] == last)


def _page(client):
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    return page["text"]


def propose_agent(operator, node, profile="keeper", instructions="", why="it needs a minder"):
    return operator.post("/api/workflows/flow/proposals", json={
        "kind": "box_agent", "node": node, "profile": profile, "instructions": instructions, "why": why})


def propose_profile(operator, name, actions, why="the box needs it"):
    return operator.post("/api/workflows/flow/proposals",
                         json={"kind": "profile", "name": name, "actions": actions, "why": why})


def test_box_agent_proposal_applies_on_approve(flow, operator):
    before = _wf(flow)
    r = propose_agent(operator, "b1", instructions="restart nothing")
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending"
    assert _page(flow) == ("wants to give box Checks (b1) the agent keeper, which may: run_tests, stop_service. "
                           "Why: it needs a minder. Instructions: restart nothing")
    assert _node(_wf(flow), "b1").get("agent") is None and _md(flow) == {}  # nothing until approved

    r = flow.post(f"/api/proposals/{r.json()['id']}/approve", json={})
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    assert r.json()["kind"] == "box_agent" and r.json()["via"] == "canvas"
    wf = _wf(flow)
    assert _node(wf, "b1")["agent"] == {"profile": "keeper", "instructions": "restart nothing"}
    assert wf["revision"] == before["revision"] + 1
    assert list(_md(flow)) == [flow.app.state.operator.box_files.name("flow", "b1")]  # the subagent file follows

    # A box inside a plain group; then the agent removed again.
    pid = propose_agent(operator, "g.b2", profile="watch").json()["id"]
    assert "the agent watch, which may: read only" in _page(flow)
    assert flow.post(f"/api/proposals/{pid}/approve", json={}).json()["status"] == "approved"
    assert _node(_wf(flow), "g.b2")["agent"] == {"profile": "watch", "instructions": ""}
    b1 = flow.app.state.operator.box_files.name("flow", "b1")
    r = propose_agent(operator, "b1", profile=None)
    assert r.status_code == 201, r.text
    assert "wants to remove the agent keeper of box Checks (b1)" in _page(flow)
    assert flow.post(f"/api/proposals/{r.json()['id']}/approve", json={}).json()["status"] == "approved"
    assert _node(_wf(flow), "b1").get("agent") is None
    assert sorted(_md(flow)) == sorted([b1, flow.app.state.operator.box_files.name("flow", "g.b2")])
    assert flow.app.state.tokens.box_paths("flow") == ["g.b2"]  # b1's file stays, its token is revoked


def test_box_agent_proposal_on_a_plain_node_is_refused(flow, operator):
    for node, detail in (("t", "t is not a box: only a box can have an agent"),
                         ("g.c", "no box g.c"), ("nope", "no box nope"), ("t.x", "no box t.x"),
                         ("b1.a", "b1.a is not a box: only a box can have an agent")):
        r = propose_agent(operator, node)
        assert r.status_code == 422 and r.json()["detail"] == detail, (node, r.text)
    r = propose_agent(operator, "b1", profile="nope")
    assert r.status_code == 422 and r.json()["detail"] == "unknown profile: nope"
    r = propose_agent(operator, "b1", profile=None)
    assert r.status_code == 422 and r.json()["detail"] == "box b1 has no agent to remove"
    r = propose_agent(operator, "b1", profile=None, instructions="x")
    assert r.status_code == 422
    assert flow.portal.call(flow.app.state.run_store.proposal_list, "flow", None) == []


def test_box_agent_proposal_inside_a_master_is_refused(client, operator):
    from tests.library.test_master_nodes import SHOUT, _NoEnvs, master, publish

    assert client.put("/api/agent-profiles/watch", json={"actions": []}).status_code == 200
    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    assert client.post("/api/library", json=SHOUT).status_code == 201
    publish(client, master())
    save(client, "flow", [_text("t"), {"id": "m", "type": "lib:loud@1"}],
         [edge(1, "t", "text", "m", "text"), edge(2, "m", "out", "goal", "result")])
    inner = client.get("/api/workflows/flow/box/m").json()["graph"]["nodes"][0]["id"]
    r = propose_agent(operator, f"m.{inner}", profile="watch")
    assert r.status_code == 422
    assert r.json()["detail"] == "m is a master node: the boxes inside it are fixed by its version"
    # The master node itself is a box.
    r = propose_agent(operator, "m", profile="watch")
    assert r.status_code == 201, r.text
    assert client.post(f"/api/proposals/{r.json()['id']}/approve", json={}).json()["status"] == "approved"
    assert _node(_wf(client), "m")["agent"] == {"profile": "watch", "instructions": ""}


def test_a_box_gone_at_approval_is_rejected(flow, operator):
    pid = propose_agent(operator, "b1").json()["id"]
    wf = _wf(flow)
    wf["nodes"] = [n for n in wf["nodes"] if n["id"] != "b1"]
    assert flow.put("/api/workflows/flow", json=wf).status_code == 200
    r = flow.post(f"/api/proposals/{pid}/approve", json={})
    assert r.json()["status"] == "rejected" and r.json()["reason"] == "no box b1"


def test_a_narrowing_profile_proposal_applies_at_once(flow, operator):
    owner_put = flow.put("/api/workflows/flow", json={
        **_wf(flow), "nodes": [{**n, "agent": {"profile": "keeper"}} if n["id"] == "b1" else n
                               for n in _wf(flow)["nodes"]]})
    assert owner_put.status_code == 200, owner_put.text
    name = flow.app.state.operator.box_files.name("flow", "b1")
    assert "(run_tests, stop_service)" in _md(flow)[name]

    r = propose_profile(operator, "keeper", ["run_tests"])
    assert r.status_code == 201, r.text
    assert r.json() == {"id": r.json()["id"], "status": "approved"}
    profiles = {p["name"]: p["actions"] for p in flow.get("/api/agent-profiles").json()["profiles"]}
    assert profiles["keeper"] == ["run_tests"]
    row = flow.get(f"/api/proposals/{r.json()['id']}").json()
    assert row["kind"] == "profile" and row["status"] == "approved" and row["via"] == "narrowing"
    assert row["body"]["was"] == ["run_tests", "stop_service"]
    assert flow.portal.call(flow.app.state.run_store.esc_open, "flow", "proposal") == []  # no page
    assert "(run_tests)" in _md(flow)[flow.app.state.operator.box_files.name("flow", "b1")]  # the file follows

    r = propose_profile(operator, "keeper", ["run_tests"])
    assert r.status_code == 422 and r.json()["detail"] == "profile keeper already allows exactly these actions"


def test_a_widening_profile_proposal_waits(flow, operator):
    r = propose_profile(operator, "watch", ["rerun_step"], why="it should retry a flaky step")
    assert r.status_code == 201, r.text
    assert r.json() == {"id": r.json()["id"], "status": "pending"}
    assert _page(flow) == ("wants profile watch to allow: rerun_step (was: read only). Used by no box agent. "
                           "Why: it should retry a flaky step")
    profiles = {p["name"]: p["actions"] for p in flow.get("/api/agent-profiles").json()["profiles"]}
    assert profiles["watch"] == []
    r = flow.post(f"/api/proposals/{r.json()['id']}/approve", json={})
    assert r.json()["status"] == "approved" and r.json()["via"] == "canvas", r.text
    profiles = {p["name"]: p["actions"] for p in flow.get("/api/agent-profiles").json()["profiles"]}
    assert profiles["watch"] == ["rerun_step"]


def test_a_new_profile_waits(flow, operator):
    r = propose_profile(operator, "ops", ["stop_service", "restart_service"])
    assert r.status_code == 201 and r.json()["status"] == "pending", r.text
    assert _page(flow).startswith("wants profile ops to allow: restart_service, stop_service (was: a new profile).")
    assert "ops" not in {p["name"] for p in flow.get("/api/agent-profiles").json()["profiles"]}
    r = propose_profile(operator, "Bad Name", [])
    assert r.status_code == 422
    r = propose_profile(operator, "ops", ["format_disk"])
    assert r.status_code == 422
    r = flow.post("/api/proposals/1/reject", json={})
    assert r.json()["status"] == "rejected"
    assert "ops" not in {p["name"] for p in flow.get("/api/agent-profiles").json()["profiles"]}


def _set_agent(client, path, agent):
    wf = _wf(client)
    _node(wf, path)["agent"] = agent
    r = client.put("/api/workflows/flow", json=wf)
    assert r.status_code == 200, r.text


def test_the_widening_page_names_the_workflows_using_the_profile(flow, operator):
    _set_agent(flow, "b1", {"profile": "keeper"})
    _set_agent(flow, "g.b2", {"profile": "keeper"})
    assert propose_profile(operator, "keeper", ["rerun_step"]).json()["status"] == "pending"
    assert _page(flow) == ("wants profile keeper to allow: rerun_step (was: run_tests, stop_service). "
                           "Used by 2 box agents, in: flow. Why: the box needs it")


def test_a_why_ending_in_a_full_stop_is_joined_once(flow, operator):
    assert propose_agent(operator, "b1", instructions="x", why="it needs a minder.").status_code == 201
    assert _page(flow).endswith("Why: it needs a minder. Instructions: x")


def test_a_profile_changed_since_the_proposal_is_rejected_at_approval(flow, operator):
    pid = propose_profile(operator, "watch", ["rerun_step"]).json()["id"]
    assert flow.put("/api/agent-profiles/watch", json={"actions": ["run_tests"]}).status_code == 200
    r = flow.post(f"/api/proposals/{pid}/approve", json={})
    assert r.json()["status"] == "rejected" and r.json()["reason"] == "the profile changed since this was proposed"
    # A new profile the owner made meanwhile, and one the owner deleted meanwhile.
    pid = propose_profile(operator, "ops", ["stop_service"]).json()["id"]
    assert flow.put("/api/agent-profiles/ops", json={"actions": []}).status_code == 200
    r = flow.post(f"/api/proposals/{pid}/approve", json={})
    assert r.json()["status"] == "rejected" and r.json()["reason"] == "the profile changed since this was proposed"
    pid = propose_profile(operator, "ops", ["stop_service"]).json()["id"]
    assert flow.delete("/api/agent-profiles/ops").status_code == 200
    r = flow.post(f"/api/proposals/{pid}/approve", json={})
    assert r.json()["status"] == "rejected" and r.json()["reason"] == "the profile changed since this was proposed"
    profiles = {p["name"]: p["actions"] for p in flow.get("/api/agent-profiles").json()["profiles"]}
    assert profiles["watch"] == ["run_tests"] and "ops" not in profiles


def test_a_box_agent_changed_since_the_proposal_is_rejected_at_approval(flow, operator):
    pid = propose_agent(operator, "b1").json()["id"]
    _set_agent(flow, "b1", {"profile": "watch"})
    r = flow.post(f"/api/proposals/{pid}/approve", json={})
    assert r.json()["status"] == "rejected"
    assert r.json()["reason"] == "the box's agent changed since this was proposed"
    assert _node(_wf(flow), "b1")["agent"] == {"profile": "watch", "instructions": ""}


def test_a_profile_deleted_before_approval_rejects_the_box_agent(flow, operator):
    pid = propose_agent(operator, "b1", profile="watch").json()["id"]
    assert flow.delete("/api/agent-profiles/watch").status_code == 200
    r = flow.post(f"/api/proposals/{pid}/approve", json={})
    assert r.json()["status"] == "rejected" and r.json()["reason"] == "unknown profile: watch"
    assert _node(_wf(flow), "b1").get("agent") is None


def test_every_profile_change_holds_the_profiles_lock(flow, operator, monkeypatch):
    """The read a change is judged against and its write happen under one lock, so an owner save
    cannot land between a narrowing's read and its write."""
    profiles = flow.app.state.profiles
    seen = []
    for name in ("get", "put", "delete"):
        real = getattr(profiles, name)

        async def held(*a, _real=real, _name=name):
            seen.append((_name, profiles.lock.locked()))
            return await _real(*a)

        monkeypatch.setattr(profiles, name, held)
    assert propose_profile(operator, "keeper", ["run_tests"]).json()["status"] == "approved"  # narrowing
    pid = propose_profile(operator, "watch", ["rerun_step"]).json()["id"]
    assert flow.post(f"/api/proposals/{pid}/approve", json={}).json()["status"] == "approved"
    assert flow.put("/api/agent-profiles/ops", json={"actions": []}).status_code == 200
    assert flow.delete("/api/agent-profiles/ops").status_code == 200
    assert [n for n, _ in seen] == ["get", "put", "get", "get", "put", "put", "delete"]
    assert all(locked for _, locked in seen), seen


class _Recorder:
    def __init__(self):
        self.calls = []

    async def request(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        return httpx.Response(200, json={"ok": True})


async def test_the_operator_tools():
    assert TOOLS["list_profiles"][2] is False
    assert TOOLS["propose_box_agent"][2] is True and TOOLS["propose_profile"][2] is True
    assert set(TOOLS["propose_box_agent"][1]["required"]) == {"node", "profile", "why"}
    assert set(TOOLS["propose_profile"][1]["required"]) == {"name", "actions", "why"}
    rec = _Recorder()
    mcp = HarnessMcp(rec, "flow", None)
    await mcp.tool_list_profiles()
    await mcp.tool_propose_box_agent("g.b2", "watch", "look only", "it needs a minder")
    await mcp.tool_propose_box_agent("b1", None, why="no longer needed")
    await mcp.tool_propose_profile("ops", ["stop_service"], "the box needs it")
    assert rec.calls == [
        ("GET", "/api/agent-profiles", None),
        ("POST", "/api/workflows/flow/proposals", {"kind": "box_agent", "node": "g.b2", "profile": "watch",
                                                   "instructions": "look only", "why": "it needs a minder"}),
        ("POST", "/api/workflows/flow/proposals", {"kind": "box_agent", "node": "b1", "profile": None,
                                                   "instructions": "", "why": "no longer needed"}),
        ("POST", "/api/workflows/flow/proposals", {"kind": "profile", "name": "ops",
                                                   "actions": ["stop_service"], "why": "the box needs it"}),
    ]


def test_the_widening_page_counts_agent_steps_too(flow, operator):
    _set_agent(flow, "b1", {"profile": "keeper"})
    wf = _wf(flow)
    wf["nodes"].append({"id": "judge", "type": "agent_step", "config": {"profile": "keeper", "instructions": "x"}})
    assert flow.put("/api/workflows/flow", json=wf).status_code == 200
    assert propose_profile(operator, "keeper", ["rerun_step"]).json()["status"] == "pending"
    assert _page(flow) == ("wants profile keeper to allow: rerun_step (was: run_tests, stop_service). "
                           "Used by 1 box agent and 1 agent step, in: flow. Why: the box needs it")
