import sqlite3

import pytest

from app.engine.graph import Workflow
from app.store.runs import RunStore


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


def wf(slug="flow"):
    return Workflow(name=slug, slug=slug, nodes=[], edges=[])


async def test_store_round_trip_and_open_count(store):
    id = await store.test_add("flow", {"inputs": {"a": 1}}, "abc", "waiting")
    row = await store.test_get(id)
    assert row["body"] == {"inputs": {"a": 1}} and row["spec_hash"] == "abc" and row["status"] == "waiting"
    assert row["workflow_slug"] == "flow" and row["created"] > 0 and row["reached"] is None
    assert await store.test_get(id + 99) is None
    assert await store.test_open_count("flow") == 1
    await store.test_update(id, status="running", run_id="r1")
    assert await store.test_open_count("flow") == 1
    reached = [{"host": "example.com", "connections": 1, "bytes_up": 2, "bytes_down": 3}]
    await store.test_update(id, status="passed", outputs={"out": 1}, checks=[{"ok": True}], reached=reached,
                            log="hi", cost=0.5, finished_at=2.0)
    row = await store.test_get(id)
    assert row["outputs"] == {"out": 1} and row["reached"] == reached and row["log"] == "hi" and row["cost"] == 0.5
    assert await store.test_open_count("flow") == 0
    with pytest.raises(ValueError):
        await store.test_update(id, nope=1)
    other = await store.test_add("flow", {}, None, "rejected")
    await store.test_add("elsewhere", {}, None, "waiting")
    assert [r["id"] for r in await store.test_list("flow")] == [other, id]
    assert len(await store.test_list("flow", limit=1)) == 1


async def test_prune_keeps_referenced_and_recent(store):
    old, kept, recent = [await store.test_add("flow", {}, None, "passed") for _ in range(3)]
    await store.db.execute("UPDATE node_tests SET created = 1.0 WHERE id IN (?, ?)", (old, kept))
    await store.db.commit()
    assert await store.test_prune(before=100.0, keep={kept}) == 1
    assert await store.test_get(old) is None
    assert await store.test_get(kept) and await store.test_get(recent)


async def test_runs_have_a_kind(store, tmp_path):
    assert (await store.create_run(wf())).kind == "run"
    test_run = await store.create_run(wf(), kind="test")
    assert test_run.kind == "test"
    assert {r.id: r.kind for r in await store.list_runs("flow")}[test_run.id] == "test"

    path = tmp_path / "old.sqlite"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE runs (id TEXT PRIMARY KEY, workflow_slug TEXT NOT NULL, parent_run_id TEXT,"
        " status TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL, goal_result TEXT,"
        " cost REAL NOT NULL DEFAULT 0, tokens_in INTEGER NOT NULL DEFAULT 0,"
        " tokens_out INTEGER NOT NULL DEFAULT 0, workflow_snapshot TEXT NOT NULL);"
        "INSERT INTO runs (id, workflow_slug, status, started_at, workflow_snapshot)"
        " VALUES ('old', 'flow', 'completed', 1.0, '{\"name\":\"f\",\"slug\":\"flow\",\"nodes\":[],\"edges\":[]}');"
    )
    con.commit()
    con.close()
    migrated = RunStore(path)
    await migrated.open()
    try:
        assert (await migrated.get_run("old")).kind == "run"
    finally:
        await migrated.close()


async def test_a_node_tests_table_made_before_granted_gets_it(tmp_path):
    path = tmp_path / "old.sqlite"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE node_tests (id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL,"
        " body TEXT NOT NULL, spec_hash TEXT, status TEXT NOT NULL, run_id TEXT, outputs TEXT, checks TEXT,"
        " reached TEXT, log TEXT, error TEXT, cost REAL NOT NULL DEFAULT 0, created REAL NOT NULL,"
        " decided_at REAL, via TEXT, finished_at REAL);"
        "INSERT INTO node_tests (workflow_slug, body, status, created) VALUES ('flow', '{}', 'passed', 1.0);"
    )
    con.commit()
    con.close()
    migrated = RunStore(path)
    await migrated.open()
    try:
        assert (await migrated.test_get(1))["granted"] is None
        await migrated.test_update(1, granted={"lan": True, "host_ports": [11434]})
        assert (await migrated.test_get(1))["granted"] == {"lan": True, "host_ports": [11434]}
    finally:
        await migrated.close()


async def test_a_node_tests_table_made_before_written_gets_it(tmp_path):
    path = tmp_path / "old.sqlite"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE node_tests (id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL,"
        " body TEXT NOT NULL, spec_hash TEXT, status TEXT NOT NULL, run_id TEXT, outputs TEXT, checks TEXT,"
        " reached TEXT, log TEXT, error TEXT, cost REAL NOT NULL DEFAULT 0, created REAL NOT NULL,"
        " decided_at REAL, via TEXT, finished_at REAL, granted TEXT);"
        "INSERT INTO node_tests (workflow_slug, body, status, created) VALUES ('flow', '{}', 'passed', 1.0);"
    )
    con.commit()
    con.close()
    migrated = RunStore(path)
    await migrated.open()
    try:
        assert (await migrated.test_get(1))["written"] is None
        await migrated.test_update(1, written={"frames": [{"name": "out.png", "size": 3}]})
        assert (await migrated.test_get(1))["written"] == {"frames": [{"name": "out.png", "size": 3}]}
    finally:
        await migrated.close()
