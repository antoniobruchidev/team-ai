import json
import queue
import threading

from runs_helpers import edge, human_workflow, loop_workflow, save, start, wait_status


def _recv(ws, timeout=10.0) -> str:
    """_recv(ws) bounded by a timeout, so a regression fails instead of hanging."""
    box: queue.Queue = queue.Queue()

    def worker():
        try:
            box.put((True, ws.receive_text()))
        except BaseException as exc:  # noqa: BLE001 - re-raised in the test thread
            box.put((False, exc))

    threading.Thread(target=worker, daemon=True).start()
    try:
        ok, value = box.get(timeout=timeout)
    except queue.Empty:
        raise AssertionError(f"no websocket message within {timeout} s") from None
    if not ok:
        raise value
    return value


def _drain(ws, limit=500):
    """Receive until eof; returns (events, other text frames)."""
    events, other = [], []
    for _ in range(limit):
        text = _recv(ws)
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
        first = json.loads(_recv(ws))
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
        assert json.loads(_recv(ws)) == {"type": "eof"}


# Logs continuously while the llm branch (delayed by a short sleep) streams and finishes, so
# ctx log events queue on the store behind the llm's node_finished.
PRINTER = """
import time
for i in range(100):
    print(i, flush=True)
    time.sleep(0.005)
result = inputs['input'] * 2
"""
DELAY = "import time; time.sleep(0.2); result = inputs['input']"


def test_ws_live_seqs_contiguous_with_concurrent_branches(client):
    """Two concurrent branches after the human input: python_code logging, and an llm_call
    streaming chunks. Live seqs must be strictly +1 and both node_finished must arrive."""
    save(
        client,
        "Branches",
        [
            {"id": "ask", "type": "human_input", "config": {"prompt": "Go?"}},
            {"id": "delay", "type": "python_code", "config": {"code": DELAY}},
            {"id": "llm", "type": "llm_call",
             "config": {"provider": "fake", "model": "fake-echo", "inputs": ["input"]}},
            {"id": "py", "type": "python_code", "config": {"code": PRINTER}},
        ],
        [edge(1, "ask", "value", "delay", "input"), edge(2, "delay", "result", "llm", "input"),
         edge(3, "ask", "value", "py", "input")],
    )
    run = start(client, "branches")
    wait_status(client, run["id"], "waiting")
    with client.websocket_connect(f"/ws/runs/{run['id']}") as ws:
        first = json.loads(_recv(ws))
        client.post(f"/api/runs/{run['id']}/input",
                    json={"node_id": "ask", "value": "a long reply to stream in several chunks"})
        events, _ = _drain(ws)
    events = [first, *events]
    seqs = [e["seq"] for e in events]
    assert seqs == list(range(len(seqs)))
    finished = {e["node_id"] for e in events if e["type"] == "node_finished"}
    assert {"llm", "py"} <= finished
    assert any(e["type"] == "node_chunk" and e["node_id"] == "llm" for e in events)
    assert len([e for e in events if e["type"] == "log" and e["node_id"] == "py"]) == 100
