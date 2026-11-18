"""The dashboard's answer to a budget ping, the ping on the run, and the stop route's reasons."""

from runs_helpers import human_workflow, start, wait_event, wait_status


def _live_run(client):
    human_workflow(client, "flow")
    run = start(client, "flow")
    wait_event(client, run["id"], "node_waiting_input")
    return run["id"]


def _spend(client, run_id, amount):
    """Report a cost on the live run the way a node does, then let the watcher finish."""
    state = client.app.state

    async def go():
        state.run_manager.add_cost(state.run_manager._live[run_id], amount)
        await state.run_limits.settle()

    client.portal.call(go)


def _open_ping(client, run_id):
    client.put("/api/workflows/flow/limits", json={"budget_usd": 10, "ceiling_usd": None})
    _spend(client, run_id, 10)
    ping = client.get(f"/api/runs/{run_id}").json()["budget_ping"]
    assert ping is not None
    return ping


def test_run_detail_has_no_ping_by_default(client):
    run_id = _live_run(client)
    assert client.get(f"/api/runs/{run_id}").json()["budget_ping"] is None


def test_run_detail_shows_open_ping(client):
    run_id = _live_run(client)
    ping = _open_ping(client, run_id)
    assert ping["budget_usd"] == 10 and ping["spent"] == 10 and isinstance(ping["id"], int)


def test_answer_route_keep(client):
    run_id = _live_run(client)
    ping = _open_ping(client, run_id)
    r = client.post(f"/api/runs/{run_id}/budget/{ping['id']}", json={"keep": True})
    assert r.status_code == 200 and r.json() == {"status": "kept"}
    assert client.get(f"/api/runs/{run_id}").json()["budget_ping"] is None
    assert client.get(f"/api/runs/{run_id}").json()["run"]["status"] == "waiting"


def test_answer_route_stop(client):
    run_id = _live_run(client)
    ping = _open_ping(client, run_id)
    r = client.post(f"/api/runs/{run_id}/budget/{ping['id']}", json={"keep": False})
    assert r.status_code == 200 and r.json() == {"status": "stopped"}
    body = wait_status(client, run_id, "stopped")
    assert body["run"]["stop_reason"] == "stopped by you"


def test_answer_route_owner_only(client, operator):
    run_id = _live_run(client)
    ping = _open_ping(client, run_id)
    r = operator.post(f"/api/runs/{run_id}/budget/{ping['id']}", json={"keep": True})
    assert r.status_code == 403
    assert client.get(f"/api/runs/{run_id}").json()["budget_ping"]["id"] == ping["id"]


def test_answer_route_409_when_closed(client):
    run_id = _live_run(client)
    ping = _open_ping(client, run_id)
    assert client.post(f"/api/runs/{run_id}/budget/{ping['id']}", json={"keep": True}).status_code == 200
    r = client.post(f"/api/runs/{run_id}/budget/{ping['id']}", json={"keep": False})
    assert r.status_code == 409 and r.json()["detail"] == "this ping is no longer open"
    r = client.post(f"/api/runs/{run_id}/budget/9999", json={"keep": True})
    assert r.status_code == 409


def test_answer_route_ping_of_another_run_is_409(client):
    run_id = _live_run(client)
    ping = _open_ping(client, run_id)
    other = start(client, "flow")
    r = client.post(f"/api/runs/{other['id']}/budget/{ping['id']}", json={"keep": True})
    assert r.status_code == 409
    assert client.get(f"/api/runs/{run_id}").json()["budget_ping"]["id"] == ping["id"]


def test_owner_stop_reason(client):
    run_id = _live_run(client)
    assert client.post(f"/api/runs/{run_id}/stop").status_code == 202
    assert wait_status(client, run_id, "stopped")["run"]["stop_reason"] == "stopped by you"


def test_operator_stop_reason(client, operator):
    run_id = _live_run(client)
    assert operator.post(f"/api/runs/{run_id}/stop", json={"reason": "looping"}).status_code == 202
    body = wait_status(client, run_id, "stopped")
    assert body["run"]["stop_reason"] == "stopped by the Operator: looping"


def test_operator_stop_without_reason(client, operator):
    run_id = _live_run(client)
    assert operator.post(f"/api/runs/{run_id}/stop").status_code == 202
    assert wait_status(client, run_id, "stopped")["run"]["stop_reason"] == "stopped by the Operator"


def test_operator_stop_closes_ping(client, operator):
    run_id = _live_run(client)
    ping = _open_ping(client, run_id)
    operator.post(f"/api/runs/{run_id}/stop", json={"reason": "done"})
    wait_status(client, run_id, "stopped")
    r = client.post(f"/api/runs/{run_id}/budget/{ping['id']}", json={"keep": True})
    assert r.status_code == 409


def test_telegram_tap_reaches_the_ping(client):
    run_id = _live_run(client)
    ping = _open_ping(client, run_id)
    tap = client.app.state.escalations.on_callback
    assert client.portal.call(tap, f"bud:a:{ping['id']}") == "Keeping it running"
    assert client.portal.call(tap, f"bud:a:{ping['id']}") == "Already decided"
    assert client.get(f"/api/runs/{run_id}").json()["budget_ping"] is None
