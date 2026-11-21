"""Box agent actions: each one checked against the profile as stored when the call arrives."""

import time

import pytest
from runs_helpers import wait_status
from serving_fake import FakeService, Serve

from app.library.node_tests import spec_hash
from app.library.tester import TestError

GOAL = {"id": "goal", "type": "goal", "config": {"objective": "o", "criteria": ["c"]}}
OPERATOR = {"id": "operator", "type": "operator"}
ALL = ["rerun_step", "run_tests", "restart_service", "stop_service"]


def _text(nid):
    return {"id": nid, "type": "text", "config": {"text": "hi"}}


def _box(bid, *nodes, agent=None):
    box = {"id": bid, "type": "group", "config": {"nodes": list(nodes), "edges": [], "inputs": [], "outputs": []}}
    if agent is not None:
        box["agent"] = agent
    return box


class Relaunchable(Serve):
    """The fake `serve` node, restartable: each relaunch is a new FakeService."""

    async def run(self, ctx, inputs, config):
        async def relaunch():
            return FakeService()

        addresses = await ctx.services.start(ctx, FakeService(), exposed=[], relaunch=relaunch)
        return {"address": addresses["address"]}


def _profile(client, actions):
    assert client.put("/api/agent-profiles/keeper", json={"actions": actions}).status_code == 200


@pytest.fixture
def flow(client):
    """flow: b1 (agent `keeper`) holds a text `a` and a service `s`; b1x holds a; m is a published
    master (agent `keeper`)."""
    from tests.library.test_master_nodes import SHOUT, _NoEnvs, master, publish

    state = client.app.state
    state.library_envs = state.proposals.envs = _NoEnvs()
    assert client.post("/api/library", json=SHOUT).status_code == 201
    publish(client, master())
    state.registry.register(Relaunchable())
    _profile(client, ALL)
    wf = client.post("/api/workflows", json={"name": "Flow"}).json()
    serve = {"id": "s", "type": "serve", "config": {}}
    wf["nodes"] = [GOAL, OPERATOR, _box("b1", _text("a"), serve, agent={"profile": "keeper"}),
                   _box("b1x", _text("a")), {"id": "m", "type": "lib:loud@1", "agent": {"profile": "keeper"}},
                   _text("t")]
    wf["edges"] = [{"id": "e1", "source": "t", "source_port": "text", "target": "m", "target_port": "text"}]
    r = client.put("/api/workflows/flow", json=wf)
    assert r.status_code == 200, r.text
    return client


def _agent(client, box="b1"):
    return {"Authorization": f"Bearer {client.app.state.tokens.issue_box('flow', box)}"}


def _serving_run(client) -> str:
    r = client.post("/api/workflows/flow/runs", json={})
    assert r.status_code == 201, r.text
    wait_status(client, r.json()["id"], "serving")
    return r.json()["id"]


def _passed(client, name="loud", version=1, status="passed", inputs=None, spec=None) -> int:
    """A finished test of library `name` v`version`; with `spec`, of that master spec as a draft
    (the way a master node is tested before it is published)."""
    store = client.app.state.run_store
    target = ({"master": spec.model_dump(mode="json")} if spec is not None
              else {"library": {"name": name, "version": version}})
    spec = spec or client.app.state.library.get(name, version).spec
    body = {"target": target, "inputs": inputs or {"text": "hi"}, "expected": {"out": {"equals": "HI"}}}

    async def add():
        id = await store.test_add("flow", body, spec_hash(spec), "running")
        await store.test_update(id, status=status, finished_at=time.time())
        return id

    return client.portal.call(add)


@pytest.fixture
def submitted(flow, monkeypatch):
    """What the tester was asked to run: nothing actually runs."""
    seen = []

    async def submit(slug, request):
        seen.append((slug, request.model_dump(mode="json", exclude_unset=True)))
        return {"id": 100 + len(seen), "status": "running"}

    monkeypatch.setattr(flow.app.state.tester, "submit", submit)
    return seen


def test_each_action_needs_its_profile_entry(flow, submitted):
    run_id = _serving_run(flow)
    h, hm = _agent(flow), _agent(flow, "m")
    _passed(flow)
    calls = {
        "rerun_step": lambda: flow.post(f"/api/agent/runs/{run_id}/rerun", headers=h, json={"node": "b1.a"}),
        "run_tests": lambda: flow.post("/api/agent/tests", headers=hm),
        "restart_service": lambda: flow.post(f"/api/agent/runs/{run_id}/services/b1.s/restart", headers=h),
        "stop_service": lambda: flow.post(f"/api/agent/runs/{run_id}/services/b1.s/stop", headers=h,
                                          json={"reason": "done"}),
    }
    _profile(flow, [])
    for action, call in calls.items():
        r = call()
        assert (r.status_code, r.json()["detail"]) == (403, f"your profile does not allow {action}"), action

    _profile(flow, ALL)
    services = flow.app.state.services
    old = services._services[(run_id, "b1.s")].service
    r = calls["restart_service"]()
    assert r.status_code == 202, r.text
    assert services.has_services(run_id) and services._services[(run_id, "b1.s")].service is not old

    r = calls["stop_service"]()
    assert r.status_code == 202, r.text
    done = wait_status(flow, run_id, "completed", "failed", "stopped")
    stopped = [e["payload"]["reason"] for e in done["events"] if e["type"] == "service_stopped"]
    assert stopped == ["stopped by the b1 agent: done"]

    r = calls["rerun_step"]()
    assert r.status_code == 201, r.text
    rerun = r.json()
    assert rerun["parent_run_id"] == run_id
    done = wait_status(flow, rerun["id"], "completed", "failed", "stopped")
    assert {e["node_id"] for e in done["events"] if e["type"] == "node_finished"} == {"b1.a"}

    r = calls["run_tests"]()
    assert r.status_code == 200, r.text
    assert r.json() == {"started": 1}
    assert [s for s, _ in submitted] == ["flow"]


def test_narrowing_applies_to_the_next_call(flow):
    run_id = _serving_run(flow)
    h = _agent(flow)
    _profile(flow, ["stop_service"])
    r = flow.post(f"/api/agent/runs/{run_id}/services/nope/stop", headers=h, json={"reason": "x"})
    assert r.status_code == 403 and r.json()["detail"] == "node nope is not in box b1"  # allowed, past the profile
    _profile(flow, [])
    r = flow.post(f"/api/agent/runs/{run_id}/services/b1.s/stop", headers=h, json={"reason": "x"})
    assert (r.status_code, r.json()["detail"]) == (403, "your profile does not allow stop_service")
    assert flow.app.state.services.has_services(run_id)
    _profile(flow, ["stop_service"])  # widening again (the owner's own PUT)
    assert flow.post(f"/api/agent/runs/{run_id}/services/b1.s/stop", headers=h,
                     json={"reason": "x"}).status_code == 202


def test_rerun_outside_the_box_is_refused(flow):
    run_id = _serving_run(flow)
    h = _agent(flow)
    for node in ("b1x.a", "c", "m"):
        r = flow.post(f"/api/agent/runs/{run_id}/rerun", headers=h, json={"node": node})
        assert (r.status_code, r.json()["detail"]) == (403, f"node {node} is not in box b1"), node
    for path in ("restart", "stop"):
        r = flow.post(f"/api/agent/runs/{run_id}/services/b1x.a/{path}", headers=h, json={"reason": "x"})
        assert (r.status_code, r.json()["detail"]) == (403, "node b1x.a is not in box b1"), path


def test_actions_on_a_run_of_another_workflow_are_404(flow):
    from app.engine.graph import Workflow

    other = flow.post("/api/workflows", json={"name": "Other"}).json()
    run = flow.portal.call(flow.app.state.run_store.create_run, Workflow.model_validate(other))
    h = _agent(flow)
    assert flow.post(f"/api/agent/runs/{run.id}/rerun", headers=h, json={"node": "b1.a"}).status_code == 404
    assert flow.post(f"/api/agent/runs/{run.id}/services/b1.s/restart", headers=h).status_code == 404
    assert flow.post(f"/api/agent/runs/{run.id}/services/b1.s/stop", headers=h,
                     json={"reason": "x"}).status_code == 404


def test_a_service_that_is_not_running_is_404(flow):
    run_id = _serving_run(flow)
    h = _agent(flow)
    assert flow.post(f"/api/agent/runs/{run_id}/services/b1.a/restart", headers=h).status_code == 404
    assert flow.post(f"/api/agent/runs/{run_id}/services/b1.a/stop", headers=h,
                     json={"reason": "x"}).status_code == 404


def test_tests_of_a_group_are_refused(flow, submitted):
    r = flow.post("/api/agent/tests", headers=_agent(flow))
    assert (r.status_code, r.json()["detail"]) == (409, "this box is not published: it has no tests")
    assert submitted == []


def test_a_published_box_without_passed_tests_is_409(flow, submitted):
    r = flow.post("/api/agent/tests", headers=_agent(flow, "m"))
    assert (r.status_code, r.json()["detail"]) == (409, "no passed tests of loud v1 to run again")


def test_rerun_passed_resubmits_distinct_passed_tests(flow, submitted):
    _passed(flow)
    _passed(flow)
    _passed(flow, status="failed", inputs={"text": "other"})
    _passed(flow, inputs={"text": "later failed"})
    _passed(flow, status="failed", inputs={"text": "later failed"})  # its latest failed: not run again
    got = flow.portal.call(flow.app.state.tester.rerun_passed, "flow", "loud", 1)
    assert got == [{"id": 101, "status": "running"}]
    assert [body["inputs"] for _, body in submitted] == [{"text": "hi"}]
    assert submitted[0][1]["target"] == {"library": {"name": "loud", "version": 1}}
    with pytest.raises(TestError, match="no passed tests of loud v2 to run again"):
        flow.portal.call(flow.app.state.tester.rerun_passed, "flow", "loud", 2)


def test_the_test_a_master_was_published_on_counts_for_its_version(flow, submitted):
    """A new master node's only passed test is the draft test its proposal carried: it is run
    again on the published version, not refused as 'no passed tests'."""
    spec = flow.app.state.library.get("loud", 1).spec
    _passed(flow, spec=spec)
    _passed(flow, spec=spec.model_copy(update={"description": "another spec"}), inputs={"text": "no"})
    got = flow.portal.call(flow.app.state.tester.rerun_passed, "flow", "loud", 1)
    assert got == [{"id": 101, "status": "running"}]
    assert [(body["target"], body["inputs"]) for _, body in submitted] == [
        ({"library": {"name": "loud", "version": 1}}, {"text": "hi"})]


@pytest.fixture
def batch(flow, monkeypatch):
    """Each submission stores a running test of loud v1, as the tester would, without running it.
    Returns `end(id, status, **fields)`, which records how a test ended."""
    store = flow.app.state.run_store
    refuse = []

    async def submit(slug, request):
        if refuse:
            raise TestError(refuse.pop())
        body = request.model_dump(mode="json", by_alias=True, exclude_unset=True)
        return {"id": await store.test_add(slug, body, None, "running"), "status": "running"}

    monkeypatch.setattr(flow.app.state.tester, "submit", submit)

    def end(id, status, **fields):
        flow.portal.call(lambda: store.test_update(id, status=status, finished_at=time.time(), **fields))

    end.refuse = refuse
    return end


def _check(output, ok, actual="HI", expected="HI"):
    return {"output": output, "expected": {"equals": expected}, "actual": actual, "ok": ok, "note": ""}


def _started(flow, *inputs, headers=None):
    for text in inputs:
        _passed(flow, inputs={"text": text})
    r = flow.post("/api/agent/tests", headers=headers or _agent(flow, "m"))
    assert r.status_code == 200, r.text
    rows = flow.portal.call(flow.app.state.run_store.test_list, "flow")
    return r.json(), sorted(row["id"] for row in rows if row["status"] == "running")


def test_run_box_tests_answers_a_count(flow, batch):
    batch.refuse.append("5 tests of flow are running or waiting already: wait for one to end")
    answer, ids = _started(flow, "a", "b")
    assert answer == {"started": 1, "not_run": 1,
                      "why": "5 tests of flow are running or waiting already: wait for one to end"}
    assert len(ids) == 1


def test_the_summary_counts_the_latest_batch(flow, batch):
    h = _agent(flow, "m")
    r = flow.get("/api/agent/tests/summary", headers=h)
    assert (r.status_code, r.json()["detail"]) == (404, "no box tests started since TeamAI started: run_box_tests first")
    answer, (a, b, c, d) = _started(flow, "a", "b", "c", "d", headers=h)
    assert answer == {"started": 4}
    batch(a, "passed", checks=[_check("out", True)])
    batch(b, "failed", checks=[_check("out", False, actual="no")])
    batch(c, "error", error="boom")
    assert flow.get("/api/agent/tests/summary", headers=h).json() == {
        "passed": 1, "failed": 1, "error": 1, "running": 1}
    batch(d, "rejected")
    assert flow.get("/api/agent/tests/summary", headers=h).json() == {
        "passed": 1, "failed": 1, "error": 1, "running": 0, "not_run": 1}
    # another box's agent has no batch of its own
    assert flow.get("/api/agent/tests/summary", headers=_agent(flow)).status_code == 404


def test_list_failures_names_only_what_failed(flow, batch):
    h = _agent(flow, "m")
    _, (a, b, c) = _started(flow, "a", "b", "c", headers=h)
    batch(a, "passed", checks=[_check("out", True)])
    batch(b, "failed", checks=[_check("out", False, actual="no"), _check("len", True)])
    batch(c, "error", error="Traceback (most recent call last):\n  ...\nValueError: boom")
    assert flow.get("/api/agent/tests/failures", headers=h).json() == {"failures": [
        {"id": b, "failed": ["out"]},
        {"id": c, "error": "ValueError: boom"},
    ]}


def test_a_failure_shows_only_its_failing_checks_cut_short(flow, batch):
    h = _agent(flow, "m")
    _, (a,) = _started(flow, "a", headers=h)
    batch(a, "failed", checks=[_check("out", False, actual="x" * 50_000), _check("len", True)],
          outputs={"out": "x" * 50_000}, log="\n".join(f"line {i}" for i in range(100)))
    r = flow.get(f"/api/agent/tests/{a}/failure", headers=h)
    assert r.status_code == 200, r.text
    got = r.json()
    assert len(r.content) < 2000
    assert set(got) == {"id", "status", "checks", "log"} and got["status"] == "failed"
    [check] = got["checks"]
    assert check["output"] == "out" and check["expected"] == {"equals": "HI"}
    assert check["actual"].startswith("xxx") and check["actual"].endswith("… (50000 characters)")
    assert got["log"].splitlines() == [f"line {i}" for i in range(80, 100)]


def test_a_failure_of_another_box_or_workflow_is_refused(flow, batch):
    h = _agent(flow, "m")
    _, (a,) = _started(flow, "a", headers=h)
    draft = _passed(flow, spec=flow.app.state.library.get("loud", 1).spec)  # no test of the version
    assert flow.get(f"/api/agent/tests/{draft}/failure", headers=h).status_code == 403
    assert flow.get(f"/api/agent/tests/{a}/failure", headers=_agent(flow)).status_code == 403  # b1: not published
    assert flow.get("/api/agent/tests/999/failure", headers=h).status_code == 404


def _mode(client, mode):
    r = client.put("/api/workflows/flow/operator/mode", json={"mode": mode})
    assert r.status_code == 200, r.text


def test_monitor_mode_refuses_every_action_and_keeps_reads(flow, submitted):
    run_id = _serving_run(flow)
    h, hm = _agent(flow), _agent(flow, "m")
    _passed(flow)
    calls = {
        "rerun": lambda: flow.post(f"/api/agent/runs/{run_id}/rerun", headers=h, json={"node": "b1.a"}),
        "tests": lambda: flow.post("/api/agent/tests", headers=hm),
        "restart": lambda: flow.post(f"/api/agent/runs/{run_id}/services/b1.s/restart", headers=h),
        "stop": lambda: flow.post(f"/api/agent/runs/{run_id}/services/b1.s/stop", headers=h,
                                  json={"reason": "done"}),
    }
    _mode(flow, "monitor")
    for name, call in calls.items():
        r = call()
        assert r.status_code == 403, name
        detail = r.json()["detail"]
        assert (detail["error"], detail["mode"]) == ("monitor_mode", "monitor"), name
        assert detail["attempted"].startswith("POST /api/agent/"), name
    assert flow.app.state.services.has_services(run_id)
    assert submitted == []
    me = flow.get("/api/agent/me", headers=h)
    assert me.status_code == 200 and (me.json()["actions"], me.json()["monitor"]) == ([], True)
    assert flow.get("/api/agent/box", headers=h).status_code == 200
    assert flow.get("/api/agent/runs", headers=h).status_code == 200
    assert flow.get(f"/api/agent/runs/{run_id}", headers=h).status_code == 200
    assert flow.get(f"/api/agent/runs/{run_id}/services/b1.s/logs", headers=h).status_code == 200

    _mode(flow, "edit")
    me = flow.get("/api/agent/me", headers=h).json()
    assert (sorted(me["actions"]), me["monitor"]) == (sorted(ALL), False)
    assert calls["tests"]().status_code == 200
    assert calls["restart"]().status_code == 202
    assert calls["stop"]().status_code == 202
