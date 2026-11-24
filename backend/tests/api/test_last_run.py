from runs_helpers import edge, save, start, wait_event, wait_status

from app.engine.events import RunEvent
from app.engine.graph import Workflow
from app.store.runs import RunStore


def test_last_run_of_a_python_node_has_its_logs_outputs_and_times(client):
    save(client, "Lr", [
        {"id": "txt", "type": "text", "config": {"text": "hi"}},
        {"id": "py", "type": "python_code",
         "config": {"code": "print('one'); print('two'); result = inputs['input'] + '!'"}},
    ], [edge(1, "txt", "text", "py", "input"), edge(2, "py", "result", "goal", "result")])
    wait_status(client, start(client, "lr")["id"], "completed", "failed")
    last = client.get("/api/workflows/lr/nodes/py/last-run").json()
    assert [line["message"] for line in last["logs"]] == ["one", "two"]
    assert all(isinstance(line["ts"], float) for line in last["logs"])
    assert last["outputs"] == {"result": "hi!"} and last["inputs"] == {"input": "hi"}
    assert last["status"] == "completed" and last["called_by"] is None and last["tool_calls"] == []
    assert last["started_at"] <= last["logs"][0]["ts"] <= last["finished_at"]
    assert client.get("/api/workflows/lr/nodes/txt/last-run").json()["outputs"] == {"text": "hi"}
    assert client.get("/api/workflows/lr/nodes/ghost/last-run").json() is None


def test_last_run_returns_the_display_input_while_the_run_waits(client):
    save(client, "Disp", [
        {"id": "txt", "type": "text", "config": {"text": "# Hello"}},
        {"id": "show", "type": "display"},
        {"id": "ask", "type": "human_input", "config": {"prompt": "Done?"}},
    ], [edge(1, "txt", "text", "show", "markdown"), edge(2, "txt", "text", "ask", "context"),
        edge(3, "ask", "value", "goal", "result")])
    run = start(client, "disp")
    wait_event(client, run["id"], "node_waiting_input")
    assert client.get(f"/api/runs/{run['id']}").json()["run"]["status"] == "waiting"
    last = client.get("/api/workflows/disp/nodes/show/last-run").json()
    assert last["inputs"] == {"markdown": "# Hello", "html": None, "clip": None} and last["status"] == "completed"


def test_display_is_in_the_registry_export(client):
    row = next(n for n in client.get("/api/nodes").json() if n["name"] == "display")
    assert [p["name"] for p in row["inputs"]] == ["markdown", "html", "clip"] and [p["name"] for p in row["outputs"]] == ["action"]


async def _store(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    run = await store.create_run(Workflow(name="W", slug="w", nodes=[], edges=[]))
    return store, run.id


async def _event(store, run_id, ts, type_, at, step, **payload):
    await store.append(RunEvent(seq=0, run_id=run_id, ts=ts, type=type_, node_id=at,
                                iteration=step, payload=payload))


async def test_llm_step_lists_its_tool_calls_paired_in_order(tmp_path):
    store, rid = await _store(tmp_path)
    await store.record_node_io(rid, "llm", 1, {"input": "q"}, {"text": "a"}, "completed", None, 1.0, 9.0, None)
    for ts, type_, extra in [
        (2.0, "tool_called", {"arguments": {"x": 1}}), (3.0, "tool_result", {"outputs": {"r": 2}}),
        (4.0, "tool_called", {"arguments": {"x": 5}}), (5.0, "tool_result", {"error": "boom"}),
    ]:
        await _event(store, rid, ts, type_, "llm", 1, tool="t", node_id="tool1", **extra)
    last = await store.node_last_run("w", "llm")
    assert last["tool_calls"] == [
        {"ts": 2.0, "tool": "t", "arguments": {"x": 1}, "outputs": {"r": 2}},
        {"ts": 4.0, "tool": "t", "arguments": {"x": 5}, "error": "boom"},
    ]
    await store.close()


async def test_a_tool_only_node_takes_its_last_run_from_the_newest_call(tmp_path):
    store, rid = await _store(tmp_path)
    await _event(store, rid, 2.0, "tool_called", "llm", 1, tool="t", node_id="tool1", iteration=3, arguments={"x": 1})
    await _event(store, rid, 2.5, "log", "tool1", 3, level="info", message="inside")
    await _event(store, rid, 3.0, "tool_result", "llm", 1, tool="t", node_id="tool1", iteration=3, outputs={"r": 2})
    await _event(store, rid, 4.0, "tool_called", "llm", 1, tool="t", node_id="tool1", iteration=3, arguments={"x": 9})
    await _event(store, rid, 4.5, "log", "tool1", 3, level="info", message="again")
    await _event(store, rid, 5.0, "tool_result", "llm", 1, tool="t", node_id="tool1", iteration=3, error="bad")
    last = await store.node_last_run("w", "tool1")
    assert last == {
        "run_id": rid, "iteration": 3, "status": "failed", "started_at": 4.0, "finished_at": 5.0,
        "inputs": {"x": 9}, "outputs": None, "error": "bad",
        "logs": [{"ts": 4.5, "level": "info", "message": "again"}],
        "tool_calls": [], "called_by": "llm",
    }
    # a step that ran after the call wins over it
    await store.record_node_io(rid, "tool1", 4, {"a": 1}, {"b": 2}, "completed", None, 6.0, 7.0, None)
    assert (await store.node_last_run("w", "tool1"))["called_by"] is None
    # ... and a call newer than the step wins again
    await _event(store, rid, 8.0, "tool_called", "llm", 1, tool="t", node_id="tool1", iteration=3, arguments={})
    await _event(store, rid, 8.5, "tool_result", "llm", 1, tool="t", node_id="tool1", iteration=3, outputs={"r": 1})
    last = await store.node_last_run("w", "tool1")
    assert (last["called_by"], last["status"], last["iteration"], last["outputs"]) == ("llm", "completed", 3, {"r": 1})
    await store.close()


async def test_logs_are_capped_at_the_last_500(tmp_path):
    store, rid = await _store(tmp_path)
    await store.record_node_io(rid, "n", 1, {}, {}, "completed", None, 0.0, 1000.0, None)
    for i in range(520):
        await _event(store, rid, float(i), "log", "n", 1, level="info", message=str(i))
    logs = (await store.node_last_run("w", "n"))["logs"]
    assert len(logs) == 500 and logs[0]["message"] == "20" and logs[-1]["message"] == "519"
    await store.close()


def test_last_run_is_scoped_to_its_workflow_and_slug(client, operator):
    for name in ("Lr", "Other"):
        save(client, name, [{"id": "txt", "type": "text", "config": {"text": name}}],
             [edge(1, "txt", "text", "goal", "result")])
    wait_status(client, start(client, "lr")["id"], "completed", "failed")
    assert client.get("/api/workflows/lr/nodes/txt/last-run").json()["outputs"] == {"text": "Lr"}
    assert client.get("/api/workflows/other/nodes/txt/last-run").json() is None
    assert operator.get("/api/workflows/lr/nodes/txt/last-run").status_code == 403  # operator of "flow"


async def _runs_after(store, first_run_id, count):
    """`count` newer runs of the same workflow that never call anything."""
    for _ in range(count):
        await store.create_run(Workflow(name="W", slug="w", nodes=[], edges=[]))


async def test_a_tool_call_25_runs_back_is_found(tmp_path):
    store, rid = await _store(tmp_path)
    await _event(store, rid, 2.0, "tool_called", "llm", 1, tool="t", node_id="tool1", iteration=0, arguments={})
    await _event(store, rid, 3.0, "tool_result", "llm", 1, tool="t", node_id="tool1", iteration=0, outputs={"r": 1})
    await _runs_after(store, rid, 25)
    last = await store.node_last_run("w", "tool1")
    assert last["run_id"] == rid and last["called_by"] == "llm"
    await store.close()


async def test_a_call_25_runs_back_beats_a_step_30_runs_back(tmp_path):
    store, step_run = await _store(tmp_path)
    await store.record_node_io(step_run, "tool1", 1, {}, {"b": 1}, "completed", None, 1.0, 2.0, None)
    await _runs_after(store, step_run, 5)
    call_run = (await store.create_run(Workflow(name="W", slug="w", nodes=[], edges=[]))).id
    await _event(store, call_run, 5.0, "tool_called", "llm", 1, tool="t", node_id="tool1", iteration=0, arguments={})
    await _event(store, call_run, 6.0, "tool_result", "llm", 1, tool="t", node_id="tool1", iteration=0, outputs={"r": 1})
    await _runs_after(store, call_run, 25)
    last = await store.node_last_run("w", "tool1")
    assert last["run_id"] == call_run and last["called_by"] == "llm"
    await store.close()
