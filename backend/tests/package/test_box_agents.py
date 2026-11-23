import asyncio
import json
from types import SimpleNamespace

import pytest

from app.package import boxes as boxes_mod
from app.providers.base import Done, Usage
from tests.package.test_engine import HOOK, _done, _edge, _until, engine_and_jobs
from tests.package.test_steps import Scripted, _agents, _turn

BOOM = "raise ValueError('boom ' + 'x' * 400)"


def _box(*inner):
    return {
        "id": "b1", "type": "group", "agent": {"profile": "watch", "instructions": "Look after the box."},
        "config": {"nodes": [{"id": n, "type": "python_code", "title": f"title {n}",
                              "config": {"code": BOOM if n != "ok" else "result = inputs['input']"}}
                             for n in inner],
                   "edges": [],
                   "inputs": [{"name": "data", "type": "any", "targets": [[n, "input"] for n in inner]}],
                   "outputs": []},
    }


@pytest.fixture
def box_package(client, make_package):
    def make(name, *, actions=("rerun_step",), inner=("code",), tools=()):
        r = client.put("/api/agent-profiles/watch", json={"actions": list(actions), "tools": list(tools)})
        assert r.status_code == 200, r.text
        outside = {"id": "outside", "type": "python_code", "config": {"code": "result = inputs['input']"}}
        return make_package(name, [HOOK, _box(*inner), outside], [
            _edge(1, "hook", "body", "b1", "data"), _edge(2, "hook", "body", "outside", "input")])

    return make


def _script(monkeypatch, turns):
    provider = Scripted(turns)
    monkeypatch.setattr(boxes_mod, "get_provider", lambda name, catalog, keys: provider)
    return provider


def _tool_replies(provider):
    """Every tool reply the agent got: the last request holds them all."""
    return [m for m in provider.requests[-1].messages if m.role == "tool"]


async def _box_done(engine, run_id):
    async def check():
        found = [e for e in await engine.run_store.events(run_id) if e.type == "box_agent_done"]
        return found or None

    return await _until(check)


async def test_a_failure_in_a_box_runs_its_agent(box_package, home, monkeypatch):
    archive = box_package("Runs Agent")
    _agents(home)
    provider = _script(monkeypatch, [_turn(("get_box", {})), _turn(("done", {"summary": "nothing to do"}))])
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({"n": 1}))
        (done,) = await _box_done(engine, job["run_id"])
        assert done.payload == {"box": "b1", "summary": "nothing to do", "reruns": []}
    first = provider.requests[0]
    assert first.messages[0].content == f"Look after the box.\n\n{boxes_mod.RULE}"
    prompt = json.loads(first.messages[1].content)
    assert prompt["box"] == "b1" and prompt["node"] == "b1.code" and prompt["run_id"] == job["run_id"]
    assert "boom" in prompt["error"]
    assert [t.name for t in first.tools] == ["get_box", "get_run", "done", "rerun_step"]
    (reply,) = _tool_replies(provider)
    box = json.loads(reply.content)
    assert box["box"] == "b1"
    (node,) = box["nodes"]
    assert (node["id"], node["type"], node["title"]) == ("b1.code", "python_code", "b1 › title code")
    assert node["last_event"]["type"] == "node_failed"
    assert 0 < len(node["last_event"]["payload"]["error"]) <= boxes_mod.VALUE_MAX + 40


def test_the_nearest_box_with_an_agent_holds_the_node():
    agents = {"b1": object(), "b1.b2": object(), "c1": object()}
    assert boxes_mod.nearest_box(agents, "b1.b2.t") == "b1.b2"
    assert boxes_mod.nearest_box(agents, "b1.t") == "b1"
    assert boxes_mod.nearest_box(agents, "b1") is None and boxes_mod.nearest_box(agents, "b10.t") is None
    assert boxes_mod.nearest_box(agents, "outside") is None


async def test_rerun_step_only_inside_the_box_and_if_allowed(box_package, home, monkeypatch):
    archive = box_package("Reruns")
    _agents(home)
    provider = _script(monkeypatch, [
        _turn(("rerun_step", {"node": "outside"})),
        _turn(("rerun_step", {"node": "b1.code"})),
        _turn(("get_run", {"run_id": "r-other"})),
        _turn(("done", {"summary": "tried"})),
    ])
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({"n": 1}))
        (done,) = await _box_done(engine, job["run_id"])
        (new_id,) = done.payload["reruns"]
        assert new_id != job["run_id"]
        again = await engine.run_store.get_run(new_id)
        assert again.parent_run_id == job["run_id"]
        events = await engine.run_store.events(new_id)
        assert {e.node_id for e in events if e.type == "node_started"} == {"b1.code"}
    replies = _tool_replies(provider)
    assert replies[0].is_error and replies[0].content == "error: node outside is not in box b1"
    assert not replies[1].is_error and replies[1].content == new_id
    assert replies[2].is_error and "not this run or one you started" in replies[2].content


async def test_get_run_answers_this_run_and_the_ones_the_agent_started(box_package, home, monkeypatch):
    archive = box_package("Gets Run")
    _agents(home)

    class Follows(Scripted):
        """The second turn asks about the run the first one started, and about this one."""

        async def stream(self, req):
            if len(self.requests) == 1:
                started = [m for m in req.messages if m.role == "tool"][0].content
                mine = json.loads(req.messages[1].content)["run_id"]
                self.turns[0] = _turn(("get_run", {"run_id": started}), ("get_run", {"run_id": mine}))
            async for e in super().stream(req):
                yield e

    follows = Follows([_turn(("rerun_step", {"node": "b1.code"})), None, _turn(("done", {"summary": "ok"}))])
    follows.requests = []
    monkeypatch.setattr(boxes_mod, "get_provider", lambda *a: follows)
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({"n": 1}))
        await _box_done(engine, job["run_id"])
    started, mine, theirs = _tool_replies(follows)[:3]
    assert not started.is_error
    mine, theirs = json.loads(mine.content), json.loads(theirs.content)
    assert mine["run_id"] == started.content and mine["status"]  # the rerun may still be going
    assert theirs["run_id"] == job["run_id"] and theirs["failures"]


async def test_rerun_step_is_not_offered_without_permission(box_package, home, monkeypatch):
    archive = box_package("No Rerun", actions=())
    _agents(home)
    provider = _script(monkeypatch, [_turn(("rerun_step", {"node": "b1.code"})), _turn(("done", {"summary": "s"}))])
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({}))
        (done,) = await _box_done(engine, job["run_id"])
        assert done.payload["reruns"] == []
    assert [t.name for t in provider.requests[0].tools] == ["get_box", "get_run", "done"]
    assert _tool_replies(provider)[0].content == "error: there is no tool named rerun_step"


async def test_one_agent_per_box_per_run(box_package, home, monkeypatch):
    archive = box_package("One Agent")
    _agents(home)
    release = asyncio.Event()

    class Slow(Scripted):
        async def stream(self, req):
            await release.wait()
            async for e in super().stream(req):
                yield e

    slow = Slow([_turn(("done", {"summary": "one"}))])
    monkeypatch.setattr(boxes_mod, "get_provider", lambda *a: slow)
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({}))
        events = await engine.run_store.events(job["run_id"])
        assert [e.node_id for e in events if e.type == "node_failed"] == ["b1.code"]
        assert len(slow.requests) == 0 and len(engine.box_agents._tasks) == 1
        # a second failure in the same box and run, while the agent works: ignored
        await engine.box_agents.on_node_failed(SimpleNamespace(run_id=job["run_id"]),
                                               SimpleNamespace(node_id="b1.other", payload={"error": "e"}))
        assert len(engine.box_agents._tasks) == 1
        release.set()
        (done,) = await _box_done(engine, job["run_id"])
        assert done.payload["summary"] == "one"
        await asyncio.sleep(0.2)
        assert len([e for e in await engine.run_store.events(job["run_id"]) if e.type == "box_agent_done"]) == 1
    assert len(slow.requests) == 1


async def test_the_summary_is_a_run_event(box_package, home, monkeypatch):
    archive = box_package("Summary")
    _agents(home)
    _script(monkeypatch, [_turn(("done", {"summary": "all fine"}))])
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({}))
        await _box_done(engine, job["run_id"])
        run = await engine.run_store.get_run(job["run_id"])
        events = await engine.run_store.events(job["run_id"])
        (done,) = [e for e in events if e.type == "box_agent_done"]
        assert done.payload == {"box": "b1", "summary": "all fine", "reruns": []}
        assert run.status != "stopped"


async def test_a_box_agent_that_times_out_is_recorded_and_the_run_is_not_stopped(box_package, home, monkeypatch):
    archive = box_package("Times Out")
    _agents(home)
    monkeypatch.setattr(boxes_mod, "BOX_TIMEOUT_S", 0.2)

    class Hang(Scripted):
        async def stream(self, req):
            await asyncio.sleep(60)
            yield Done(text="", usage=Usage(), model="m", tool_calls=[])

    monkeypatch.setattr(boxes_mod, "get_provider", lambda *a: Hang([]))
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({}))
        (done,) = await _box_done(engine, job["run_id"])
        assert done.payload["summary"].startswith("timed out") and done.payload["reruns"] == []
        assert (await engine.run_store.get_run(job["run_id"])).status != "stopped"


async def test_close_cancels_a_running_box_agent(box_package, home, monkeypatch):
    archive = box_package("Closes")
    _agents(home)

    class Hang(Scripted):
        async def stream(self, req):
            await asyncio.sleep(60)
            yield Done(text="", usage=Usage(), model="m", tool_calls=[])

    monkeypatch.setattr(boxes_mod, "get_provider", lambda *a: Hang([]))
    async with engine_and_jobs(archive, home) as (engine, jobs):
        await _done(engine, await jobs.submit({}))
        assert len(engine.box_agents._tasks) == 1
        task = next(iter(engine.box_agents._tasks.values()))
    assert task.cancelled()


async def test_reruns_are_bounded_one_live_at_a_time_and_their_failures_stay_out_of_the_outbox(
        box_package, home, monkeypatch):
    archive = box_package("Bounded")
    _agents(home)
    rerun = ("rerun_step", {"node": "b1.code"})

    class Waits(Scripted):
        async def stream(self, req):
            if len(self.requests) in (1, 2, 3):  # let the previous rerun end before the next one
                prev = [m for m in req.messages if m.role == "tool"][-1].content
                async with asyncio.timeout(20):
                    while engine_ref[0].manager.is_live(prev):
                        await asyncio.sleep(0.02)
            async for e in super().stream(req):
                yield e

    # turn 1 and an immediate second rerun (the first is live or just ended), then three more
    waits = Waits([_turn(rerun), _turn(rerun), _turn(rerun), _turn(rerun), _turn(("done", {"summary": "s"}))])
    monkeypatch.setattr(boxes_mod, "get_provider", lambda *a: waits)
    engine_ref = []
    posted = []

    async def on_failure(failure):
        posted.append(failure)

    async with engine_and_jobs(archive, home, on_failure=on_failure) as (engine, jobs):
        engine_ref.append(engine)
        job = await _done(engine, await jobs.submit({}))
        (done,) = await _box_done(engine, job["run_id"])
        assert len(done.payload["reruns"]) == 3
        assert all(f"{rid} (" in done.payload["summary"] for rid in done.payload["reruns"])
        assert [f["run_id"] for f in posted] == [job["run_id"]]
    replies = _tool_replies(waits)
    assert [r.is_error for r in replies] == [False, False, False, True]
    assert replies[3].content == "error: this agent has used its 3 reruns"


async def test_a_rerun_waits_for_the_previous_one_to_end(box_package, home, monkeypatch):
    archive = box_package("One Live")
    _agents(home)
    release = asyncio.Event()
    rerun = ("rerun_step", {"node": "b1.code"})
    provider = _script(monkeypatch, [_turn(rerun), _turn(rerun), _turn(("done", {"summary": "s"}))])
    async with engine_and_jobs(archive, home) as (engine, jobs):
        original = engine.manager.is_live
        monkeypatch.setattr(engine.manager, "is_live", lambda rid: not release.is_set() or original(rid))
        job = await _done(engine, await jobs.submit({}))
        (done,) = await _box_done(engine, job["run_id"])
        (first,) = done.payload["reruns"]
    first_reply, second_reply = _tool_replies(provider)
    assert second_reply.is_error and second_reply.content == f"error: wait for run {first} to end (get_run)"


async def test_a_later_failure_in_the_same_run_and_box_gets_a_new_agent(box_package, home, monkeypatch):
    archive = box_package("Again")
    _agents(home)
    provider = _script(monkeypatch, [_turn(("done", {"summary": "first"})), _turn(("done", {"summary": "second"}))])
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({}))
        await _box_done(engine, job["run_id"])
        await _until(lambda: _no_tasks(engine))
        await engine.box_agents.on_node_failed(SimpleNamespace(run_id=job["run_id"]),
                                               SimpleNamespace(node_id="b1.code", payload={"error": "again"}))

        async def two():
            return len([e for e in await engine.run_store.events(job["run_id"]) if e.type == "box_agent_done"]) == 2

        await _until(two)
    assert len(provider.requests) == 2


async def _no_tasks(engine):
    return not engine.box_agents._tasks
