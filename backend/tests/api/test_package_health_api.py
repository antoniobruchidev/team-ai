"""Package instances (owner-only) and POST /package-health/<name>, the signed health post a package sends."""

import json
import time

import pytest

from app.webhooks import sign


GOAL = {"id": "goal", "type": "goal", "config": {"objective": "x", "criteria": ["y"]}}
OPERATOR = {"id": "operator", "type": "operator"}
HOOK = {"id": "hook", "type": "webhook_input", "config": {}}


def _instance(client, name="box-1", slug="flow", version=1):
    if not client.get(f"/api/packages?slug={slug}").json():
        wf = client.post("/api/workflows", json={"name": slug}).json()
        wf["nodes"], wf["edges"] = [GOAL, OPERATOR, HOOK], []
        assert client.put(f"/api/workflows/{wf['slug']}", json=wf).status_code == 200
        assert client.post(f"/api/packages/{slug}").status_code == 201
    r = client.post("/api/packages/instances", json={"name": name, "slug": slug, "version": version})
    assert r.status_code == 201, r.text
    return r.json()


def _post(client, name, raw, secret=None, post_id=None, ts=None):
    """Posted without the owner token the test client carries: the route needs none."""
    headers = {"Content-Type": "application/json"}
    if secret is not None:
        ts = str(int(time.time())) if ts is None else str(ts)
        headers |= {"X-TeamAI-Timestamp": ts, "X-TeamAI-Signature": sign(secret, ts, raw)}
    if post_id is not None:
        headers["X-TeamAI-Post-Id"] = post_id
    saved = client.headers.pop("Authorization")
    try:
        return client.post(f"/package-health/{name}", content=raw, headers=headers)
    finally:
        client.headers["Authorization"] = saved


def _beat(id="hb-1", slug="flow", version=1, last_ok_at=None):
    return json.dumps({"kind": "heartbeat", "id": id, "at": time.time(), "package": {"slug": slug, "version": version},
                       "interval_s": 300, "last_ok_at": last_ok_at}).encode()


def _failure(id="f-1"):
    return json.dumps({"kind": "failure", "id": id, "at": time.time(), "run_id": "r1", "node": "fetch",
                       "error": "boom"}).encode()


def test_the_secret_is_only_in_the_create_reply(client):
    body = _instance(client)
    assert body["name"] == "box-1" and body["slug"] == "flow" and body["version"] == 1 and body["state"] == "ok"
    assert len(body["secret"]) >= 32
    listed = client.get("/api/packages/instances").json()
    assert [i["name"] for i in listed] == ["box-1"] and all("secret" not in i for i in listed)
    assert body["secret"] not in json.dumps(listed)
    assert client.app.state.package_secrets.get("box-1") == body["secret"]


def test_create_refuses_bad_names_and_repeats(client):
    assert client.post("/api/packages/instances", json={"name": "Box", "slug": "flow", "version": 1}).status_code == 422
    assert client.post("/api/packages/instances", json={"name": "box-1\n", "slug": "flow", "version": 1}).status_code == 422
    _instance(client)
    assert client.post("/api/packages/instances", json={"name": "box-1", "slug": "flow", "version": 1}).status_code == 409
    assert client.post("/api/packages/instances", json={"name": "box-2", "slug": "flow", "version": 9}).status_code == 404
    assert client.post("/api/packages/instances", json={"name": "box-2", "slug": "other", "version": 1}).status_code == 404


def test_delete_forgets_the_instance_and_its_secret(client):
    _instance(client)
    assert client.delete("/api/packages/instances/box-1").status_code == 200
    assert client.get("/api/packages/instances").json() == []
    assert client.app.state.package_secrets.get("box-1") is None
    assert client.delete("/api/packages/instances/box-1").status_code == 404


def test_an_operator_token_gets_403_on_the_instance_writes(client, operator):
    _instance(client)
    # Listing is the Operator's too, for its own workflow (tests/operator/test_deploy_tools.py).
    r = operator.get("/api/packages/instances")
    assert r.status_code == 200 and [x["name"] for x in r.json()] == ["box-1"]
    for row in r.json():
        assert set(row) == {"name", "slug", "version", "interval_s", "created_at", "last_beat_at", "last_ok_at",
                            "state", "incident_at", "incident_event_at", "failures"}
    assert operator.post("/api/packages/instances", json={"name": "box-2", "slug": "flow", "version": 1}).status_code == 403
    assert operator.delete("/api/packages/instances/box-1").status_code == 403


def test_route_statuses_in_order(client):
    secret = _instance(client)["secret"]
    assert _post(client, "nope", _beat(), secret).status_code == 404
    assert _post(client, "nope", b"x" * (64 * 1024 + 1)).status_code == 404  # nothing about an unknown name
    assert _post(client, "box-1", b"x" * (64 * 1024 + 1), secret).status_code == 413
    assert _post(client, "box-1", _beat()).status_code == 401  # unsigned
    assert _post(client, "box-1", _beat(), "wrong-secret").status_code == 401
    assert _post(client, "box-1", _beat(), secret, ts=int(time.time()) - 1000).status_code == 401
    assert _post(client, "box-1", b"not json", secret).status_code == 400
    assert _post(client, "box-1", json.dumps({"kind": "hello", "id": "x"}).encode(), secret).status_code == 400
    assert _post(client, "box-1", json.dumps([1]).encode(), secret).status_code == 400
    r = _post(client, "box-1", _beat(version=2), secret)
    assert r.status_code == 400 and r.json()["detail"] == "this health post is from another package"
    other = json.loads(_failure("f-other"))
    other["package"] = {"slug": "flow", "version": 2}
    r = _post(client, "box-1", json.dumps(other).encode(), secret)
    assert r.status_code == 400 and r.json()["detail"] == "this health post is from another package"
    assert _post(client, "box-1", _beat(), secret).status_code == 202
    assert client.get("/api/packages/instances").json()[0]["last_beat_at"] is not None


def test_a_known_id_is_a_duplicate(client):
    secret = _instance(client)["secret"]
    assert _post(client, "box-1", _failure("f-1"), secret, post_id="f-1").status_code == 202
    again = _post(client, "box-1", _failure("f-1"), secret, post_id="f-1")
    assert again.status_code == 200 and again.json() == {"duplicate": True}
    [row] = client.get("/api/packages/instances").json()
    assert row["state"] == "failing" and row["failures"] == 1


def test_a_post_needs_its_signed_body_id(client):
    secret = _instance(client)["secret"]
    no_id = json.loads(_failure())
    del no_id["id"]
    for body in (no_id, {**no_id, "id": 7}, {**no_id, "id": "bad id"}):
        r = _post(client, "box-1", json.dumps(body).encode(), secret, post_id="f-2")  # the header is no stand-in
        assert r.status_code == 400 and r.json()["detail"] == "a health post needs its id"
    raw = _failure("f-1")
    assert _post(client, "box-1", raw, secret, post_id="h-1").status_code == 202
    replay = _post(client, "box-1", raw, secret, post_id="h-2")  # the same signed body under a new header id
    assert replay.status_code == 200 and replay.json() == {"duplicate": True}
    assert client.get("/api/packages/instances").json()[0]["failures"] == 1


def test_a_refused_heartbeat_is_not_taken(client):
    secret = _instance(client)["secret"]
    assert _post(client, "box-1", _beat("hb-1", version=2), secret).status_code == 400
    assert _post(client, "box-1", _beat("hb-1"), secret).status_code == 202  # the same id, corrected


def test_a_failing_notice_keeps_the_id_taken(client):
    secret = _instance(client)["secret"]

    async def broken(slug, text):
        raise RuntimeError("bot down")

    client.app.state.package_health.notify = broken
    with pytest.raises(RuntimeError):
        _post(client, "box-1", _failure("f-1"), secret)
    assert _post(client, "box-1", _failure("f-1"), secret).json() == {"duplicate": True}
    assert client.get("/api/packages/instances").json()[0]["state"] == "failing"


def test_a_failure_wakes_the_workflows_operator(client):
    secret = _instance(client)["secret"]
    assert _post(client, "box-1", _failure(), secret).status_code == 202
    store = client.app.state.run_store
    [row] = client.portal.call(store.wakes_open, "flow")
    assert row["port"] == "package" and json.loads(row["value_json"])["event"] == "failure"
