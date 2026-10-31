import time

import pytest
from runs_helpers import edge, save, start, wait_event, wait_status

from fake_telegram import FakeTelegram

WRITE = {"id": "py", "type": "python_code", "title": "Send",
         "config": {"code": "result = inputs['input'] + '!'", "effect": "write"}}


def _write_flow(client):
    return save(
        client, "Flow",
        [{"id": "src", "type": "text", "config": {"text": "hi"}}, WRITE],
        [edge(1, "src", "text", "py", "input"), edge(2, "py", "result", "goal", "result")],
    )


def _requested(client, run_id):
    body = wait_event(client, run_id, "write_approval_requested")
    [ev] = [e for e in body["events"] if e["type"] == "write_approval_requested"]
    return ev["payload"]["approval_id"]


@pytest.fixture
def fake(client):
    f = FakeTelegram()
    svc = client.app.state.telegram
    svc._api_factory = f.factory()
    svc._autostart = False
    svc._backoff_s = 0.001
    return f


def _pair(client, fake):
    svc = client.app.state.telegram
    assert client.put("/api/telegram", json={"bot_token": "123:abc"}).status_code == 200
    fake.push_message(chat_id=42, text=f"/pair {svc.status()['pairing_code']}")
    client.portal.call(fake.drain, svc)


def test_only_the_owner_decides_a_write(client, operator):
    _write_flow(client)
    run = start(client, "flow")
    aid = _requested(client, run["id"])
    assert wait_status(client, run["id"], "waiting")
    url = f"/api/runs/{run['id']}/approvals/{aid}"
    assert operator.post(url, json={"approve": True}).status_code == 403
    r = operator.post(f"/api/runs/{run['id']}/input", json={"node_id": "py", "value": "x"})
    assert r.status_code == 409
    assert client.post(f"/api/runs/{run['id']}/approvals/{aid + 1}", json={"approve": True}).status_code == 409
    assert client.post(url, json={"approve": True, "reason": None}).status_code == 202
    body = wait_status(client, run["id"], "completed", "failed", "stopped")
    assert body["run"]["status"] == "completed" and body["run"]["goal_result"] == "hi!"
    assert client.post(url, json={"approve": True}).status_code == 404  # no longer live


def test_the_bot_approve_button_decides_the_write(client, fake):
    _pair(client, fake)
    _write_flow(client)
    run = start(client, "flow")
    aid = _requested(client, run["id"])
    deadline = time.monotonic() + 10  # the page is sent just after its `notified` event is stored
    while not fake.sent[-1][1].startswith("[flow]"):
        assert time.monotonic() < deadline, "the write page was not sent"
        time.sleep(0.02)
    page = fake.sent[-1][1]
    assert page.startswith("[flow] Flow: Send wants to run. Inputs: {\"input\": \"hi\"}. Config: {\"code\": ")
    assert page.endswith("I will keep messaging until you tap Approve or Reject.")
    svc = client.app.state.telegram
    fake.push_callback(chat_id=42, data=f"wr:a:{aid}", callback_id="cbq")
    client.portal.call(fake.drain, svc)
    body = wait_status(client, run["id"], "completed", "failed", "stopped")
    assert body["run"]["status"] == "completed"
    [decided] = [e for e in body["events"] if e["type"] == "write_approval_decided"]
    assert decided["payload"] == {"approval_id": aid, "approved": True, "reason": None, "via": "telegram"}
    assert any(e["type"] == "acknowledged" for e in body["events"])
    assert fake.answered[-1] == ("cbq", "Approved")
    # a repeated tap on the decided approval does nothing and does not break the poller
    fake.push_callback(chat_id=42, data=f"wr:r:{aid}", callback_id="cb2")
    client.portal.call(fake.drain, svc)
    assert fake.answered[-1] == ("cb2", "Already decided")
    after = client.get(f"/api/runs/{run['id']}").json()["events"]
    assert [e["type"] for e in after].count("write_approval_decided") == 1


def test_run_from_here_on_a_write_node_waits(client):
    _write_flow(client)
    first = start(client, "flow")
    client.post(f"/api/runs/{first['id']}/approvals/{_requested(client, first['id'])}", json={"approve": True})
    assert wait_status(client, first["id"], "completed", "failed")["run"]["status"] == "completed"
    child = start(client, "flow", from_node="py", parent_run_id=first["id"])
    aid = _requested(client, child["id"])
    assert wait_status(client, child["id"], "waiting")
    client.post(f"/api/runs/{child['id']}/approvals/{aid}", json={"approve": False, "reason": "no"})
    body = wait_status(client, child["id"], "stopped", "completed", "failed")
    assert body["run"]["status"] == "stopped"
    assert body["events"][-1]["payload"] == {"status": "stopped", "reason": "write rejected: no"}


def test_a_write_approval_shows_the_saved_config_of_the_node(client, fake):
    from test_library_api import SPEC, fake as fake_envs

    fake_envs(client)
    _pair(client, fake)
    spec = {**SPEC, "effect": "write", "secrets": [], "code": "out = inputs['text']"}
    assert client.post("/api/library", json=spec).status_code == 201
    long_title = "Mailer " * 40
    save(client, "Flow",
         [{"id": "src", "type": "text", "config": {"text": "hi"}},
          {"id": "lib", "type": "lib:shout@1", "title": long_title, "config": {"to": "boss@example.com"}}],
         [edge(1, "src", "text", "lib", "text"), edge(2, "lib", "out", "goal", "result")])
    run = start(client, "flow")
    body = wait_event(client, run["id"], "write_approval_requested")
    [ev] = [e for e in body["events"] if e["type"] == "write_approval_requested"]
    assert ev["payload"]["config"] == {"to": "boss@example.com"}
    deadline = time.monotonic() + 10
    while not fake.sent or "wants to run" not in fake.sent[-1][1]:
        assert time.monotonic() < deadline, "the write page was not sent"
        time.sleep(0.02)
    page = fake.sent[-1][1]
    assert page.startswith(f"[flow] Flow: {long_title[:79]}… wants to run. Inputs: {{\"text\": \"hi\"}}. "
                           f"Config: {{\"to\": \"boss@example.com\"}}")
    client.post(f"/api/runs/{run['id']}/stop")


def _write_page(client, **config):
    node = {**WRITE, "config": {**WRITE["config"], **config}}
    save(client, "Flow", [{"id": "src", "type": "text", "config": {"text": "hi"}}, node],
         [edge(1, "src", "text", "py", "input"), edge(2, "py", "result", "goal", "result")])
    run = start(client, "flow")
    _requested(client, run["id"])
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "write")
    return page["text"]


def test_the_write_page_says_network_on_and_home_network_on(client):
    assert "wants to run. network: on. home network: on. Inputs:" in _write_page(client, network=True, lan=True)


def test_the_write_page_says_only_network_on_without_lan(client):
    text = _write_page(client, network=True)
    assert "wants to run. network: on. Inputs:" in text and "home network" not in text


def test_the_write_page_says_nothing_of_the_network_without_it(client):
    assert "wants to run. Inputs:" in _write_page(client)
