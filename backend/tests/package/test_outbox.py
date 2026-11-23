import asyncio
import json
import logging
import os
import signal
import sys

import httpx
import pytest
import respx

from app.package.engine import open_engine
from app.nodes.base import NodeError
from app.package import outbox as outbox_mod
from app.package.outbox import (
    BACKOFF_CAP_S, HEALTH, OUTBOX_KEEP_S, RUN_OK, OutboxPoster, heartbeat_forever, heartbeat_once,
)
from app.webhooks import sign
from tests.package.test_engine import (  # the helpers of the engine tests (their fixtures are in conftest.py)
    BACKEND, CRASH, HOOK, HOOK_TO_CODE, TESTS, _code, _done, _edge, _set_up, _slow_code, engine_and_jobs,
)

HEALTH_URL = "https://teamai.example.com/package-health/box-one"
CRM_URL = "https://hooks.example.com/in"


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def _hook_to_post():
    return [HOOK, {"id": "post", "type": "webhook_post", "config": {"destination": "crm"}}], \
        [_edge(1, "hook", "body", "post", "body")]


async def _engine(make_package, home, name="Out", nodes=None, edges=()):
    archive = make_package(name, nodes or [HOOK, _code("result = 1")], edges)
    _set_up(home, webhook="intake")
    return await open_engine(archive, home)


async def test_webhook_post_in_a_package_queues_and_sends(make_package, home):
    nodes, edges = _hook_to_post()
    archive = make_package("Posts", nodes, edges)
    _set_up(home, webhook="intake")
    with respx.mock(assert_all_mocked=True) as m:
        route = m.post(CRM_URL).respond(200, json={"ok": True})
        async with engine_and_jobs(archive, home) as (engine, jobs):
            job_id = await jobs.submit({"n": 1})
            job = await _done(engine, job_id)
            events = await engine.run_store.events(job["run_id"])
            reply = next(e.payload["outputs"] for e in events if e.type == "node_finished" and e.node_id == "post")["reply"]
            assert not route.called  # the node got its answer before anything was sent
            post_id = reply["queued"]
            assert await engine.outbox.drain_once() == 1
            assert await engine.outbox.drain_once() == 0
        request = route.calls.last.request
        assert request.headers["X-TeamAI-Post-Id"] == post_id
        ts = request.headers["X-TeamAI-Timestamp"]
        assert request.headers["X-TeamAI-Signature"] == sign("dest-secret", ts, request.content)
        assert json.loads(request.content) == {"n": 1}


async def test_heartbeats_coalesce_and_failures_keep_order(make_package, home):
    engine = await _engine(make_package, home)
    clock = Clock()
    engine.outbox.clock = clock
    try:
        with respx.mock(assert_all_mocked=True) as m:
            route = m.post(HEALTH_URL).mock(side_effect=httpx.ConnectError("down"))
            for period in range(10):
                await heartbeat_once(engine)
                if period in (2, 5, 7):
                    await engine.report_failure(f"r{period}", "code", f"boom {period}")
                await engine.outbox.drain_once()
                clock.now += 300
            rows = await engine.run_store.outbox_rows()
            assert [r["kind"] for r in rows].count("heartbeat") == 1
            assert [r["kind"] for r in rows].count("failure") == 3
            assert all(r["last_error"] == "could not be reached (ConnectError)" for r in rows if r["tries"])
            route.mock(return_value=httpx.Response(200))
            clock.now += 10_000
            assert await engine.outbox.drain_once() == 4
        sent = [json.loads(c.request.content) for c in route.calls if c.optional_response is not None]
        assert [b["kind"] for b in sent] == ["failure"] * 3 + ["heartbeat"]
        assert [b["run_id"] for b in sent[:3]] == ["r2", "r5", "r7"]
        assert [c.request.headers["X-TeamAI-Post-Id"] for c in route.calls if c.optional_response is not None] == \
            [b["id"] for b in sent]
        assert sent[3]["package"]["slug"] and sent[3]["interval_s"] == 300
        assert await engine.run_store.outbox_rows() == []
        assert await engine.run_store.outbox_state_get(RUN_OK) is None  # delivering health changes nothing
        await heartbeat_once(engine)
        assert (await engine.run_store.outbox_rows())[0]["body"]["last_ok_at"] is None
    finally:
        await engine.close()


async def test_backoff_doubles_to_cap(make_package, home):
    engine = await _engine(make_package, home)
    clock = Clock()
    engine.outbox.clock = clock
    try:
        await engine.outbox.add("failure", HEALTH, {"kind": "failure"}, "f-1")
        waits = []
        with respx.mock(assert_all_mocked=True) as m:
            route = m.post(HEALTH_URL).respond(503)
            for _ in range(10):
                assert await engine.outbox.drain_once() == 0
                row = (await engine.run_store.outbox_rows())[0]
                waits.append(row["next_at"] - clock.now)
                assert row["last_error"] == "answered 503"
                calls = route.call_count
                clock.now += waits[-1] - 1
                await engine.outbox.drain_once()
                assert route.call_count == calls  # not due yet
                clock.now += 1
        assert waits == [5, 10, 20, 40, 80, 160, 320, 600, 600, 600]
        assert max(waits) == BACKOFF_CAP_S
    finally:
        await engine.close()


async def test_rows_older_than_keep_are_dropped(make_package, home, caplog):
    engine = await _engine(make_package, home)
    clock = Clock()
    engine.outbox.clock = clock
    try:
        await engine.outbox.add("failure", HEALTH, {"kind": "failure"}, "f-old")
        clock.now += OUTBOX_KEEP_S + 1
        with caplog.at_level(logging.WARNING), respx.mock(assert_all_mocked=True, assert_all_called=False) as m:
            route = m.post(HEALTH_URL).respond(200)
            assert await engine.outbox.drain_once() == 0
            assert not route.called
        assert await engine.run_store.outbox_rows() == []
        assert "f-old" in caplog.text
    finally:
        await engine.close()


async def test_unknown_destination_stays_until_it_ages_out(make_package, home):
    engine = await _engine(make_package, home)
    clock = Clock()
    engine.outbox.clock = clock
    try:
        await engine.outbox.add("post", "gone", {"a": 1}, "p-1")
        assert await engine.outbox.drain_once() == 0
        assert (await engine.run_store.outbox_rows())[0]["last_error"] == "unknown destination"
        clock.now += OUTBOX_KEEP_S + 1
        await engine.outbox.drain_once()
        assert await engine.run_store.outbox_rows() == []
    finally:
        await engine.close()


async def test_a_failed_node_posts_a_failure(make_package, home):
    archive = make_package("Fails", [HOOK, _code("raise ValueError('boom')")], HOOK_TO_CODE)
    _set_up(home, webhook="intake")
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({"n": 1}))
        rows = await engine.run_store.outbox_rows()
        assert [r["kind"] for r in rows] == ["failure"]
        body = rows[0]["body"]
        assert body["run_id"] == job["run_id"] and body["node"] == "code" and "boom" in body["error"]
        assert body["id"] == rows[0]["post_id"] and rows[0]["destination"] == HEALTH
        manifest = engine.manifest
        assert body["package"] == {"slug": manifest["slug"], "version": manifest["package_version"]}


async def test_a_row_waiting_out_its_backoff_holds_back_the_rows_behind_it(make_package, home):
    engine = await _engine(make_package, home)
    clock = Clock()
    engine.outbox.clock = clock
    try:
        with respx.mock(assert_all_mocked=True) as m:
            route = m.post(HEALTH_URL).respond(503)
            await engine.outbox.add("failure", HEALTH, {"n": 1}, "f1")
            await engine.outbox.drain_once()
            clock.now += 1
            await engine.outbox.add("failure", HEALTH, {"n": 2}, "f2")
            for _ in range(5):  # N rows queued for a down destination: one try per backoff period
                await engine.outbox.add("failure", HEALTH, {"n": 3}, "f3")
            assert await engine.outbox.drain_once() == 0
            assert route.call_count == 1
            route.respond(200)
            clock.now += 10
            assert await engine.outbox.drain_once() == 7
        ids = [c.request.headers["X-TeamAI-Post-Id"] for c in route.calls][1:]
        assert ids[:2] == ["f1", "f2"]
    finally:
        await engine.close()


async def test_a_stuck_destination_does_not_block_another(make_package, home):
    engine = await _engine(make_package, home)
    try:
        with respx.mock(assert_all_mocked=True) as m:
            m.post(HEALTH_URL).respond(503)
            crm = m.post(CRM_URL).respond(200)
            await engine.outbox.add("failure", HEALTH, {"n": 1}, "f1")
            await engine.outbox.add("post", "crm", {"n": 2}, "p1")
            assert await engine.outbox.drain_once() == 1
            assert crm.called
        assert [r["post_id"] for r in await engine.run_store.outbox_rows()] == ["f1"]
    finally:
        await engine.close()


async def test_a_body_that_can_never_be_sent_fails_the_node_at_enqueue(make_package, home):
    engine = await _engine(make_package, home)
    try:
        poster = OutboxPoster(engine.outbox)
        with pytest.raises(NodeError, match="not JSON"):
            await poster.post("crm", {"x": float("nan")}, "p1")
        with pytest.raises(NodeError, match="256 KB"):
            await poster.post("crm", {"x": "a" * 300_000}, "p2")
        assert await engine.run_store.outbox_rows() == []
    finally:
        await engine.close()


@pytest.mark.parametrize("status,kept", [(400, False), (413, False), (415, False), (422, False),
                                         (401, True), (403, True), (404, True), (500, True)])
async def test_refused_bodies_are_dropped_and_setup_problems_retried(make_package, home, caplog, status, kept):
    engine = await _engine(make_package, home)
    try:
        await engine.outbox.add("post", "crm", {"n": 1}, "p-x")
        await engine.outbox.add("post", "crm", {"n": 2}, "p-y")
        with caplog.at_level(logging.WARNING), respx.mock(assert_all_mocked=True) as m:
            route = m.post(CRM_URL).respond(status)
            await engine.outbox.drain_once()
        left = [r["post_id"] for r in await engine.run_store.outbox_rows()]
        if kept:
            assert left == ["p-x", "p-y"] and route.call_count == 1
        else:
            assert left == [] and route.call_count == 2  # it did not block the row behind it
            assert "p-x" in caplog.text and "crm" in caplog.text and str(status) in caplog.text
    finally:
        await engine.close()


async def test_a_row_build_post_refuses_is_dropped(make_package, home, monkeypatch, caplog):
    engine = await _engine(make_package, home)
    try:
        def refuse(*_a):
            raise NodeError("the body is not JSON")

        monkeypatch.setattr(outbox_mod, "build_post", refuse)
        await engine.outbox.add("post", "crm", {"n": 1}, "p-bad")
        with caplog.at_level(logging.WARNING):
            await engine.outbox.drain_once()
        assert await engine.run_store.outbox_rows() == []
        assert "p-bad" in caplog.text
    finally:
        await engine.close()


async def test_a_huge_or_missing_error_is_bounded_in_the_failure(make_package, home):
    engine = await _engine(make_package, home)
    try:
        await engine.report_failure("r1", "code", "x" * 100_000)
        await engine.report_failure("r2", "code", None)
        first, second = [r["body"] for r in await engine.run_store.outbox_rows()]
        assert len(first["error"]) == 8000 and first["error"].endswith("… (cut)")
        assert second["error"] == "the node failed"
    finally:
        await engine.close()


async def test_a_heartbeat_that_fails_is_logged_and_the_next_one_tried(make_package, home, monkeypatch, caplog):
    engine = await _engine(make_package, home)
    engine.package.heartbeat_s = 0.01
    calls = []
    real = outbox_mod.heartbeat_once

    async def flaky(e):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("disk")
        await real(e)

    monkeypatch.setattr(outbox_mod, "heartbeat_once", flaky)
    try:
        with caplog.at_level(logging.ERROR):
            task = asyncio.create_task(heartbeat_forever(engine))
            for _ in range(200):
                if await engine.run_store.outbox_rows():
                    break
                await asyncio.sleep(0.02)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert [r["kind"] for r in await engine.run_store.outbox_rows()] == ["heartbeat"]
        assert "could not be queued" in caplog.text
    finally:
        await engine.close()


async def test_an_interrupted_run_at_restart_makes_a_failure_row(make_package, home, tmp_path):
    flag = tmp_path / "go"
    archive = make_package("Crash2", [HOOK, _code(_slow_code(flag))], HOOK_TO_CODE)
    _set_up(home, webhook="intake")
    script = tmp_path / "scripts" / "crash.py"
    script.parent.mkdir()
    script.write_text(CRASH)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(script), str(BACKEND), str(TESTS), str(archive), str(home),
        stdout=asyncio.subprocess.PIPE, start_new_session=True)
    try:
        line = await asyncio.wait_for(proc.stdout.readline(), 120)
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
    run_id = line.decode().split()[2]
    flag.touch()
    async with engine_and_jobs(archive, home) as (engine, jobs):
        rows = [r for r in await engine.run_store.outbox_rows() if r["kind"] == "failure"]
        assert [r["body"]["run_id"] for r in rows] == [run_id]
        assert rows[0]["body"]["error"]


async def _last_ok(engine):
    await heartbeat_once(engine)
    return (await engine.run_store.outbox_rows())[-1]["body"]["last_ok_at"]


async def test_last_ok_at_is_the_end_of_the_last_completed_run(make_package, home):
    ok = make_package("Fine", [HOOK, _code("result = 1")], HOOK_TO_CODE)
    _set_up(home, webhook="intake")
    async with engine_and_jobs(ok, home) as (engine, jobs):
        assert await _last_ok(engine) is None
        job = await _done(engine, await jobs.submit({"n": 1}))
        ended = (await engine.run_store.get_run(job["run_id"])).finished_at
        assert (await _last_ok(engine)) == pytest.approx(ended, abs=1)
        before = await _last_ok(engine)
        with respx.mock(assert_all_mocked=True) as m:  # delivering health leaves it alone
            m.post(HEALTH_URL).respond(200)
            await engine.report_failure("r1", "code", "boom")
            await engine.outbox.drain_once()
        assert await _last_ok(engine) == before
    async with engine_and_jobs(ok, home) as (engine, _jobs):  # it survives a reopen
        assert await _last_ok(engine) == before


async def test_a_failed_run_does_not_set_last_ok_at(make_package, home):
    bad = make_package("Broken", [HOOK, _code("raise ValueError('boom')")], HOOK_TO_CODE)
    _set_up(home, webhook="intake")
    async with engine_and_jobs(bad, home) as (engine, jobs):
        await _done(engine, await jobs.submit({"n": 1}))
        assert await _last_ok(engine) is None
