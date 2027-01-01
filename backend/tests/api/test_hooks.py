"""POST /hooks/<name>: a signed post starts the webhook's workflow with the posted body."""

import json
import time

import pytest

from app.webhooks import WEBHOOK_MAX_BYTES, sign
from runs_helpers import save, start, wait_status
from serving_fake import Serve

HOOK = {"id": "hook", "type": "webhook_input", "config": {}}


def _hook(client, name="orders", slug="flow", enabled=True):
    r = client.put(f"/api/webhooks/{name}", json={"slug": slug, "enabled": enabled})
    assert r.status_code == 200, r.text
    return r.json()["secret"]


def _setup(client, name="orders", nodes=(HOOK,)):
    save(client, "Flow", list(nodes), [])
    return _hook(client, name)


def _signed(secret, raw, ts=None):
    ts = str(int(time.time())) if ts is None else str(ts)
    return {"X-TeamAI-Timestamp": ts, "X-TeamAI-Signature": sign(secret, ts, raw),
            "Content-Type": "application/json"}


def _post(client, name, raw, headers):
    """Posted without the owner token the test client carries: the route needs none."""
    saved = client.headers.pop("Authorization")
    try:
        return client.post(f"/hooks/{name}", content=raw, headers=headers)
    finally:
        client.headers["Authorization"] = saved


def _logged(client, name="orders"):
    for w in client.get("/api/webhooks").json()["webhooks"]:
        if w["name"] == name:
            return [(p["status"], p["outcome"], p["run_id"]) for p in w["posts"]]
    raise AssertionError(f"no webhook {name}")


def _body_of_run(client, run_id):
    body = wait_status(client, run_id, "completed", "failed", "stopped")
    assert body["run"]["status"] == "completed", body["run"]
    done = next(e for e in body["events"] if e["type"] == "node_finished" and e["node_id"] == "hook")
    return done["payload"]["outputs"]["body"]


def _runs(client):
    return client.get("/api/runs").json()


def test_a_signed_post_starts_a_run_whose_input_is_the_body(client):
    secret = _setup(client)
    raw = json.dumps({"order": 7, "items": ["a", "b"]}).encode()
    r = _post(client, "orders", raw, _signed(secret, raw))
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    assert _body_of_run(client, run_id) == {"order": 7, "items": ["a", "b"]}
    assert _logged(client) == [(202, "started", run_id)]


def test_the_raw_bytes_are_signed(client):
    secret = _setup(client)
    raw = b'{ "b":1,  "a":[2] }'
    r = _post(client, "orders", raw, _signed(secret, raw))
    assert r.status_code == 202, r.text
    assert _body_of_run(client, r.json()["run_id"]) == {"b": 1, "a": [2]}


def test_a_non_object_json_body_is_passed_as_is(client):
    secret = _setup(client)
    raw = b"[1, 2]"
    r = _post(client, "orders", raw, _signed(secret, raw))
    assert r.status_code == 202, r.text
    assert _body_of_run(client, r.json()["run_id"]) == [1, 2]


RAW = b'{"x": 1}'


def _no_headers(secret, other):
    return {}


def _malformed_hex(secret, other):
    return {**_signed(secret, RAW), "X-TeamAI-Signature": "sha256=zz" + "0" * 62}


def _other_secret(secret, other):
    return _signed(other, RAW)


def _old(secret, other):
    return _signed(secret, RAW, int(time.time()) - 301)


def _future(secret, other):
    return _signed(secret, RAW, int(time.time()) + 310)  # 301 would be in time once the clock moves on a second


def _non_digit_timestamp(secret, other):
    return _signed(secret, RAW, f"{int(time.time())}a")


def _signed_timestamp(secret, other):  # int() would take "+<now>": the header must be plain digits
    return _signed(secret, RAW, f"+{int(time.time())}")


def _long_timestamp(secret, other):  # 13 characters, though its value is now
    return _signed(secret, RAW, f"000{int(time.time())}")


@pytest.mark.parametrize("headers", [_no_headers, _malformed_hex, _other_secret, _old, _future,
                                     _non_digit_timestamp, _signed_timestamp, _long_timestamp])
def test_each_bad_signature_is_401_and_starts_nothing(client, headers):
    secret = _setup(client)
    other = _hook(client, "other")
    r = _post(client, "orders", RAW, headers(secret, other))
    assert r.status_code == 401 and r.json()["detail"] == "bad signature"
    assert _runs(client) == []
    assert _logged(client) == [(401, "bad signature", None)]


def _logged_counts(client, name="orders"):
    for w in client.get("/api/webhooks").json()["webhooks"]:
        if w["name"] == name:
            return [(p["status"], p["outcome"], p["count"]) for p in w["posts"]]
    raise AssertionError(f"no webhook {name}")


def test_repeated_bad_posts_coalesce_and_keep_the_started_row(client):
    secret = _setup(client)
    assert _post(client, "orders", RAW, _signed(secret, RAW)).status_code == 202
    for _ in range(30):
        assert _post(client, "orders", RAW, {}).status_code == 401
    assert _logged_counts(client) == [(401, "bad signature", 30), (202, "started", 1)]


def test_alternating_refusals_keep_the_started_row(client):
    secret = _setup(client)
    assert _post(client, "orders", RAW, _signed(secret, RAW)).status_code == 202
    big = b'"' + b"x" * WEBHOOK_MAX_BYTES + b'"'
    for i in range(40):
        if i % 2:
            assert _post(client, "orders", big, {}).status_code == 413
        else:
            assert _post(client, "orders", RAW, {}).status_code == 401
    assert _logged_counts(client) == [(413, "a webhook body is at most 256 KB", 20),
                                      (401, "bad signature", 20), (202, "started", 1)]


def test_the_same_signed_post_twice_starts_one_run(client):
    secret = _setup(client)
    headers = _signed(secret, RAW)
    first = _post(client, "orders", RAW, headers)
    assert first.status_code == 202
    again = _post(client, "orders", RAW, headers)
    assert again.status_code == 409 and again.json()["detail"] == "this post was already taken"
    assert [r["id"] for r in _runs(client)] == [first.json()["run_id"]]
    assert _logged(client) == [(409, "this post was already taken", None),
                               (202, "started", first.json()["run_id"])]


def test_a_refused_launch_does_not_take_the_post(client):
    client.app.state.registry.register(Serve())
    secret = _setup(client, nodes=(HOOK, {"id": "srv", "type": "serve", "config": {}}))
    run = start(client, "flow")
    wait_status(client, run["id"], "serving")
    headers = _signed(secret, RAW)
    assert _post(client, "orders", RAW, headers).status_code == 409
    assert client.post(f"/api/runs/{run['id']}/services/srv/stop").status_code == 202
    wait_status(client, run["id"], "completed", "failed", "stopped")
    retry = _post(client, "orders", RAW, headers)  # the sender retries the very same post
    assert retry.status_code == 202, retry.text
    wait_status(client, retry.json()["run_id"], "serving")
    assert client.post(f"/api/runs/{retry.json()['run_id']}/services/srv/stop").status_code == 202
    wait_status(client, retry.json()["run_id"], "completed", "failed", "stopped")


def test_upper_case_hex_is_accepted(client):
    secret = _setup(client)
    headers = _signed(secret, RAW)
    hexpart = headers["X-TeamAI-Signature"].removeprefix("sha256=")
    headers["X-TeamAI-Signature"] = "sha256=" + hexpart.upper()
    r = _post(client, "orders", RAW, headers)
    assert r.status_code == 202, r.text


def test_a_missing_secret_entry_is_401(client):
    secret = _setup(client)
    client.app.state.webhook_secrets.delete("orders")
    r = _post(client, "orders", RAW, _signed(secret, RAW))
    assert r.status_code == 401 and _runs(client) == []


def test_an_empty_secret_fails_closed(client):
    _setup(client)
    client.app.state.webhook_secrets.set("orders", "")
    r = _post(client, "orders", RAW, _signed("", RAW))
    assert r.status_code == 401 and _runs(client) == []


def test_an_oversized_body_is_413(client):
    secret = _setup(client)
    raw = b'"' + b"x" * WEBHOOK_MAX_BYTES + b'"'
    r = _post(client, "orders", raw, _signed(secret, raw))
    assert r.status_code == 413 and r.json()["detail"] == "a webhook body is at most 256 KB"
    assert _runs(client) == []
    assert _logged(client) == [(413, "a webhook body is at most 256 KB", None)]


def test_a_body_of_exactly_the_cap_is_accepted(client):
    secret = _setup(client)
    raw = b'"' + b"x" * (WEBHOOK_MAX_BYTES - 2) + b'"'
    r = _post(client, "orders", raw, _signed(secret, raw))
    assert r.status_code == 202, r.text


def test_an_off_webhook_is_403_after_the_signature(client):
    secret = _setup(client)
    client.put("/api/webhooks/orders", json={"slug": "flow", "enabled": False})
    r = _post(client, "orders", RAW, {})
    assert r.status_code == 401
    r = _post(client, "orders", RAW, _signed(secret, RAW))
    assert r.status_code == 403 and r.json()["detail"] == "webhook is off"
    assert _runs(client) == []
    assert _logged(client) == [(403, "webhook is off", None), (401, "bad signature", None)]


@pytest.mark.parametrize("raw", [b"not json {", b"NaN", b"\xff"])
def test_a_body_that_is_not_json_is_400(client, raw):
    secret = _setup(client)
    r = _post(client, "orders", raw, _signed(secret, raw))
    assert r.status_code == 400 and r.json()["detail"] == "the body is not JSON"
    assert _runs(client) == []
    assert _logged(client) == [(400, "the body is not JSON", None)]


def test_an_unknown_webhook_is_404_and_not_logged(client):
    _setup(client)
    r = _post(client, "nope", RAW, {})
    assert r.status_code == 404 and r.json()["detail"] == "no such webhook"
    assert _logged(client) == []


def test_a_serving_run_gives_409_and_is_logged(client):
    client.app.state.registry.register(Serve())
    secret = _setup(client, nodes=(HOOK, {"id": "srv", "type": "serve", "config": {}}))
    run = start(client, "flow")
    wait_status(client, run["id"], "serving")
    r = _post(client, "orders", RAW, _signed(secret, RAW))
    assert r.status_code == 409 and r.json()["detail"] == "a run of this workflow is serving: stop it first"
    assert _logged(client) == [(409, "a run of this workflow is serving: stop it first", None)]
    assert client.post(f"/api/runs/{run['id']}/services/srv/stop").status_code == 202
    wait_status(client, run["id"], "completed", "failed", "stopped")


def test_a_workflow_that_lost_its_webhook_input_gives_409(client):
    secret = _setup(client)
    wf = client.get("/api/workflows/flow").json()
    wf = wf.get("workflow", wf)
    wf["nodes"] = [n for n in wf["nodes"] if n["type"] != "webhook_input"]
    assert client.put("/api/workflows/flow", json=wf).status_code == 200
    r = _post(client, "orders", RAW, _signed(secret, RAW))
    assert r.status_code == 409 and r.json()["detail"] == "workflow flow has no Webhook input"
    assert _runs(client) == []
    assert _logged(client) == [(409, "workflow flow has no Webhook input", None)]


def test_no_token_is_needed_and_a_token_does_not_help(client):
    secret = _setup(client)
    owner = {"Authorization": client.headers["Authorization"]}
    r = client.post("/hooks/orders", content=RAW, headers={**owner, **_signed("wrong", RAW)})
    assert r.status_code == 401 and r.json()["detail"] == "bad signature"
    r = _post(client, "orders", RAW, _signed(secret, RAW))  # no token at all
    assert r.status_code == 202, r.text


def test_a_workflow_that_does_not_validate_gives_409_with_its_issues(client):
    secret = _setup(client)
    store = client.app.state.workflow_store  # a node whose type is gone since the save, e.g. an uninstalled pack
    wf = store.load("flow")
    store.save(wf.model_copy(update={"nodes": [*wf.nodes, wf.nodes[-1].model_copy(update={"id": "odd", "type": "no_such_type"})]}))
    r = _post(client, "orders", RAW, _signed(secret, RAW))
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["issues"]
    assert _runs(client) == []
    assert _logged(client) == [(409, "the workflow does not validate", None)]


def test_a_deeply_nested_body_is_400(client):
    secret = _setup(client)
    raw = b"[" * 100000
    r = _post(client, "orders", raw, _signed(secret, raw))
    assert r.status_code == 400 and r.json()["detail"] == "the body is not JSON"
    assert _runs(client) == []
    assert _logged(client) == [(400, "the body is not JSON", None)]


def test_a_repeated_post_id_starts_one_run(client):
    secret = _setup(client)
    raw = b'{"n": 1}'
    now = int(time.time())
    first = _post(client, "orders", raw, {**_signed(secret, raw, now), "X-TeamAI-Post-Id": "order-1"})
    assert first.status_code == 202, first.text
    run_id = first.json()["run_id"]
    again = _post(client, "orders", raw, {**_signed(secret, raw, now + 1), "X-TeamAI-Post-Id": "order-1"})
    assert again.status_code == 200, again.text
    assert again.json() == {"run_id": run_id, "duplicate": True}
    assert len(_runs(client)) == 1
    assert [s for s, _, _ in _logged(client)] == [202]  # the duplicate is not logged as a refusal


def test_a_bad_post_id_is_400(client):
    secret = _setup(client)
    raw = b'{"n": 1}'
    r = _post(client, "orders", raw, {**_signed(secret, raw), "X-TeamAI-Post-Id": "a b"})
    assert r.status_code == 400
    assert r.json()["detail"] == "bad post id"
    assert _runs(client) == []


def test_no_post_id_works_as_before(client):
    secret = _setup(client)
    raw = b'{"n": 1}'
    a = _post(client, "orders", raw, _signed(secret, raw, int(time.time())))
    b = _post(client, "orders", raw, _signed(secret, raw, int(time.time()) + 1))
    assert a.status_code == 202 and b.status_code == 202
    assert a.json()["run_id"] != b.json()["run_id"]


def test_a_junk_post_never_reads_the_secret_store(client, monkeypatch):
    from app.store.webhook_secrets import WebhookSecrets
    secret = _setup(client)
    calls = []
    real = WebhookSecrets.get
    monkeypatch.setattr(WebhookSecrets, "get", lambda self, n: calls.append(n) or real(self, n))
    raw = b"{}"
    assert _post(client, "orders", raw, {}).status_code == 401
    stale = _signed(secret, raw, int(time.time()) - 10_000)
    assert _post(client, "orders", raw, stale).status_code == 401
    assert calls == []
    assert _post(client, "orders", raw, _signed(secret, raw)).status_code == 202
    assert calls == ["orders"]


def test_a_duplicate_id_with_a_bad_signature_is_401(client):
    secret = _setup(client)
    raw = b"{}"
    ok = _post(client, "orders", raw, {**_signed(secret, raw), "X-TeamAI-Post-Id": "p1"})
    assert ok.status_code == 202
    bad = _post(client, "orders", raw, {**_signed("wrong", raw), "X-TeamAI-Post-Id": "p1"})
    assert bad.status_code == 401


def test_post_ids_are_per_webhook(client):
    secret = _setup(client)
    other = _hook(client, "second")
    raw = b"{}"
    a = _post(client, "orders", raw, {**_signed(secret, raw), "X-TeamAI-Post-Id": "same"})
    b = _post(client, "second", raw, {**_signed(other, raw), "X-TeamAI-Post-Id": "same"})
    assert a.status_code == 202 and b.status_code == 202
    assert a.json()["run_id"] != b.json()["run_id"]
    assert len(_runs(client)) == 2


def test_a_post_id_in_flight_is_reserved(client, monkeypatch):
    import threading
    import app.api.hooks as hooks
    secret = _setup(client)
    raw = b"{}"
    entered, release_it = threading.Event(), threading.Event()
    real = hooks.launch_run

    async def slow(*a, **kw):
        import asyncio
        entered.set()
        while not release_it.is_set():
            await asyncio.sleep(0.01)
        return await real(*a, **kw)

    monkeypatch.setattr(hooks, "launch_run", slow)
    first = {}
    t = threading.Thread(target=lambda: first.update(
        r=_post(client, "orders", raw, {**_signed(secret, raw), "X-TeamAI-Post-Id": "p1"})))
    t.start()
    assert entered.wait(10)
    try:  # the first post holds the client's token popped, so this goes out without it too
        second = client.post("/hooks/orders", content=raw,
                             headers={**_signed(secret, raw, int(time.time()) + 1), "X-TeamAI-Post-Id": "p1"})
    finally:
        release_it.set()
    assert second.status_code == 409
    assert second.json()["detail"] == "this post is being taken"
    release_it.set()
    t.join(10)
    assert first["r"].status_code == 202
    assert len(_runs(client)) == 1
    assert client.app.state.webhook_reserved == {}


def test_a_refused_post_releases_its_post_id(client, monkeypatch):
    import app.api.hooks as hooks
    from fastapi import HTTPException

    async def refuse(*a, **kw):
        raise HTTPException(409, "serving")
    monkeypatch.setattr(hooks, "launch_run", refuse)
    secret = _setup(client)
    raw = b"{}"
    r = _post(client, "orders", raw, {**_signed(secret, raw), "X-TeamAI-Post-Id": "p1"})
    assert r.status_code == 409
    assert client.app.state.webhook_reserved == {}


def test_only_the_newest_post_ids_are_kept(client, monkeypatch):
    import app.store.runs as runs_mod
    monkeypatch.setattr(runs_mod, "WEBHOOK_POST_IDS_KEEP", 3)
    secret = _setup(client)
    raw = b"{}"
    for i in range(5):
        r = _post(client, "orders", raw, {**_signed(secret, raw, int(time.time()) + i), "X-TeamAI-Post-Id": f"p{i}"})
        assert r.status_code == 202
    again = _post(client, "orders", raw, {**_signed(secret, raw, int(time.time()) + 9), "X-TeamAI-Post-Id": "p4"})
    assert again.status_code == 200 and again.json()["duplicate"] is True
    old = _post(client, "orders", raw, {**_signed(secret, raw, int(time.time()) + 10), "X-TeamAI-Post-Id": "p0"})
    assert old.status_code == 202  # forgotten, so it starts a new run
