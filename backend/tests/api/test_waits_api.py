from conftest import OperatorClient
from runs_helpers import edge, human_workflow, save, start, wait_event

WRITE = {"id": "py", "type": "python_code", "title": "Send",
         "config": {"code": "result = inputs['input'] + '!'", "effect": "write"}}


def _two_asks(client):
    return save(
        client, "Twice",
        [{"id": "one", "type": "human_input", "title": "First", "config": {"prompt": "One?"}},
         {"id": "two", "type": "human_input", "title": "Second", "config": {"prompt": "Two?"}}],
        [edge(1, "one", "value", "two", "context"), edge(2, "two", "value", "goal", "result")],
    )


def test_waits_lists_the_waiting_human_input(client):
    human_workflow(client)
    run = start(client, "human")
    wait_event(client, run["id"], "node_waiting_input")
    r = client.get("/api/workflows/human/waits")
    assert r.status_code == 200
    [w] = r.json()["waits"]
    assert w["run_id"] == run["id"] and w["node_id"] == "ask" and w["type"] == "human_input"
    assert w["name"] == "Human input" and w["prompt"] == "Approve?" and w["display"] is None


def test_waits_empty_for_unknown_workflow(client):
    r = client.get("/api/workflows/nope/waits")
    assert r.status_code == 200 and r.json() == {"waits": []}


def test_waits_refuses_operator_token(client):
    human_workflow(client)
    assert OperatorClient(client, "human").get("/api/workflows/human/waits").status_code == 403


def test_waits_refuses_tv_token(client):
    human_workflow(client)
    token = client.app.state.tv_tokens.issue("human")[0]
    r = client.get("/api/workflows/human/waits", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_workflow_list_flags_waiting_for_you(client):
    human_workflow(client)
    save(client, "Quiet", [], [])
    save(client, "Writes", [{"id": "src", "type": "text", "config": {"text": "hi"}}, WRITE],
         [edge(1, "src", "text", "py", "input"), edge(2, "py", "result", "goal", "result")])
    assert {r["slug"]: r["waiting_for_you"] for r in client.get("/api/workflows").json()}["human"] is False
    run = start(client, "human")
    wait_event(client, run["id"], "node_waiting_input")
    other = start(client, "writes")
    wait_event(client, other["id"], "write_approval_requested")
    rows = {r["slug"]: r for r in client.get("/api/workflows").json()}
    assert rows["human"]["waiting_for_you"] is True
    assert rows["quiet"]["waiting_for_you"] is False
    assert rows["writes"]["run"] == "waiting" and rows["writes"]["waiting_for_you"] is False


def test_answer_after_answered_is_409(client):
    _two_asks(client)
    run = start(client, "twice")
    wait_event(client, run["id"], "node_waiting_input")
    url = f"/api/runs/{run['id']}/input"
    assert client.post(url, json={"node_id": "one", "value": "a"}).status_code == 202
    assert client.post(url, json={"node_id": "one", "value": "b"}).status_code == 409


def test_answer_naming_another_iteration_is_409(client):
    _two_asks(client)
    run = start(client, "twice")
    wait_event(client, run["id"], "node_waiting_input")
    url = f"/api/runs/{run['id']}/input"
    [w] = client.get("/api/workflows/twice/waits").json()["waits"]
    stale = (w["iteration"] or 0) + 1
    assert client.post(url, json={"node_id": "one", "value": "a", "iteration": stale}).status_code == 409
    assert client.post(url, json={"node_id": "one", "value": "a", "iteration": w["iteration"]}).status_code == 202
