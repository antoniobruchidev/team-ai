"""The agent step's API: a step token reaches only its own step, in its own workflow's runs."""

import time

import pytest
from runs_helpers import edge, save, start, wait_event, wait_status

from app.agents.definitions import step_scratch
from app.engine.runner import RunNotLive


def _profile(client, name="think", tools=()):
    r = client.put(f"/api/agent-profiles/{name}", json={"actions": [], "tools": list(tools)})
    assert r.status_code == 200, r.text


def _step(profile="think", **config):
    return {"id": "judge", "type": "agent_step", "title": "Judge",
            "config": {"profile": profile, "instructions": "Judge it.", **config}}


def _flow(client, text="hi", profile="think", **config):
    nodes = [{"id": "t", "type": "text", "config": {"text": text}}, _step(profile, **config)]
    return save(client, "flow", nodes, [edge(1, "t", "text", "judge", "input"),
                                        edge(2, "judge", "answer", "goal", "result")])


def _waiting(client) -> str:
    run_id = start(client, "flow")["id"]
    wait_event(client, run_id, "agent_step_waiting")
    return run_id


def _h(client, path="judge", slug="flow"):
    return {"Authorization": f"Bearer {client.app.state.tokens.issue_box(slug, path)}"}


def _answered(client, run_id):
    body = wait_status(client, run_id, "completed", "failed")
    [done] = [e for e in body["events"] if e["type"] == "node_finished" and e["node_id"] == "judge"]
    return done["payload"]["outputs"]["answer"]


def test_get_step_hands_the_instructions_and_inputs(client):
    _profile(client)
    _flow(client)
    run_id = _waiting(client)
    r = client.get(f"/api/agent/step/{run_id}", headers=_h(client))
    assert r.status_code == 200, r.text
    assert r.json() == {"run_id": run_id, "step": "judge", "title": "Judge", "instructions": "Judge it.",
                        "inputs": {"input": "hi"}, "output": "text", "schema": None, "scratch": None}


def test_a_files_profile_gets_its_scratch_folder(client):
    _profile(client, "files", ["files"])
    _flow(client, profile="files")
    run_id = _waiting(client)
    got = client.get(f"/api/agent/step/{run_id}", headers=_h(client)).json()
    work = client.app.state.operator.work_dir("flow")
    assert got["scratch"] == str(step_scratch(work, run_id, "judge")) == str(work / "steps" / run_id / "judge")


def test_a_failed_scratch_mkdir_still_wakes_and_get_step_makes_it(client, monkeypatch):
    import app.main

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(app.main, "make_step_scratch", fail)
    _profile(client, "files", ["files"])
    _flow(client, profile="files")
    run_id = _waiting(client)
    deadline = time.monotonic() + 10
    while not [r for r in client.portal.call(client.app.state.run_store.wakes_open, "flow")
               if r["port"] == "agent_step" and r["run_id"] == run_id]:
        assert time.monotonic() < deadline, "no wake"
        time.sleep(0.02)
    folder = step_scratch(client.app.state.operator.work_dir("flow"), run_id, "judge")
    assert not folder.exists()
    got = client.get(f"/api/agent/step/{run_id}", headers=_h(client)).json()
    assert got["scratch"] == str(folder) and folder.is_dir()


def test_get_step_never_follows_a_planted_scratch_link(client, tmp_path):
    import os
    import stat

    _profile(client, "files", ["files"])
    _flow(client, profile="files")
    run_id = _waiting(client)
    folder = step_scratch(client.app.state.operator.work_dir("flow"), run_id, "judge")
    deadline = time.monotonic() + 10
    while not folder.is_dir():
        assert time.monotonic() < deadline, "no scratch folder"
        time.sleep(0.02)
    target = tmp_path / "target"
    target.mkdir()
    os.chmod(target, 0o755)
    folder.rmdir()
    folder.symlink_to(target)
    r = client.get(f"/api/agent/step/{run_id}", headers=_h(client))
    assert r.status_code == 500 and "scratch folder could not be made" in r.json()["detail"]
    assert stat.S_IMODE(target.stat().st_mode) == 0o755 and list(target.iterdir()) == []
    client.post(f"/api/runs/{run_id}/stop")
    wait_status(client, run_id, "stopped", "failed", "completed")


def test_a_blob_held_input_arrives_as_its_value(client):
    _profile(client)
    big = "x" * 9000
    _flow(client, text=big)
    run_id = _waiting(client)
    assert client.get(f"/api/agent/step/{run_id}", headers=_h(client)).json()["inputs"] == {"input": big}


def test_a_text_answer_finishes_the_step(client):
    _profile(client)
    _flow(client)
    run_id = _waiting(client)
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": 3})
    assert r.status_code == 422 and r.json()["detail"] == "a text output needs a string answer"
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": "good"})
    assert (r.status_code, r.json()) == (200, {})
    assert _answered(client, run_id) == "good"
    # the run is over: nothing waits there
    r = client.get(f"/api/agent/step/{run_id}", headers=_h(client))
    assert (r.status_code, r.json()["detail"]) == (404, f"step judge is not waiting in run {run_id}")


def test_an_answer_is_taken_even_if_closing_its_wake_fails(client, monkeypatch):
    _profile(client)
    _flow(client)
    run_id = _waiting(client)

    async def broken(*args):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(client.app.state.wake, "close_step", broken)
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": "good"})
    assert (r.status_code, r.json()) == (200, {})
    assert _answered(client, run_id) == "good"


def test_an_answer_too_large_is_413(client):
    from app.library.tester import MAX_INPUT_BYTES

    _profile(client)
    _flow(client)
    run_id = _waiting(client)
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": "x" * MAX_INPUT_BYTES})
    assert r.status_code == 413
    assert r.json()["detail"] == f"an answer is at most {MAX_INPUT_BYTES // 1024} KB as JSON"
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": "good"})
    assert r.status_code == 200  # still waiting: a smaller answer is taken


def test_a_json_answer_must_fit_the_schema(client):
    _profile(client)
    schema = {"type": "object", "properties": {"score": {"type": "integer"}}, "required": ["score"]}
    _flow(client, output="json", schema=schema)
    run_id = _waiting(client)
    assert client.get(f"/api/agent/step/{run_id}", headers=_h(client)).json()["schema"] == schema
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": {"score": "high"}})
    assert r.status_code == 422 and r.json()["detail"] == "'high' is not of type 'integer'"
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": {"score": 4}})
    assert r.status_code == 200
    assert _answered(client, run_id) == {"score": 4}


def test_a_second_answer_is_409_and_the_first_stands(client):
    _profile(client)
    _flow(client)
    run_id = _waiting(client)
    assert client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": "first"}).status_code == 200
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": "second"})
    assert (r.status_code, r.json()["detail"]) == (409, "already answered")
    assert _answered(client, run_id) == "first"
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": "third"})
    assert (r.status_code, r.json()["detail"]) == (409, "already answered")


def test_nothing_waits_on_a_run_that_never_reached_the_step(client):
    _profile(client)
    _flow(client)
    run_id = _waiting(client)
    client.post(f"/api/runs/{run_id}/stop")
    wait_status(client, run_id, "stopped", "failed", "completed")
    for r in (client.get(f"/api/agent/step/{run_id}", headers=_h(client)),
              client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": "x"})):
        assert (r.status_code, r.json()["detail"]) == (404, f"step judge is not waiting in run {run_id}")


def test_a_run_of_another_workflow_is_404(client):
    _profile(client)
    _flow(client)
    run_id = _waiting(client)
    save(client, "other", [_step()], [])
    for r in (client.get(f"/api/agent/step/{run_id}", headers=_h(client, slug="other")),
              client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client, slug="other"), json={"answer": "x"}),
              client.get("/api/agent/step/nope", headers=_h(client))):
        assert (r.status_code, r.json()["detail"]) == (404, "run not found")


def test_a_path_with_no_step_is_403(client):
    _profile(client)
    _flow(client)
    run_id = _waiting(client)
    for path in ("t", "gone"):
        for r in (client.get(f"/api/agent/step/{run_id}", headers=_h(client, path)),
                  client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client, path), json={"answer": "x"})):
            assert (r.status_code, r.json()["detail"]) == (403, "this step has no agent now")
    # the owner and the Operator are no step agents
    assert client.get(f"/api/agent/step/{run_id}").status_code == 403
    op = {"Authorization": f"Bearer {client.app.state.tokens.issue_operator('flow')}"}
    assert client.get(f"/api/agent/step/{run_id}", headers=op).status_code == 403


def test_a_deleted_profile_is_403_and_the_step_keeps_waiting(client):
    _profile(client)
    _flow(client)
    run_id = _waiting(client)
    # the API refuses to delete a profile a step uses; the store's own delete stands for a lost one
    r = client.delete("/api/agent-profiles/think")
    assert (r.status_code, r.json()["detail"]) == (409, "profile think is used by agent step judge of flow")
    client.portal.call(client.app.state.profiles.delete, "think")
    for r in (client.get(f"/api/agent/step/{run_id}", headers=_h(client)),
              client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client), json={"answer": "x"})):
        assert (r.status_code, r.json()["detail"]) == (403, "profile think does not exist")
    time.sleep(0.1)
    manager = client.app.state.run_manager
    assert manager.agent_request(run_id, "judge")["instructions"] == "Judge it."
    client.post(f"/api/runs/{run_id}/stop")
    wait_status(client, run_id, "stopped", "failed", "completed")
    with pytest.raises(RunNotLive):
        manager.agent_request(run_id, "judge")


def test_a_step_token_reaches_nothing_else(client):
    _profile(client)
    _flow(client)
    h = _h(client)
    r = client.get("/api/agent/box", headers=h)
    assert (r.status_code, r.json()["detail"]) == (403, "this box has no agent now")
    assert client.get("/api/agent/me", headers=h).status_code == 403
    assert client.get("/api/workflows/flow", headers=h).status_code == 403
    assert client.post("/api/workflows/flow/runs", headers=h, json={}).status_code == 403


def test_a_step_inside_a_group_is_reached_by_its_path(client):
    _profile(client)
    inner = {"nodes": [_step()], "edges": [], "inputs": [], "outputs": []}
    save(client, "flow", [{"id": "g", "type": "group", "config": inner}], [])
    run_id = _waiting(client)
    got = client.get(f"/api/agent/step/{run_id}", headers=_h(client, "g.judge"))
    assert got.status_code == 200, got.text
    assert (got.json()["step"], got.json()["title"]) == ("g.judge", "Judge")
    assert client.get(f"/api/agent/step/{run_id}", headers=_h(client, "g")).status_code == 403
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client, "g.judge"), json={"answer": "ok"})
    assert r.status_code == 200


def test_a_step_inside_a_published_master_waits_under_its_path(client):
    from app.engine.boxes import agent_steps
    from tests.library.test_master_nodes import _NoEnvs, master, publish

    _profile(client)
    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    graph = {"nodes": [{**_step(), "position": {"x": 0, "y": 0}}], "edges": [],
             "inputs": [{"name": "text", "type": "text", "targets": [["judge", "input"]]}],
             "outputs": [{"name": "out", "type": "text", "node": "judge", "port": "answer"}]}
    key = publish(client, master("judged", graph)).type_key
    save(client, "flow", [{"id": "t", "type": "text", "config": {"text": "hi"}}, {"id": "m", "type": key}],
         [edge(1, "t", "text", "m", "text"), edge(2, "m", "out", "goal", "result")])
    wf = client.app.state.workflow_store.load("flow")
    assert list(agent_steps(wf, client.app.state.registry)) == ["m.judge"]
    run_id = _waiting(client)
    body = client.get(f"/api/runs/{run_id}").json()
    assert [e["node_id"] for e in body["events"] if e["type"] == "agent_step_waiting"] == ["m.judge"]
    got = client.get(f"/api/agent/step/{run_id}", headers=_h(client, "m.judge"))
    assert got.status_code == 200, got.text
    assert got.json()["inputs"] == {"input": "hi"} and got.json()["step"] == "m.judge"
    r = client.post(f"/api/agent/step/{run_id}/answer", headers=_h(client, "m.judge"), json={"answer": "ok"})
    assert r.status_code == 200
    assert wait_status(client, run_id, "completed", "failed")["run"]["status"] == "completed"
