"""Service stop proposals: the Operator asks to stop a serving node in some minutes; on approval
the ServiceManager stops it when the time is up."""

import time
from datetime import datetime, timedelta, timezone

import app.library.proposals as proposals_mod
from tests.api.runs_helpers import save, start, wait_status
from serving_fake import Serve


def flow(client, *ids):
    client.app.state.registry.register(Serve())
    save(client, "Flow", [{"id": i, "type": "serve", "title": f"Web {i}"} for i in ids], [])
    run = start(client, "flow")
    wait_status(client, run["id"], "serving")
    return run["id"]


def propose(operator, run_id, node_id="srv", minutes=30, why="nobody has used it since noon"):
    return operator.post("/api/workflows/flow/proposals", json={
        "kind": "service_stop", "run_id": run_id, "node_id": node_id, "minutes": minutes, "why": why})


def _page(client):
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    return page["text"]


def _stopped(client, run_id):
    events = client.get(f"/api/runs/{run_id}").json()["events"]
    return {e["node_id"]: e["payload"]["reason"] for e in events if e["type"] == "service_stopped"}


def test_a_timed_stop_proposal_stops_the_service_after_approval(client, operator, monkeypatch):
    monkeypatch.setattr(proposals_mod, "MINUTE_S", 0.2)  # a minute lasts 0.2 s here
    run_id = flow(client, "srv")
    r = propose(operator, run_id, minutes=2)
    assert r.status_code == 201, r.text
    assert _page(client) == "wants to stop Web srv in 2 min. Why: nobody has used it since noon"
    time.sleep(0.5)
    assert client.get(f"/api/runs/{run_id}").json()["run"]["status"] == "serving"  # nothing until approved

    r = client.post(f"/api/proposals/{r.json()['id']}/approve", json={})
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    assert client.get(f"/api/runs/{run_id}").json()["run"]["status"] == "serving"  # not at once
    done = wait_status(client, run_id, "completed", "failed", "stopped")
    assert done["run"]["status"] == "completed"
    assert _stopped(client, run_id) == {"srv": "timed stop"}


def test_a_stop_of_what_is_not_serving_is_refused(client, operator):
    run_id = flow(client, "srv")
    r = propose(operator, run_id, node_id="nope")
    assert r.status_code == 422 and r.json()["detail"] == "nope is not a service of this run"
    r = propose(operator, "no-such-run")
    assert r.status_code == 422 and r.json()["detail"] == "run no-such-run is not live"
    for minutes in (0, 10081):
        assert propose(operator, run_id, minutes=minutes).status_code == 422
    r = propose(operator, run_id, why=" ​ ")
    assert r.status_code == 422 and r.json()["detail"] == "say why: give the reason for the stop"


def test_a_run_of_another_workflow_cannot_be_named(client, operator):
    run_id = flow(client, "srv")
    save(client, "Other", [], [])
    r = type(operator)(client, "other").post("/api/workflows/other/proposals", json={
        "kind": "service_stop", "run_id": run_id, "node_id": "srv", "minutes": 5, "why": "w"})
    assert r.status_code == 422 and r.json()["detail"] == f"run {run_id} is not live"


def test_a_stop_whose_service_is_gone_at_approval_is_rejected(client, operator, monkeypatch):
    run_id = flow(client, "srv", "other")
    pid = propose(operator, run_id).json()["id"]
    monkeypatch.setattr(client.app.state.services, "on_stopped", None)  # the stop races the approval
    assert client.post(f"/api/runs/{run_id}/services/srv/stop").status_code == 202
    r = client.post(f"/api/proposals/{pid}/approve", json={})
    assert r.json()["status"] == "rejected" and r.json()["reason"] == "srv is not a service of this run"


def _proposal(client, pid):
    return client.get(f"/api/proposals/{pid}").json()


def test_a_pending_stop_closes_when_its_service_stops(client, operator):
    run_id = flow(client, "srv", "other")
    pid = propose(operator, run_id).json()["id"]
    other = propose(operator, run_id, node_id="other").json()["id"]
    assert client.post(f"/api/runs/{run_id}/services/srv/stop").status_code == 202
    row = _proposal(client, pid)
    assert (row["status"], row["reason"]) == ("rejected", "the service already stopped")
    assert _proposal(client, other)["status"] == "pending"  # another service's stop still applies
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    assert page["ref"] == other  # the closed one no longer reminds the owner

    assert client.post(f"/api/runs/{run_id}/stop").status_code == 202  # the run's end closes the rest
    wait_status(client, run_id, "stopped", "completed", "failed")
    deadline = time.monotonic() + 5
    while _proposal(client, other)["status"] == "pending":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert _proposal(client, other)["reason"] == "the service already stopped"


def test_an_approved_stop_shows_when_it_fires(client, operator):
    run_id = flow(client, "srv")
    pid = propose(operator, run_id, minutes=30).json()["id"]
    before = datetime.now(timezone.utc)
    assert client.post(f"/api/proposals/{pid}/approve", json={}).json()["status"] == "approved"
    [svc] = client.get(f"/api/runs/{run_id}").json()["services"]
    at = datetime.fromisoformat(svc["stop_at"])
    assert timedelta(minutes=29) < at - before < timedelta(minutes=31)
    client.post(f"/api/runs/{run_id}/services/srv/stop")
