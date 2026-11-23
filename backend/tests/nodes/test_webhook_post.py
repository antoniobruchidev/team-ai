import json
import time
from types import SimpleNamespace

import httpx
import pytest
import respx

import app.posting
from app.engine.runner import NodeContext
from app.nodes.base import NodeError
from app.nodes.builtin.webhook_post import WebhookPost
from app.hooks_common import POST_ID_RE
from app.posting import DirectPoster, make_post_id
from app.webhooks import sign

URL = "https://hooks.example.test/orders"
SECRET = "s3cret-value"


class Store:
    def __init__(self, found=None):
        self.found = found if found is not None else {"orders": {"url": URL, "secret": SECRET}}

    def get(self, name):
        return self.found.get(name)


def _ctx(poster, node_id="n1", iteration=0):
    manager = SimpleNamespace(poster=poster)
    live = SimpleNamespace(run_id="run7", goal={})
    return NodeContext(manager, live, node_id, iteration)


async def _run(ctx, destination="orders", body=None):
    node = WebhookPost()
    return await node.run(ctx, {"body": body if body is not None else {"a": 1}}, node.Config(destination=destination))


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    async def instant(_):
        return None
    monkeypatch.setattr(app.posting, "_wait", instant)


def test_it_asks_for_a_destination():
    node = WebhookPost()
    assert node.missing(node.Config()) == ["pick the destination to post to"]
    assert node.missing(node.Config(destination="orders")) == []
    assert node.effect(node.Config()) == "read"


@respx.mock
async def test_posts_signed_body_with_post_id():
    route = respx.post(URL).respond(202, json={"run_id": "r1"})
    before = time.time()
    await _run(_ctx(DirectPoster(Store())), body={"a": 1})
    req = route.calls.last.request
    ts = req.headers["X-TeamAI-Timestamp"]
    assert before - 1 <= int(ts) <= time.time() + 1
    assert req.headers["X-TeamAI-Signature"] == sign(SECRET, ts, req.content)
    assert req.headers["X-TeamAI-Post-Id"] == "run7.n1.0"
    assert req.headers["Content-Type"] == "application/json"
    assert json.loads(req.content) == {"a": 1}


@respx.mock
async def test_unknown_destination_fails_the_node():
    with pytest.raises(NodeError) as e:
        await _run(_ctx(DirectPoster(Store())), destination="nowhere")
    assert str(e.value) == "destination nowhere is not set in Settings → Webhooks"


@respx.mock
async def test_retries_then_fails_on_500():
    route = respx.post(URL).respond(500, text="boom")
    with pytest.raises(NodeError) as e:
        await _run(_ctx(DirectPoster(Store())))
    assert route.call_count == 3
    assert "500" in str(e.value) and "boom" in str(e.value)
    assert SECRET not in str(e.value)


@respx.mock
async def test_a_refusal_is_not_retried():
    route = respx.post(URL).respond(401, text="bad signature")
    with pytest.raises(NodeError, match="orders answered 401: bad signature"):
        await _run(_ctx(DirectPoster(Store())))
    assert route.call_count == 1


@respx.mock
async def test_a_dropped_connection_is_retried_and_names_no_url():
    route = respx.post(URL).mock(side_effect=httpx.ConnectError("no route to hooks.example.test"))
    with pytest.raises(NodeError) as e:
        await _run(_ctx(DirectPoster(Store())))
    assert route.call_count == 3
    assert str(e.value) == "orders could not be reached (ConnectError)"


@respx.mock
async def test_reply_is_output():
    respx.post(URL).respond(202, json={"run_id": "r1"})
    assert await _run(_ctx(DirectPoster(Store()))) == {"reply": {"run_id": "r1"}}


@respx.mock
async def test_an_empty_reply_is_an_empty_object():
    respx.post(URL).respond(200)
    assert await _run(_ctx(DirectPoster(Store()))) == {"reply": {}}


async def test_without_a_poster_the_node_fails():
    with pytest.raises(NodeError, match="webhook posts are not set up here"):
        await _run(_ctx(None))


def _save(client, name, nodes, edges):
    wf = client.post("/api/workflows", json={"name": name}).json()
    goal = {"id": "goal", "type": "goal", "config": {"objective": "go", "criteria": ["x"]}}
    wf["nodes"], wf["edges"] = [goal, {"id": "operator", "type": "operator"}, *nodes], edges
    r = client.put(f"/api/workflows/{wf['slug']}", json=wf)
    assert r.status_code == 200, r.text
    return r.json()["workflow"]


def _wait(client, run_id, timeout=10.0):
    deadline = time.monotonic() + timeout
    while True:
        body = client.get(f"/api/runs/{run_id}").json()
        if body["run"]["status"] in ("completed", "failed", "stopped"):
            return body
        assert time.monotonic() < deadline, f"run stuck in {body['run']['status']}"
        time.sleep(0.02)


def test_end_to_end_into_teamai_webhook(client):
    target = _save(client, "Target", [{"id": "hook", "type": "webhook_input", "config": {}}], [])
    secret = client.put("/api/webhooks/orders", json={"slug": target["slug"], "enabled": True}).json()["secret"]
    client.app.state.destinations.put("orders", "http://testserver/hooks/orders", secret)
    client.app.state.run_manager.poster = DirectPoster(
        client.app.state.destinations, transport=httpx.ASGITransport(app=client.app))
    sender = _save(client, "Sender", [
        {"id": "inp", "type": "webhook_input", "config": {"sample": {"hello": "world"}}},
        {"id": "post", "type": "webhook_post", "config": {"destination": "orders"}},
    ], [{"id": "e1", "source": "inp", "source_port": "body", "target": "post", "target_port": "body"}])
    run = client.post(f"/api/workflows/{sender['slug']}/runs", json={}).json()
    done = _wait(client, run["id"])
    assert done["run"]["status"] == "completed", done["events"][-3:]
    posted = next(e for e in done["events"] if e["type"] == "node_finished" and e["node_id"] == "post")
    started = posted["payload"]["outputs"]["reply"]["run_id"]
    target_run = _wait(client, started)
    assert target_run["run"]["status"] == "completed"
    got = next(e for e in target_run["events"] if e["type"] == "node_finished" and e["node_id"] == "hook")
    assert got["payload"]["outputs"]["body"] == {"hello": "world"}


@pytest.mark.parametrize("node_id", ["has space", "caf\u00e9-\u2603", "n" * 200, "a" * 120])
def test_post_ids_always_fit(node_id):
    assert POST_ID_RE.fullmatch(make_post_id("run7", node_id, 3))


def test_post_id_is_plain_for_a_plain_node_and_distinct_for_cleaned_ones():
    assert make_post_id("run7", "n1", 0) == "run7.n1.0"
    a, b = make_post_id("run7", "a b", 0), make_post_id("run7", "a?b", 0)
    assert a != b and a == make_post_id("run7", "a b", 0)


@respx.mock
@pytest.mark.parametrize("status", [408, 429])
async def test_408_and_429_retry(status):
    route = respx.post(URL).respond(status, text="slow down")
    with pytest.raises(NodeError, match=str(status)):
        await _run(_ctx(DirectPoster(Store())))
    assert route.call_count == 3


@respx.mock
@pytest.mark.parametrize("body", [float("nan"), {"x": object()}])
async def test_a_body_that_is_not_json_fails_the_node(body):
    route = respx.post(URL).respond(202, json={})
    with pytest.raises(NodeError, match="^the body is not JSON$"):
        await _run(_ctx(DirectPoster(Store())), body=body)
    assert route.call_count == 0


@respx.mock
async def test_a_retry_keeps_the_id_and_re_signs(monkeypatch):
    route = respx.post(URL).mock(side_effect=[httpx.Response(500), httpx.Response(202, json={})])
    clock = iter([1_000_000.0, 1_000_005.0])
    monkeypatch.setattr(app.posting, "time", SimpleNamespace(time=lambda: next(clock)))
    await _run(_ctx(DirectPoster(Store())))
    first, second = (c.request for c in route.calls)
    assert first.headers["X-TeamAI-Post-Id"] == second.headers["X-TeamAI-Post-Id"]
    assert first.headers["X-TeamAI-Timestamp"] != second.headers["X-TeamAI-Timestamp"]
    for req in (first, second):
        assert req.headers["X-TeamAI-Signature"] == sign(SECRET, req.headers["X-TeamAI-Timestamp"], req.content)
