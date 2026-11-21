"""The box agents' subagent files follow every save: a PUT, a profile change, an approved proposal."""

from types import SimpleNamespace

import pytest

from app.agents import definitions

GOAL = {"id": "goal", "type": "goal", "config": {"objective": "o", "criteria": ["c"]}}
OPERATOR = {"id": "operator", "type": "operator"}


def _box(bid, *nodes, agent=None, title=""):
    box = {"id": bid, "type": "group", "title": title,
           "config": {"nodes": list(nodes), "edges": [], "inputs": [], "outputs": []}}
    if agent is not None:
        box["agent"] = agent
    return box


def _text(nid):
    return {"id": nid, "type": "text", "config": {"text": "hi"}}


@pytest.fixture
def flow(client, tmp_path, monkeypatch):
    """flow, its Operator a running Claude Code (faked), profile `keeper` with run_tests."""
    monkeypatch.setattr(definitions, "AGENTS_DIR", tmp_path / "agents")
    op = client.app.state.operator
    live = SimpleNamespace(agent=SimpleNamespace(name="claude_code"))
    monkeypatch.setattr(op, "session_for", lambda slug: live if slug == "flow" else None)
    assert client.put("/api/agent-profiles/keeper", json={"actions": ["run_tests"]}).status_code == 200
    wf = client.post("/api/workflows", json={"name": "Flow"}).json()
    wf["nodes"] = [GOAL, OPERATOR, _box("b1", _text("a"), agent={"profile": "keeper"}, title="Keeper box"),
                   _text("t")]
    r = client.put("/api/workflows/flow", json=wf)
    assert r.status_code == 200, r.text
    return client


def _md(client) -> dict[str, str]:
    folder = definitions.AGENTS_DIR / "flow"
    return {p.stem: p.read_text() for p in folder.glob("*.md")} if folder.is_dir() else {}


def test_a_put_writes_the_file_and_a_profile_put_rewrites_it(flow):
    name = flow.app.state.operator.box_files.name("flow", "b1")
    files = _md(flow)
    assert list(files) == [name] and name.startswith(definitions.agent_name("flow", "b1") + "-")
    assert "Keeper box" in files[name] and "(run_tests)" in files[name]
    assert flow.put("/api/agent-profiles/keeper", json={"actions": ["stop_service"]}).status_code == 200
    renamed = flow.app.state.operator.box_files.name("flow", "b1")  # a changed definition is a new type
    assert renamed != name and sorted(_md(flow)) == sorted([name, renamed])  # the old one stays (ticket 36)
    assert "(stop_service)" in _md(flow)[renamed]


def test_an_approved_group_proposal_moves_the_files_and_tokens(flow, operator):
    tokens = flow.app.state.tokens
    before = flow.app.state.operator.box_files.name("flow", "b1")
    old = (flow.app.state.operator.work_dir("flow") / "agents" / f"{definitions.agent_name('flow', 'b1')}.token").read_text()
    r = operator.post("/api/workflows/flow/proposals",
                      json={"kind": "group", "nodes": ["b1", "t"], "title": "Outer", "why": "tidy"})
    assert r.status_code == 201, r.text
    r = flow.post(f"/api/proposals/{r.json()['id']}/approve", json={})
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    outer = r.json()["result"]["box"]
    moved = flow.app.state.operator.box_files.name("flow", f"{outer}.b1")
    assert moved.startswith(definitions.agent_name("flow", f"{outer}.b1") + "-")
    assert sorted(_md(flow)) == sorted([before, moved])  # b1's old file stays, its token revoked (ticket 36)
    assert tokens.resolve(old) is None
    assert tokens.box_paths("flow") == [f"{outer}.b1"]
