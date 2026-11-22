import json
import logging

import httpx
import pytest
import respx

from app.package.engine import open_engine
from app.package.outbox import BACKOFF_CAP_S, HEALTH, OUTBOX_KEEP_S, heartbeat_once
from app.webhooks import sign
from test_engine import (  # noqa: F401 - the fixtures and helpers of the engine tests
    HOOK, HOOK_TO_CODE, _code, _done, _edge, _set_up, engine_and_jobs, home, make_package,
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
        await heartbeat_once(engine)
        assert (await engine.run_store.outbox_rows())[0]["body"]["last_ok_at"] == clock.now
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
