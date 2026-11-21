import time

import httpx
import pytest

from app.engine.boxes import box_agents
from app.engine.graph import BoxAgent, Node, Workflow, validate
from app.main import create_app
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry

GOAL = {"id": "goal", "type": "goal", "config": {"objective": "o", "criteria": ["c"]}}
OPERATOR = {"id": "operator", "type": "operator"}


def _inner(nodes):
    return {"nodes": nodes, "edges": [], "inputs": [], "outputs": []}


def _text(nid):
    return {"id": nid, "type": "text", "config": {"text": "hi"}}


def _wf(*nodes):
    return Workflow.model_validate({"name": "Flow", "slug": "flow", "nodes": [GOAL, OPERATOR, *nodes], "edges": []})


def _registry():
    registry = Registry()
    register_builtin(registry)
    return registry


def test_agent_on_a_box_validates_and_on_a_plain_node_is_an_error():
    registry = _registry()
    box = {"id": "b1", "type": "group", "config": _inner([_text("t")]), "agent": {"profile": "watch"}}
    _, issues = validate(_wf(box), registry)
    assert [i for i in issues if i.level == "error"] == []

    _, issues = validate(_wf({**_text("t"), "agent": {"profile": "watch"}}), registry)
    errors = [i for i in issues if i.level == "error"]
    assert [(i.node_id, i.message) for i in errors] == [("t", "only a box can have an agent")]

    inside = {"id": "b1", "type": "group", "config": _inner([{**_text("t"), "agent": {"profile": "watch"}}])}
    _, issues = validate(_wf(inside), registry)
    assert [(i.node_id, i.message) for i in issues if i.level == "error"] == [
        ("b1", "b1.t: only a box can have an agent")]


def test_a_node_without_an_agent_dumps_as_before():
    assert "agent" not in Node(id="t", type="text").model_dump()
    assert Node(id="b", type="group", agent=BoxAgent(profile="watch")).model_dump()["agent"] == {
        "profile": "watch", "instructions": ""}
    with pytest.raises(ValueError):
        BoxAgent(profile="watch", instructions="x" * 4001)


def test_box_agents_finds_nested_paths():
    b2 = {"id": "b2", "type": "group", "config": _inner([_text("t")]), "agent": {"profile": "deep"}}
    b1 = {"id": "b1", "type": "group", "config": _inner([b2, _text("u")]), "agent": {"profile": "watch"}}
    plain = {"id": "b3", "type": "group", "config": _inner([_text("v")])}
    assert box_agents(_wf(b1, plain, _text("w"))) == {
        "b1": BoxAgent(profile="watch"), "b1.b2": BoxAgent(profile="deep")}


@pytest.fixture
async def app(settings):
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


def _client(app, token):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                             headers={"Authorization": f"Bearer {token}"})


async def test_use_version_keeps_the_agent(app):
    from app.library.node import publish_version
    from app.operator.mcp_server import HarnessMcp
    from tests.library.test_master_nodes import SHOUT, _NoEnvs, master

    state = app.state
    state.library_envs = state.proposals.envs = _NoEnvs()
    async with _client(app, state.tokens.owner_token()) as owner, \
            _client(app, state.tokens.issue_operator("flow")) as api:
        assert (await owner.post("/api/library", json=SHOUT)).status_code == 201
        for _ in range(2):
            publish_version(state.library, state.library_envs, state.registry, state.secrets, master("orders"),
                            proposal=None, proposed_by="owner", proposed_at=time.time(), approved_by="owner",
                            services=state.service_catalog, index=state.registry_index)
        assert (await owner.put("/api/agent-profiles/watch", json={"actions": []})).status_code == 200
        wf = (await owner.post("/api/workflows", json={"name": "Flow"})).json()
        agent = {"profile": "watch", "instructions": "look after the orders"}
        wf["nodes"] = [GOAL, OPERATOR, _text("t"), {"id": "m", "type": "lib:orders@1", "agent": agent}]
        wf["edges"] = [{"id": "e1", "source": "t", "source_port": "text", "target": "m", "target_port": "text"}]
        r = await owner.put("/api/workflows/flow", json=wf)
        assert r.status_code == 200, r.text

        await HarnessMcp(api, "flow", None).tool_use_version("m", 2)

        saved = (await owner.get("/api/workflows/flow")).json()["workflow"]
        [node] = [n for n in saved["nodes"] if n["id"] == "m"]
        assert (node["type"], node["agent"]) == ("lib:orders@2", agent)


def test_a_node_id_may_not_hold_the_box_separator():
    registry = _registry()
    _, issues = validate(_wf(_text("a.b")), registry)
    assert [(i.node_id, i.message) for i in issues if i.level == "error"] == [
        ("a.b", 'node id holds ".", the box separator')]

    _, issues = validate(_wf({"id": "b1", "type": "group", "config": _inner([_text("x.y")])}), registry)
    assert [(i.node_id, i.message) for i in issues if i.level == "error"] == [
        ("b1", 'b1.x.y: node id holds ".", the box separator')]
