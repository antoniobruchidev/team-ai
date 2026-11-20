"""A run that serves: one at a time per workflow, its services listed on the run, and Stop service."""

import socket

from runs_helpers import save, start, wait_status
from serving_fake import Serve


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serving_flow(client, *ids, port=None):
    client.app.state.registry.register(Serve())
    nodes = [{"id": i, "type": "serve", "title": f"Web {i}", "config": {"port": port} if port else {}}
             for i in ids]
    return save(client, "Flow", nodes, [])


def _stopped(client, run_id):
    events = client.get(f"/api/runs/{run_id}").json()["events"]
    return {e["node_id"]: e["payload"]["reason"] for e in events if e["type"] == "service_stopped"}


def test_a_second_run_is_refused_while_one_serves(client):
    port = _free_port()
    serving_flow(client, "srv", port=port)
    run = start(client, "flow")
    body = wait_status(client, run["id"], "serving")
    assert body["services"] == [{"node_id": "srv", "addresses": {"address": "http://127.0.0.1:9"},
                                 "requests": 0, "exposed": [{"port": port, "reach": "machine"}]}]

    r = client.post("/api/workflows/flow/runs", json={})
    assert r.status_code == 409 and r.json()["detail"] == "a run of this workflow is serving: stop it first"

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
