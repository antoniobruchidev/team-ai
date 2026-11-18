"""The Operator proposes workflow limits; the owner approves them on the phone page."""

import asyncio

import httpx

from app.operator.mcp_server import TOOLS, HarnessMcp


def _propose(operator, budget, ceiling, reason="the last 5 runs cost $0.40 at most", slug="flow"):
    return operator.post(f"/api/workflows/{slug}/proposals", json={
        "kind": "limits", "budget_usd": budget, "ceiling_usd": ceiling, "reason": reason})


def _set(client, budget, ceiling, slug="flow"):
    client.portal.call(client.app.state.run_store.set_limits, slug, budget, ceiling, "owner")


def _settings(client, slug="flow"):
    return client.portal.call(client.app.state.run_store.get_workflow_settings, slug)


def _page(client):
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    return page["text"]


def test_limits_proposal_text(client, operator):
    _set(client, 100.0, 150.0)
    r = _propose(operator, 2.0, 5.0, reason="runs cost $0.40")
    assert r.status_code == 201 and r.json()["status"] == "pending", r.text
    assert _page(client) == "flow: budget $100.00 → $2.00, ceiling $150.00 → $5.00. Reason: runs cost $0.40"


def test_limits_proposal_text_none_for_unset(client, operator):
    assert _propose(operator, 2.0, None).status_code == 201
    assert "flow: budget none → $2.00, ceiling none → none. Reason: " in _page(client)


def test_limits_proposal_approve_sets(client, operator):
    _set(client, 100.0, 150.0)
    pid = _propose(operator, 2.0, 5.0).json()["id"]
    assert _settings(client)["budget_usd"] == 100.0  # nothing changes before the owner decides
    seen = []
    run_limits = client.app.state.run_limits

    real = run_limits.limits_changed

    async def limits_changed(slug):
        seen.append((slug, await client.app.state.run_store.get_workflow_settings(slug)))
        await real(slug)

    run_limits.limits_changed = limits_changed
    assert client.post(f"/api/proposals/{pid}/approve").status_code == 200
    s = _settings(client)
    assert (s["budget_usd"], s["ceiling_usd"]) == (2.0, 5.0)
    assert [(slug, (v["budget_usd"], v["ceiling_usd"])) for slug, v in seen] == [("flow", (2.0, 5.0))]
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "approved"


def test_limits_proposal_reject_keeps(client, operator):
    _set(client, 100.0, 150.0)
    pid = _propose(operator, 2.0, 5.0).json()["id"]
    assert client.post(f"/api/proposals/{pid}/reject").status_code == 200
    s = _settings(client)
    assert (s["budget_usd"], s["ceiling_usd"]) == (100.0, 150.0)


def test_limits_proposal_ceiling_below_budget_refused(client, operator):
    for budget, ceiling in ((5.0, 2.0), (5.0, 5.0)):
        r = _propose(operator, budget, ceiling)
        assert r.status_code == 422
        assert "the ceiling must be higher than the budget" in r.text
    assert _propose(operator, -1.0, None).status_code == 422
    assert client.get("/api/proposals").json() == []


def test_limits_proposal_needs_a_reason(client, operator):
    assert _propose(operator, 2.0, 5.0, reason="  ").status_code == 422


def test_limits_proposal_is_for_the_operators_own_workflow(client, operator):
    assert _propose(operator, 2.0, 5.0, slug="other").status_code == 403


def test_operator_has_no_set_tool():
    assert "propose_limits" in TOOLS and "get_limits" in TOOLS
    assert not [n for n in TOOLS if n.startswith(("set_limits", "budget"))]
    for name in TOOLS:  # nothing answers a budget ping either
        assert "ping" not in name


def test_limits_tools_call_the_api_of_this_workflow():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, dict(request.url.params),
                     request.content.decode()))
        return httpx.Response(200, json=[])

    async def run():
        api = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://t")
        mcp = HarnessMcp(api, "flow", None)
        await mcp.tool_get_limits()
        await mcp.tool_list_runs(before=12.5, limit=20)
        await mcp.tool_list_runs()
        await mcp.tool_propose_limits(2.0, None, "why")

    asyncio.run(run())
    assert seen[0][:2] == ("GET", "/api/workflows/flow/limits")
    assert seen[1][:3] == ("GET", "/api/runs", {"workflow": "flow", "before": "12.5", "limit": "20"})
    assert seen[2][2] == {"workflow": "flow"}
    assert seen[3][:2] == ("POST", "/api/workflows/flow/proposals")
    assert '"kind":"limits"' in seen[3][3].replace(" ", "")
