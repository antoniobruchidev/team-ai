import json
import asyncio
import time

from fastapi.testclient import TestClient
from runs_helpers import edge, human_workflow, llm_workflow, loop_workflow, save, start, wait_event, wait_status

from app.engine.graph import Node, Workflow
from app.engine.scheduler import Scheduler
from app.main import create_app
from app.store.runs import RunStore


def test_start_run_completes_and_persists_events(client):
    loop_workflow(client)
    run = start(client, "loop")
    assert run["status"] == "running" and run["workflow_slug"] == "loop"
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "completed"
    assert body["run"]["goal_result"] == "shout!!"
    events = body["events"]
    assert [e["seq"] for e in events] == list(range(len(events)))
    assert events[0]["type"] == "run_started"
    assert events[-1] == {**events[-1], "type": "run_finished", "payload": {"status": "completed"}}
    py = [(e["iteration"], e["payload"]) for e in events
          if e["type"] == "node_finished" and e["node_id"] == "py"]
    assert py == [(1, {"outputs": {"result": "shout!"}}), (2, {"outputs": {"result": "shout!!"}})]
    started = next(e for e in events if e["type"] == "node_started" and e["node_id"] == "py")
    assert started["payload"] == {"inputs": {"input": "shout"}}

    assert [r["id"] for r in client.get("/api/runs", params={"workflow": "loop"}).json()] == [run["id"]]
    assert client.get("/api/runs", params={"workflow": "other"}).json() == []
    assert all("workflow_snapshot" not in r for r in client.get("/api/runs").json())  # the list is light
    assert "workflow_snapshot" in client.get(f"/api/runs/{run['id']}").json()["run"]
    history = client.get("/api/workflows/loop/nodes/py/history").json()
    assert [(h["iteration"], h["status"], h["outputs"]) for h in history] == [
        (2, "completed", {"result": "shout!!"}),
        (1, "completed", {"result": "shout!"}),
    ]
    assert client.get("/api/runs/nope").status_code == 404


def test_large_output_is_a_blob_fetchable_by_id(client):
    save(client, "Big", [{"id": "py", "type": "python_code",
                          "config": {"code": "result = 'x' * 5000", "inputs": []}}], [])
    run = start(client, "big")
    events = wait_status(client, run["id"], "completed", "failed")["events"]
    ref = next(e for e in events if e["type"] == "node_finished" and e["node_id"] == "py")["payload"]["outputs"]["result"]
    assert ref["size"] == 5002
    assert client.get(f"/api/runs/{run['id']}/blobs/{ref['$blob']}").json() == {"value": "x" * 5000}
    assert client.get(f"/api/runs/{run['id']}/blobs/nope").status_code == 404


def test_start_rejects_invalid_or_missing_workflow(client):
    assert client.post("/api/workflows/missing/runs", json={}).status_code == 404
    client.post("/api/workflows", json={"name": "Empty"})  # goal only: valid, runs trivially
    run = start(client, "empty")
    assert wait_status(client, run["id"], "completed")["run"]["status"] == "completed"


def test_stop_endpoint_marks_stopped(client):
    save(client, "Sleepy", [{"id": "py", "type": "python_code",
                             "config": {"code": "import time; time.sleep(30)", "inputs": []}}], [])
    run = start(client, "sleepy")
    deadline = time.monotonic() + 5
    while not any(e["type"] == "node_started" for e in client.get(f"/api/runs/{run['id']}").json()["events"]):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    t0 = time.monotonic()
    assert client.post(f"/api/runs/{run['id']}/stop").status_code == 202
    body = wait_status(client, run["id"], "stopped", "failed", "completed", timeout=3)
    assert body["run"]["status"] == "stopped"
    assert time.monotonic() - t0 < 3
    assert body["run"]["finished_at"] is not None
    assert client.post(f"/api/runs/{run['id']}/stop").status_code == 404


def test_human_input_roundtrip_via_api(client):
    human_workflow(client)
    run = start(client, "human")
    body = wait_event(client, run["id"], "node_waiting_input")
    assert body["run"]["status"] == "waiting"
    waiting = [e for e in body["events"] if e["type"] == "node_waiting_input"]
    assert waiting[0]["node_id"] == "ask" and waiting[0]["payload"]["prompt"] == "Approve?"
    bad = client.post(f"/api/runs/{run['id']}/input", json={"node_id": "py", "value": "x"})
    assert bad.status_code == 409
    r = client.post(f"/api/runs/{run['id']}/input", json={"node_id": "ask", "value": "yes"})
    assert r.status_code == 202
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "completed" and body["run"]["goal_result"] == "old:yes"
    gone = client.post(f"/api/runs/{run['id']}/input", json={"node_id": "ask", "value": "y"})
    assert gone.status_code == 404


def test_emit_and_done_routes(client):
    save(
        client,
        "Ops",
        [{"id": "txt", "type": "text", "config": {"text": "brief me"}}],
        [edge(1, "txt", "text", "operator", "brief"), edge(2, "operator", "answer", "goal", "result")],
        operator_config={"inputs": ["brief"], "outputs": ["answer"]},
    )
    run = start(client, "ops")
    body = wait_event(client, run["id"], "operator_woken")
    assert body["run"]["status"] == "waiting"
    woken = [e for e in body["events"] if e["type"] == "operator_woken"]
    assert [(w["node_id"], w["iteration"], w["payload"]) for w in woken] == [
        ("operator", 1, {"port": "brief", "value": "brief me"})
    ]
    bad = client.post(f"/api/runs/{run['id']}/emit", json={"port": "nope", "value": 1})
    assert bad.status_code == 409
    r = client.post(f"/api/runs/{run['id']}/emit", json={"port": "answer", "value": "done it"})
    assert r.status_code == 202 and r.json() == {}
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "completed" and body["run"]["goal_result"] == "done it"
    assert any(e["type"] == "operator_emitted" for e in body["events"])
    assert client.post(f"/api/runs/{run['id']}/emit", json={"port": "answer"}).status_code == 404
    assert client.post(f"/api/runs/{run['id']}/done").status_code == 404

    run = start(client, "ops")
    wait_status(client, run["id"], "waiting")
    r = client.post(f"/api/runs/{run['id']}/done")
    assert r.status_code == 202 and r.json() == {}
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "completed"
    assert any(e["type"] == "operator_done" for e in body["events"])


def test_step_mode_pauses_between_nodes(client):
    loop_workflow(client)
    run = start(client, "loop", step=True)
    body = wait_status(client, run["id"], "paused")
    finished = [e for e in body["events"] if e["type"] == "node_finished"]
    assert [e["node_id"] for e in finished] == ["goal"]  # the initial step released goal only
    assert client.post(f"/api/runs/{run['id']}/step").status_code == 202
    deadline = time.monotonic() + 5
    while len([e for e in client.get(f"/api/runs/{run['id']}").json()["events"]
               if e["type"] == "node_finished"]) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert client.post(f"/api/runs/{run['id']}/stop").status_code == 202
    assert wait_status(client, run["id"], "stopped")["run"]["status"] == "stopped"


def test_run_from_here_creates_child_run_with_parent_id(client):
    loop_workflow(client)
    parent = start(client, "loop")
    wait_status(client, parent["id"], "completed")

    child = start(client, "loop", from_node="py", parent_run_id=parent["id"])
    assert child["parent_run_id"] == parent["id"]
    body = wait_status(client, child["id"], "completed", "failed")
    assert body["run"]["status"] == "completed"
    started = [e["node_id"] for e in body["events"] if e["type"] == "node_started"]
    assert started[0] == "py" and "txt" not in started and "goal" not in started
    # py's last recorded input in the parent was "shout!" (the loop retry): one more "!" each pass
    assert body["run"]["goal_result"] == "shout!!!"

    only = start(client, "loop", from_node="py", parent_run_id=parent["id"],
                 continue_downstream=False)
    body = wait_status(client, only["id"], "completed", "failed")
    assert body["run"]["status"] == "completed"
    assert [e["node_id"] for e in body["events"] if e["type"] == "node_started"] == ["py"]

    r = client.post("/api/workflows/loop/runs", json={"from_node": "py", "parent_run_id": "nope"})
    assert r.status_code == 404  # no such parent run


def test_workflow_save_during_run_does_not_change_snapshot(client):
    wf = human_workflow(client)
    run = start(client, "human")
    wait_status(client, run["id"], "waiting")
    wf["nodes"][2]["config"]["code"] = "result = 'new:' + inputs['input']"
    assert client.put("/api/workflows/human", json=wf).status_code == 200
    client.post(f"/api/runs/{run['id']}/input", json={"node_id": "ask", "value": "yes"})
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["goal_result"] == "old:yes"
    code = {n["id"]: n["config"] for n in body["run"]["workflow_snapshot"]["nodes"]}["py"]["code"]
    assert code.startswith("result = 'old:'")


def test_startup_marks_stale_runs_interrupted(settings):
    async def seed() -> str:
        store = RunStore(settings.data_dir / "runs.sqlite")
        await store.open()
        try:
            wf = Workflow(name="S", slug="s", nodes=[Node(id="goal", type="goal")], edges=[])
            return (await store.create_run(wf)).id
        finally:
            await store.close()

    run_id = asyncio.run(seed())
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        run = c.get(f"/api/runs/{run_id}").json()["run"]
    assert run["status"] == "interrupted" and run["finished_at"] is not None


def test_two_concurrent_runs_isolated(client):
    llm_workflow(client, "One", "alpha")
    llm_workflow(client, "Two", "beta")
    a, b = start(client, "one"), start(client, "two")
    ra = wait_status(client, a["id"], "completed", "failed")
    rb = wait_status(client, b["id"], "completed", "failed")
    assert (ra["run"]["goal_result"], rb["run"]["goal_result"]) == ("alpha", "beta")
    for body in (ra, rb):
        assert {e["run_id"] for e in body["events"]} == {body["run"]["id"]}
        assert (body["run"]["tokens_in"], body["run"]["tokens_out"]) == (10, 5)
        chunks = "".join(e["payload"]["text"] for e in body["events"] if e["type"] == "node_chunk")
        assert chunks == body["run"]["goal_result"]
        usage = [e["payload"] for e in body["events"] if e["type"] == "usage"]
        assert usage == [{"tokens_in": 10, "tokens_out": 5, "model": "fake-echo", "cost": 0.0}]


def test_large_llm_output_flows_to_next_node(client):
    llm = {"id": "llm", "type": "llm_call",
           "config": {"provider": "fake", "model": "fake-echo", "include_goal": False}}
    py = {"id": "py", "type": "python_code",
          "config": {"code": "result = len(inputs['text'])", "inputs": ["text"]}}
    save(client, "Large",
         [{"id": "txt", "type": "text", "config": {"text": "x" * 10240}}, llm, py],
         [edge(1, "txt", "text", "llm", "input"), edge(2, "llm", "text", "py", "text"),
          edge(3, "py", "result", "goal", "result")])
    run = start(client, "large")
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "completed", body["events"][-3:]
    assert body["run"]["goal_result"] == 10240
    started = next(e for e in body["events"] if e["type"] == "node_started" and e["node_id"] == "py")
    assert "$blob" in started["payload"]["inputs"]["text"]  # events never hold >4 KB inline
    history = client.get("/api/workflows/large/nodes/py/history").json()
    assert history[0]["outputs"] == {"result": 10240}

    # run-from-here dereferences the parent's blob-ref'd inputs before seeding
    child = start(client, "large", from_node="py", parent_run_id=run["id"])
    assert wait_status(client, child["id"], "completed", "failed")["run"]["goal_result"] == 10240


def test_scheduler_crash_finalizes_failed_with_run_finished(client, monkeypatch):
    async def boom(self, *args, **kwargs):
        raise RuntimeError("scheduler broke")

    monkeypatch.setattr(Scheduler, "run", boom)
    loop_workflow(client)
    run = start(client, "loop")
    body = wait_status(client, run["id"], "failed", "completed")
    assert body["run"]["status"] == "failed"
    assert body["events"][-1]["type"] == "run_finished"
    assert body["events"][-1]["payload"] == {"status": "failed", "error": "scheduler broke"}


def test_concurrent_node_finish_does_not_reorder_sibling_ctx_events(client):
    """llm_call streams chunks and records usage while a python_code loop branch finishes
    repeatedly; each node's ctx events must precede its own node_finished."""
    save(
        client,
        "Order",
        [
            {"id": "txt", "type": "text", "config": {"text": "a reply long enough to stream"}},
            {"id": "llm", "type": "llm_call", "config": {"provider": "fake", "model": "fake-echo"}},
            {"id": "py", "type": "python_code",
             "config": {"code": "print('tick'); result = (inputs['input'] or '') + '.'"}},
            {"id": "lp", "type": "loop", "config": {"until": "iteration >= 3", "max": 5}},
        ],
        [edge(1, "txt", "text", "llm", "input"), edge(2, "txt", "text", "py", "input"),
         edge(3, "py", "result", "lp", "value"), edge(4, "lp", "retry", "py", "input")],
    )
    run = start(client, "order")
    events = wait_status(client, run["id"], "completed", "failed")["events"]
    assert events[-1]["payload"] == {"status": "completed"}
    finished = {(e["node_id"], e["iteration"]): e["seq"] for e in events if e["type"] == "node_finished"}
    ctx_events = [e for e in events if e["type"] in ("node_chunk", "usage", "log")]
    assert {e["node_id"] for e in ctx_events} >= {"llm", "py"}
    assert len([e for e in ctx_events if e["node_id"] == "py"]) == 3
    for e in ctx_events:
        assert e["seq"] < finished[(e["node_id"], e["iteration"])], e


def test_stop_with_two_inflight_python_nodes_kills_both(client):
    import os
    import subprocess

    code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
    save(client, "Stubborn", [
        {"id": "a", "type": "python_code", "config": {"code": code, "inputs": []}},
        {"id": "b", "type": "python_code", "config": {"code": code, "inputs": []}},
    ], [])
    run = start(client, "stubborn")
    deadline = time.monotonic() + 5
    while len([e for e in client.get(f"/api/runs/{run['id']}").json()["events"]
               if e["type"] == "node_started"]) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    time.sleep(0.2)  # let both children install their SIGTERM handler
    t0 = time.monotonic()
    assert client.post(f"/api/runs/{run['id']}/stop").status_code == 202
    time.sleep(0.1)
    client.post(f"/api/runs/{run['id']}/stop")  # second press: 202 or 404, never a crash
    body = wait_status(client, run["id"], "stopped", "failed", "completed", timeout=3)
    assert body["run"]["status"] == "stopped"
    assert time.monotonic() - t0 < 3
    deadline = time.monotonic() + 2
    while subprocess.run(["pgrep", "-P", str(os.getpid())], capture_output=True).returncode != 1:
        assert time.monotonic() < deadline, "python children survived stop"
        time.sleep(0.05)


def test_guard_stops_the_run_and_leaves_a_guard_wake(client):
    save(
        client,
        "Guarded",
        [
            {"id": "txt", "type": "text", "config": {"text": "trip"}},
            {"id": "g", "type": "guard", "config": {
                "inputs": ["value"], "rules": [{"expression": "value == 'trip'", "message": "tripped"}]}},
        ],
        [edge(1, "txt", "text", "g", "value")],
    )
    run = start(client, "guarded")
    body = wait_status(client, run["id"], "stopped", "completed", "failed")
    assert body["run"]["status"] == "stopped"
    events = body["events"]
    assert events[-1]["type"] == "run_finished"
    assert events[-1]["payload"] == {"status": "stopped", "reason": "guard:tripped"}
    [tripped] = [e for e in events if e["type"] == "guard_tripped"]
    assert tripped["node_id"] == "g" and tripped["payload"]["values"] == {"value": "trip"}
    open_wakes = client.portal.call(client.app.state.run_store.wakes_open, "guarded")
    assert sorted((w["run_id"], w["port"]) for w in open_wakes) == [(run["id"], "guard"), (run["id"], "run_end")]


def test_a_tripped_guard_finishes_like_any_node(client):
    save(
        client,
        "Guarded",
        [
            {"id": "txt", "type": "text", "config": {"text": "trip"}},
            {"id": "g", "type": "guard", "config": {
                "inputs": ["value"], "rules": [{"expression": "value == 'trip'", "message": "tripped"}]}},
        ],
        [edge(1, "txt", "text", "g", "value")],
    )
    run = start(client, "guarded")
    events = wait_status(client, run["id"], "stopped", "completed", "failed")["events"]
    order = [(e["type"], e["node_id"]) for e in events if e["node_id"] == "g" or e["type"] == "run_finished"]
    assert order == [("node_started", "g"), ("guard_tripped", "g"), ("node_finished", "g"), ("run_finished", None)]
    [row] = client.get("/api/workflows/guarded/nodes/g/history").json()
    assert row["status"] == "completed"


def _owner_message(client, slug, text, direction="in"):
    store = client.app.state.run_store
    return client.portal.call(lambda: store.tg_add(direction, text, slug=slug, chat_id=7))


def _waiting_human(client):
    human_workflow(client, "flow")
    client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"})
    run = start(client, "flow")
    wait_status(client, run["id"], "waiting")
    return run


def test_relay_answers_with_the_owner_text_and_provenance(client, operator):
    run = _waiting_human(client)
    mid = _owner_message(client, "flow", "approved")
    assert operator.post(f"/api/runs/{run['id']}/relay", json={"node_id": "ask", "message_id": mid}).status_code == 202
    events = wait_status(client, run["id"], "completed")["events"]
    got = next(e for e in events if e["type"] == "node_input_received")
    assert got["payload"] == {"value": "approved", "by": "telegram", "message_id": mid}


def test_relay_refuses_out_unknown_and_foreign_messages(client, operator):
    run = _waiting_human(client)
    out = _owner_message(client, "flow", "from the bot", direction="out")
    foreign = _owner_message(client, "other", "not yours")
    unrouted = _owner_message(client, None, "nobody's")
    for mid in (out, foreign, unrouted, 9999):
        r = operator.post(f"/api/runs/{run['id']}/relay", json={"node_id": "ask", "message_id": mid})
        assert r.status_code == 404, mid
        assert r.json() == {"detail": "no such owner message for this workflow"}
    body = client.get(f"/api/runs/{run['id']}").json()
    assert body["run"]["status"] == "waiting"
    assert not [e for e in body["events"] if e["type"] == "node_input_received"]
    # the input still takes a real answer
    assert client.post(f"/api/runs/{run['id']}/input", json={"node_id": "ask", "value": "yes"}).status_code == 202


def test_relay_to_a_node_that_is_not_waiting_is_a_409(client, operator):
    run = _waiting_human(client)
    mid = _owner_message(client, "flow", "approved")
    r = operator.post(f"/api/runs/{run['id']}/relay", json={"node_id": "py", "message_id": mid})
    assert r.status_code == 409


def test_input_records_who_answered(client, operator):
    human_workflow(client, "flow")
    for who, by in ((client, "owner"), (operator, "operator")):
        run = start(client, "flow")
        wait_status(client, run["id"], "waiting")
        assert who.post(f"/api/runs/{run['id']}/input", json={"node_id": "ask", "value": "yes"}).status_code == 202
        events = wait_status(client, run["id"], "completed")["events"]
        got = next(e for e in events if e["type"] == "node_input_received")
        assert got["payload"] == {"value": "yes", "by": by}


def _waiting_input_wakes(client):
    wakes = client.portal.call(client.app.state.run_store.wakes_open, "flow")
    return [w for w in wakes if w["port"] == "waiting_input"]


def test_waiting_input_wakes_the_operator(client):
    human_workflow(client, "flow")
    run = start(client, "flow")
    wait_event(client, run["id"], "node_waiting_input")
    deadline = time.monotonic() + 10
    while not _waiting_input_wakes(client) and time.monotonic() < deadline:  # the wake is made just after the event
        time.sleep(0.02)
    [w] = _waiting_input_wakes(client)
    assert w["run_id"] == run["id"]
    assert json.loads(w["value_json"]) == {"node_id": "ask", "prompt": "Approve?"}
    wake = client.app.state.wake
    client.portal.call(wake.mark_delivered, w["id"])
    assert _waiting_input_wakes(client) == []  # informational: delivery closes it


def test_no_waiting_input_wake_when_the_operator_node_opts_out(client):
    save(client, "Flow", [{"id": "ask", "type": "human_input", "config": {"prompt": "Approve?"}}],
         [edge(1, "ask", "value", "goal", "result")], operator_config={"wake_on_waiting_input": False})
    run = start(client, "flow")
    wait_status(client, run["id"], "waiting")
    assert _waiting_input_wakes(client) == []


def test_a_remote_read_records_the_last_selected_workflow(client):
    client.post("/api/workflows", json={"name": "Flow"})
    state = lambda: client.portal.call(client.app.state.run_store.tg_state_get, "last_selected")  # noqa: E731
    assert client.get("/api/workflows/flow").status_code == 200
    assert state() is None  # the local owner does not select
    remote = {"Authorization": f"Bearer {client.app.state.tokens.remote_token()}"}
    assert client.get("/api/workflows/flow", headers=remote).status_code == 200
    assert state() == "flow"


def _typed_human(client, name, input_type):
    save(client, name, [{"id": "ask", "type": "human_input",
                         "config": {"prompt": "Approve?", "input_type": input_type}}],
         [edge(1, "ask", "value", "goal", "result")])
    client.put(f"/api/workflows/{name.lower()}/operator/mode", json={"mode": "monitor"})
    run = start(client, name.lower())
    wait_status(client, run["id"], "waiting")
    return run


def _relayed_value(client, operator, run, slug, text):
    mid = _owner_message(client, slug, text)
    r = operator.post(f"/api/runs/{run['id']}/relay", json={"node_id": "ask", "message_id": mid})
    return r


def test_relay_converts_yes_and_no_for_a_boolean_input(client, operator):
    run = _typed_human(client, "Flow", "boolean")
    for text, want in ((" No ", False), ("YES", True), ("true", True), ("False", False)):
        if run is None:
            run = start(client, "flow")
            wait_status(client, run["id"], "waiting")
        assert _relayed_value(client, operator, run, "flow", text).status_code == 202
        events = wait_status(client, run["id"], "completed")["events"]
        got = next(e for e in events if e["type"] == "node_input_received")
        assert got["payload"]["value"] is want, text
        run = None


def test_relay_refuses_a_message_that_is_not_a_boolean_and_keeps_waiting(client, operator):
    run = _typed_human(client, "Flow", "boolean")
    r = _relayed_value(client, operator, run, "flow", "maybe")
    assert r.status_code == 422
    assert r.json() == {"detail": "cannot use this message as a boolean answer"}
    body = client.get(f"/api/runs/{run['id']}").json()
    assert body["run"]["status"] == "waiting"
    assert not [e for e in body["events"] if e["type"] == "node_input_received"]


def test_relay_parses_json_for_a_json_input(client, operator):
    run = _typed_human(client, "Flow", "json")
    bad = _relayed_value(client, operator, run, "flow", "{not json")
    assert bad.status_code == 422
    assert bad.json() == {"detail": "cannot use this message as a json answer"}
    assert client.get(f"/api/runs/{run['id']}").json()["run"]["status"] == "waiting"
    assert _relayed_value(client, operator, run, "flow", '{"ok": [1, 2]}').status_code == 202
    events = wait_status(client, run["id"], "completed")["events"]
    got = next(e for e in events if e["type"] == "node_input_received")
    assert got["payload"]["value"] == {"ok": [1, 2]}


def test_relay_converts_for_the_wait_that_is_open_not_a_later_edit(client, operator):
    run = _typed_human(client, "Flow", "text")
    wf = client.get("/api/workflows/flow").json()["workflow"]
    next(n for n in wf["nodes"] if n["id"] == "ask")["config"]["input_type"] = "boolean"
    assert client.put("/api/workflows/flow", json=wf).status_code == 200
    assert client.post(f"/api/runs/{run['id']}/apply").status_code == 202
    assert _relayed_value(client, operator, run, "flow", "yes").status_code == 202
    events = wait_status(client, run["id"], "completed")["events"]
    got = next(e for e in events if e["type"] == "node_input_received")
    assert got["payload"]["value"] == "yes"  # the open wait asked for text


def test_owner_relay_to_an_unknown_run_is_a_404(client):
    mid = _owner_message(client, "flow", "approved")
    r = client.post("/api/runs/nope/relay", json={"node_id": "ask", "message_id": mid})
    assert r.status_code == 404
    assert r.json() == {"detail": "run not found"}


def test_record_event_on_a_finished_run_appends_to_its_events(client):
    save(client, "Done", [{"id": "txt", "type": "text", "config": {"text": "hi"}}],
         [edge(1, "txt", "text", "goal", "result")])
    run = start(client, "done")
    before = wait_status(client, run["id"], "completed")["events"]
    manager = client.app.state.run_manager
    assert not manager.is_live(run["id"])
    client.portal.call(manager.record_event, run["id"], "acknowledged", {"escalation_id": 3, "via": "canvas"})
    events = client.get(f"/api/runs/{run['id']}").json()["events"]
    assert len(events) == len(before) + 1
    assert events[-1]["type"] == "acknowledged"
    assert events[-1]["payload"] == {"escalation_id": 3, "via": "canvas"}
    assert events[-1]["seq"] > before[-1]["seq"]
