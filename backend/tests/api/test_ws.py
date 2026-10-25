import json
import time

from runs_helpers import human_workflow, loop_workflow, start, wait_status


def _drain(ws, limit=500):
    """Receive until eof; returns (events, other text frames)."""
    events, other = [], []
    for _ in range(limit):
        text = ws.receive_text()
        if text == "pong":
            other.append(text)
            continue
        msg = json.loads(text)
        if msg.get("type") == "eof":
            return events, other
        events.append(msg)
    raise AssertionError("no eof")


def test_ws_replays_then_eof_after_finish(client):
    loop_workflow(client)
    run = start(client, "loop")
    stored = wait_status(client, run["id"], "completed")["events"]
    with client.websocket_connect(f"/ws/runs/{run['id']}") as ws:
        events, _ = _drain(ws)
    assert events == stored
    with client.websocket_connect(f"/ws/runs/{run['id']}?after=2") as ws:
        events, _ = _drain(ws)
    assert [e["seq"] for e in events] == [e["seq"] for e in stored[3:]]


def test_ws_live_stream_receives_node_finished(client):
    human_workflow(client)
    run = start(client, "human")
    wait_status(client, run["id"], "waiting")
    with client.websocket_connect(f"/ws/runs/{run['id']}") as ws:
        first = json.loads(ws.receive_text())
        assert first["type"] == "run_started"
        ws.send_text("ping")
        client.post(f"/api/runs/{run['id']}/input", json={"node_id": "ask", "value": "yes"})
        events, other = _drain(ws)
    events = [first, *events]
    assert other == ["pong"]
    seqs = [e["seq"] for e in events]
    assert seqs == list(range(len(seqs)))  # no gap or duplicate between replay and live
    finished = [e["node_id"] for e in events if e["type"] == "node_finished"]
    assert finished == ["goal", "ask", "py"]
    assert events[-1]["type"] == "run_finished"


def test_ws_unknown_run_closes(client):
    with client.websocket_connect("/ws/runs/nope") as ws:
        assert json.loads(ws.receive_text()) == {"type": "eof"}
