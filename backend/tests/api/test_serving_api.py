"""A run that serves: one at a time per workflow, its services listed on the run, and Stop service."""

import socket
import time

from runs_helpers import edge, save, start, wait_status
from serving_fake import Serve


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


REFUSED = "a run of this workflow is serving: stop it first"


def serving_flow(client, *ids, port=None, more=(), edges=()):
    client.app.state.registry.register(Serve())
    nodes = [{"id": i, "type": "serve", "title": f"Web {i}", "config": {"port": port} if port else {}}
             for i in ids]
    return save(client, "Flow", [*nodes, *more], list(edges))


ASK = {"id": "ask", "type": "human_input", "config": {"prompt": "Approve?"}}


def _holds_service(client, run_id):
    return client.app.state.services.has_services(run_id)


def _until(pred, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def _stopped(client, run_id):
    events = client.get(f"/api/runs/{run_id}").json()["events"]
    return {e["node_id"]: e["payload"]["reason"] for e in events if e["type"] == "service_stopped"}


def test_a_second_run_is_refused_while_one_serves(client):
    port = _free_port()
    serving_flow(client, "srv", port=port)
    run = start(client, "flow")
    body = wait_status(client, run["id"], "serving")
    assert body["services"] == [{"node_id": "srv", "addresses": {"address": "http://127.0.0.1:9"},
                                 "requests": 0, "exposed": [{"port": port, "reach": "machine"}],
                                 "stop_at": None}]

    r = client.post("/api/workflows/flow/runs", json={})
    assert r.status_code == 409 and r.json()["detail"] == REFUSED

    assert client.post(f"/api/runs/{run['id']}/services/srv/stop").status_code == 202
    done = wait_status(client, run["id"], "completed", "failed", "stopped")
    assert done["services"] == []
    start(client, "flow")  # nothing serves now


def test_stopping_the_last_service_ends_the_run(client, operator):
    serving_flow(client, "a", "b")
    run = start(client, "flow")
    wait_status(client, run["id"], "serving")
    assert client.post(f"/api/runs/{run['id']}/services/nope/stop").status_code == 404

    assert client.post(f"/api/runs/{run['id']}/services/a/stop").status_code == 202
    body = client.get(f"/api/runs/{run['id']}").json()
    assert body["run"]["status"] == "serving" and [s["node_id"] for s in body["services"]] == ["b"]

    assert operator.post(f"/api/runs/{run['id']}/services/b/stop").status_code == 202
    done = wait_status(client, run["id"], "completed", "failed", "stopped")
    assert done["run"]["status"] == "completed"
    assert _stopped(client, run["id"]) == {"a": "stopped by you", "b": "stopped by the Operator"}
    assert client.post(f"/api/runs/{run['id']}/services/b/stop").status_code == 404  # the run is over


def test_a_run_that_is_not_live_has_no_services(client):
    save(client, "Flow", [], [])
    run = start(client, "flow")
    body = wait_status(client, run["id"], "completed")
    assert body["services"] == []


def test_an_operator_of_another_workflow_cannot_stop_a_service(client, operator):
    serving_flow(client, "srv")
    run = start(client, "flow")
    wait_status(client, run["id"], "serving")
    r = type(operator)(client, "other").post(f"/api/runs/{run['id']}/services/srv/stop")
    assert r.status_code == 403
    assert client.post(f"/api/runs/{run['id']}/services/srv/stop").status_code == 202


def test_a_run_holding_a_service_refuses_a_second_run_while_it_waits(client):
    serving_flow(client, "srv", more=[ASK])
    run = start(client, "flow")
    _until(lambda: _holds_service(client, run["id"]))
    wait_status(client, run["id"], "waiting")  # the human input is open: it waits, it is not "serving"
    r = client.post("/api/workflows/flow/runs", json={})
    assert r.status_code == 409 and r.json()["detail"] == REFUSED
    client.post(f"/api/runs/{run['id']}/stop")


def test_a_paused_run_holding_a_service_refuses_a_second_run(client):
    py = {"id": "py", "type": "python_code", "config": {"code": "result = inputs['input']"}}
    serving_flow(client, "srv", more=[py], edges=[edge(1, "srv", "address", "py", "input")])
    run = start(client, "flow", step=True)  # the goal's step, then a pause
    wait_status(client, run["id"], "paused")
    assert client.post(f"/api/runs/{run['id']}/step").status_code == 202  # srv's step, then a pause before py
    _until(lambda: _holds_service(client, run["id"]))
    wait_status(client, run["id"], "paused")
    r = client.post("/api/workflows/flow/runs", json={})
    assert r.status_code == 409 and r.json()["detail"] == REFUSED
    client.post(f"/api/runs/{run['id']}/stop")


def test_a_live_run_without_services_does_not_refuse_a_second_run(client):
    save(client, "Flow", [ASK], [])
    run = start(client, "flow")
    wait_status(client, run["id"], "waiting")
    start(client, "flow")
    client.post(f"/api/runs/{run['id']}/stop")


def test_stopping_a_service_of_an_unknown_run_is_404(client):
    assert client.post("/api/runs/no-such-run/services/srv/stop").status_code == 404


def test_a_new_app_node_saves_and_a_run_asks_for_its_program(client):
    """Adding an App node, then filling it in, must work: the empty program is not a save error."""
    wf = save(client, "Fresh", [{"id": "app", "type": "app_service"}], [])
    assert any(n["id"] == "app" for n in wf["nodes"])
    r = client.post(f"/api/workflows/{wf['slug']}/runs", json={})
    assert r.status_code == 400
    issues = r.json()["detail"]["issues"]
    assert [i["level"] for i in issues if i["node_id"] == "app"] == ["error"]
    assert "set the program" in next(i["message"] for i in issues if i["node_id"] == "app")
