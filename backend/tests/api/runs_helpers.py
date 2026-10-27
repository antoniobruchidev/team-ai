"""Shared workflow builders and polling for the runs API and WebSocket tests."""

import time

GOAL = {"id": "goal", "type": "goal", "config": {"objective": "shout", "criteria": ["loud"]}}
OPERATOR = {"id": "operator", "type": "operator"}


def edge(i, s, sp, t, tp, **kw):
    return {"id": f"e{i}", "source": s, "source_port": sp, "target": t, "target_port": tp, **kw}


def save(client, name, nodes, edges, operator_config=None):
    wf = client.post("/api/workflows", json={"name": name}).json()
    operator = {**OPERATOR, "config": operator_config} if operator_config else OPERATOR
    wf["nodes"], wf["edges"] = [GOAL, operator, *nodes], edges
    r = client.put(f"/api/workflows/{wf['slug']}", json=wf)
    assert r.status_code == 200, r.text
    return r.json()["workflow"]


def loop_workflow(client, name="Loop"):
    """goal -> text -> python_code -> loop (retry back to python) -> goal.result"""
    return save(
        client,
        name,
        [
            {"id": "txt", "type": "text", "config": {"text": "{{ goal.objective }}"}},
            {"id": "py", "type": "python_code",
             "config": {"code": "result = inputs['input'] + '!'"}},
            {"id": "lp", "type": "loop", "config": {"until": "iteration >= 2"}},
        ],
        [
            edge(1, "txt", "text", "py", "input"),
            edge(2, "py", "result", "lp", "value"),
            edge(3, "lp", "retry", "py", "input"),
            edge(4, "lp", "done", "goal", "result"),
        ],
    )


def llm_workflow(client, name, text):
    """goal -> text -> llm_call(fake) -> goal.result"""
    return save(
        client,
        name,
        [
            {"id": "txt", "type": "text", "config": {"text": text}},
            {"id": "llm", "type": "llm_call", "config": {"provider": "fake", "model": "fake-echo"}},
        ],
        [edge(1, "txt", "text", "llm", "input"), edge(2, "llm", "text", "goal", "result")],
    )


def human_workflow(client, name="Human", prefix="old"):
    """goal -> human_input -> python_code -> goal.result"""
    return save(
        client,
        name,
        [
            {"id": "ask", "type": "human_input", "config": {"prompt": "Approve?"}},
            {"id": "py", "type": "python_code",
             "config": {"code": f"result = '{prefix}:' + inputs['input']"}},
        ],
        [edge(1, "ask", "value", "py", "input"), edge(2, "py", "result", "goal", "result")],
    )


def start(client, slug, **body):
    r = client.post(f"/api/workflows/{slug}/runs", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def wait_event(client, run_id, type_, timeout=10.0):
    """The run's body once an event of type_ is stored. A live run reports `waiting` as soon as
    the wait opens, a moment before the event saying so is written: wait for the event itself."""
    deadline = time.monotonic() + timeout
    while True:
        body = client.get(f"/api/runs/{run_id}").json()
        if any(e["type"] == type_ for e in body["events"]):
            return body
        assert time.monotonic() < deadline, f"no {type_} event; run is {body['run']['status']}"
        time.sleep(0.02)


def wait_status(client, run_id, *statuses, timeout=10.0):
    deadline = time.monotonic() + timeout
    while True:
        body = client.get(f"/api/runs/{run_id}").json()
        if body["run"]["status"] in statuses:
            return body
        assert time.monotonic() < deadline, f"run stuck in {body['run']['status']}"
        time.sleep(0.02)
