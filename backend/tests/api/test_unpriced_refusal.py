"""A workflow with a budget refuses to start while a paid service or model it uses has no price."""

import json
import time

import httpx
from pydantic import BaseModel

from app.nodes.base import NodeType, Port
from app.superop.mcp_server import SuperMcp
from app.webhooks import sign
from runs_helpers import edge, save
from test_mcp_server import Session

HOOK = {"id": "hook", "type": "webhook_input", "config": {}}
TAIL = ". Add the price in Settings, or remove the budget."


class _Cfg(BaseModel):
    pass


def _svc_type(name: str, service: str) -> NodeType:
    async def run(self, ctx, inputs, config):
        return {"out": "done"}

    cls = type(name, (NodeType,), {"family": "library", "title": name, "Config": _Cfg, "name": name,
                                   "services": (service,), "outputs": [Port("out", "text")], "run": run})
    return cls()


def _flow(client, *services: str, slug_name="flow"):
    """A workflow with one node per service; each service gets its own registered type."""
    nodes = []
    for i, service in enumerate(services):
        name = f"lib_{service.replace('-', '_')}"
        try:
            client.app.state.registry.get(name)
        except KeyError:
            client.app.state.registry.register(_svc_type(name, service))
        nodes.append({"id": f"n{i}", "type": name})
    return save(client, slug_name, nodes, [])["slug"]


def _budget(client, slug, budget=5.0):
    r = client.put(f"/api/workflows/{slug}/limits", json={"budget_usd": budget, "ceiling_usd": None})
    assert r.status_code == 200, r.text


def _price(client, service, price=1.5):
    r = client.put(f"/api/settings/services/services/{service}",
                   json={"title": service, "charge": "unit", "unit": "page", "price": price, "create": True})
    assert r.status_code == 200, r.text


def _runs(client, slug):
    return client.get(f"/api/runs?workflow={slug}").json()


def _refusal(items: str) -> str:
    return f"this workflow has a budget, and no price is set for: {items}{TAIL}"


def test_a_budgeted_workflow_with_an_unpriced_service_is_refused(client):
    slug = _flow(client, "pdf-parse")
    _budget(client, slug)
    r = client.post(f"/api/workflows/{slug}/runs", json={})
    assert r.status_code == 409
    assert r.json()["detail"] == _refusal("service pdf-parse (node n0)")
    assert _runs(client, slug) == []


def test_a_budget_of_zero_is_a_budget(client):
    slug = _flow(client, "pdf-parse")
    _budget(client, slug, 0.0)
    r = client.post(f"/api/workflows/{slug}/runs", json={})
    assert r.status_code == 409 and r.json()["detail"] == _refusal("service pdf-parse (node n0)")
    assert _runs(client, slug) == []


def test_a_service_in_the_catalog_with_no_price_is_refused(client):
    slug = _flow(client, "ocr")
    r = client.put("/api/settings/services/services/ocr",
                   json={"title": "OCR", "charge": "unit", "unit": "page", "create": True})
    assert r.status_code == 200, r.text
    _budget(client, slug)
    r = client.post(f"/api/workflows/{slug}/runs", json={})
    assert r.status_code == 409 and r.json()["detail"] == _refusal("service ocr (node n0)")


def test_the_same_workflow_with_no_budget_starts(client):
    slug = _flow(client, "pdf-parse")
    r = client.post(f"/api/workflows/{slug}/runs", json={})
    assert r.status_code == 201, r.text


def test_it_starts_once_the_price_is_set(client):
    slug = _flow(client, "pdf-parse")
    _budget(client, slug)
    assert client.post(f"/api/workflows/{slug}/runs", json={}).status_code == 409
    _price(client, "pdf-parse")
    r = client.post(f"/api/workflows/{slug}/runs", json={})
    assert r.status_code == 201, r.text


def test_a_partial_run_is_refused_too(client):
    slug = _flow(client, "pdf-parse")
    _budget(client, slug)
    for body in ({"from_node": "n0"}, {"from_node": "n0", "continue_downstream": False}, {"step": True}):
        r = client.post(f"/api/workflows/{slug}/runs", json=body)
        assert r.status_code == 409, body
        assert r.json()["detail"] == _refusal("service pdf-parse (node n0)")
    assert _runs(client, slug) == []


def test_more_than_five_are_summarised(client):
    services = [f"svc-{c}" for c in "abcdefg"]
    slug = _flow(client, *services)
    _budget(client, slug)
    r = client.post(f"/api/workflows/{slug}/runs", json={})
    assert r.status_code == 409
    shown = ", ".join(f"service svc-{c} (node n{i})" for i, c in enumerate("abcde"))
    assert r.json()["detail"] == _refusal(f"{shown} and 2 more")


def test_limits_lists_unpriced(client):
    slug = _flow(client, "pdf-parse")
    save(client, "llm", [{"id": "l", "type": "llm_call", "config": {"provider": "nowhere", "model": "m"}}], [])
    body = client.get(f"/api/workflows/{slug}/limits").json()
    assert body["budget_usd"] is None  # listed whatever the budget
    assert body["unpriced"] == [{"node": "n0", "what": "service", "name": "pdf-parse"}]
    assert client.get("/api/workflows/llm/limits").json()["unpriced"] == [
        {"node": "l", "what": "model", "name": "nowhere/m"}]
    _price(client, "pdf-parse")
    assert client.get(f"/api/workflows/{slug}/limits").json()["unpriced"] == []


async def test_the_super_operators_start_run_gets_the_refusal(client):
    slug = _flow(client, "pdf-parse")
    _budget(client, slug)
    token = client.app.state.tokens.issue_super()
    direct = client.post(f"/api/super/agent/workflows/{slug}/runs", headers={"Authorization": f"Bearer {token}"})
    assert direct.status_code == 409 and direct.json()["detail"] == _refusal("service pdf-parse (node n0)")

    def forward(request: httpx.Request) -> httpx.Response:  # the tool's request, answered by the real app
        r = client.request(request.method, request.url.raw_path.decode(), content=request.content,
                           headers={"Authorization": f"Bearer {token}"})
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": "application/json"})

    api = httpx.AsyncClient(base_url="http://harness", transport=httpx.MockTransport(forward))
    async with api, Session(SuperMcp(api, None)) as s:
        result = (await s.request("tools/call", {"name": "start_run", "arguments": {"slug": slug}}))["result"]
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert _refusal("service pdf-parse (node n0)") in json.loads(text)["detail"]
    assert _runs(client, slug) == []


def test_a_webhook_run_is_refused_the_same_way(client):
    client.app.state.registry.register(_svc_type("lib_pdf", "pdf-parse"))
    slug = save(client, "flow", [HOOK, {"id": "p", "type": "lib_pdf"}], [edge(1, "p", "out", "goal", "result")])["slug"]
    _budget(client, slug)
    r = client.put("/api/webhooks/orders", json={"slug": slug, "enabled": True})
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    raw = b'{"order": 7}'
    ts = str(int(time.time()))
    saved = client.headers.pop("Authorization")
    try:
        r = client.post("/hooks/orders", content=raw, headers={
            "X-TeamAI-Timestamp": ts, "X-TeamAI-Signature": sign(secret, ts, raw), "Content-Type": "application/json"})
    finally:
        client.headers["Authorization"] = saved
    assert r.status_code == 409
    assert r.json()["detail"] == _refusal("service pdf-parse (node p)")
    assert _runs(client, slug) == []


def test_a_budgeted_workflow_with_a_free_model_starts(client):
    sm = "/api/settings/models"
    r = client.put(f"{sm}/providers/acme",
                   json={"kind": "openai_compat", "base_url": "https://api.acme.example/v1", "file": "local"})
    assert r.status_code == 200, r.text
    assert client.put(f"{sm}/models/acme/m", json={"file": "local"}).status_code == 200
    slug = save(client, "freeflow", [{"id": "l", "type": "llm_call", "config": {"provider": "acme", "model": "m"}}], [])["slug"]
    _budget(client, slug)
    r = client.post(f"/api/workflows/{slug}/runs", json={})
    assert r.status_code == 409 and r.json()["detail"] == _refusal("model acme/m (node l)")
    assert client.put(f"{sm}/models/acme/m", json={"free": True, "file": "local"}).status_code == 200
    r = client.post(f"/api/workflows/{slug}/runs", json={})
    assert r.status_code == 201, r.text


def test_a_live_apply_that_adds_an_unpriced_service_is_refused(client):
    """A budgeted live run never picks up spending its budget could not see."""
    from runs_helpers import human_workflow, wait_status

    wf = human_workflow(client, "flow")
    _budget(client, "flow")
    run = client.post("/api/workflows/flow/runs", json={}).json()
    wait_status(client, run["id"], "waiting")
    try:
        client.app.state.registry.get("lib_pdf_parse")
    except KeyError:
        client.app.state.registry.register(_svc_type("lib_pdf_parse", "pdf-parse"))
    wf["nodes"].append({"id": "n9", "type": "lib_pdf_parse"})
    assert client.put("/api/workflows/flow", json=wf).status_code == 200
    r = client.post(f"/api/runs/{run['id']}/apply")
    assert r.status_code == 409 and r.json()["detail"] == _refusal("service pdf-parse (node n9)")
    events = client.get(f"/api/runs/{run['id']}").json()["events"]
    assert not any(e["type"] == "workflow_applied" for e in events)
    _price(client, "pdf-parse")
    assert client.post(f"/api/runs/{run['id']}/apply").status_code == 202
    client.post(f"/api/runs/{run['id']}/stop")
