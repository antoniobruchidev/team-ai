import json

import pytest

from app.engine.events import RunEvent
from app.engine.graph import Workflow
from app.store.runs import RunStore, deref


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


def wf(slug="flow"):
    return Workflow(name=slug, slug=slug, nodes=[], edges=[])


def ev(run_id, type="log", **kw):
    return RunEvent(seq=0, run_id=run_id, ts=1.0, type=type, **kw)


async def test_create_and_get_run_snapshot(store):
    w = wf()
    r = await store.create_run(w)
    assert len(r.id) == 12 and r.status == "running" and r.parent_run_id is None
    got = await store.get_run(r.id)
    assert got == r
    assert got.workflow_snapshot == w.model_dump()
    assert got.workflow_slug == "flow"
    assert [x.id for x in await store.list_runs("flow")] == [r.id]
    assert await store.list_runs("other") == []


async def test_append_assigns_increasing_seq_and_events_after(store):
    r = await store.create_run(wf())
    r2 = await store.create_run(wf())
    evs = [ev(r.id, payload={"i": i}) for i in range(3)]
    for e in evs:
        await store.append(e)
    other = ev(r2.id)
    await store.append(other)
    assert [e.seq for e in evs] == [0, 1, 2]
    assert other.seq == 0
    got = await store.events(r.id)
    assert [e.seq for e in got] == [0, 1, 2]
    assert got[1].payload == {"i": 1}
    assert [e.seq for e in await store.events(r.id, after_seq=0)] == [1, 2]


async def test_put_blob_over_threshold_returns_ref_and_get_blob_roundtrip(store):
    r = await store.create_run(wf())
    small = {"a": "x"}
    assert await store.put_blob(r.id, "n", 0, "out", small) == small
    big = {"text": "y" * 5000}
    ref = await store.put_blob(r.id, "n", 0, "out", big)
    assert deref(ref) and not deref(small) and not deref("s")
    assert ref["size"] == len(json.dumps(big).encode())
    assert ref["preview"] == json.dumps(big)[:200]
    assert await store.get_blob(r.id, ref["$blob"]) == big
    other = await store.create_run(wf())
    with pytest.raises(KeyError):
        await store.get_blob(other.id, ref["$blob"])


async def test_mark_interrupted_only_touches_live_runs(store):
    ids = {}
    for st in ["running", "waiting", "paused", "completed", "failed", "stopped"]:
        r = await store.create_run(wf())
        await store.set_status(r.id, st)
        ids[st] = r.id
    assert await store.mark_interrupted() == 3
    for st, rid in ids.items():
        expect = "interrupted" if st in ("running", "waiting", "paused") else st
        assert (await store.get_run(rid)).status == expect
    assert (await store.get_run(ids["completed"])).finished_at is not None
    assert (await store.get_run(ids["running"])).finished_at is not None


async def test_mark_interrupted_stops_paging_for_pending_writes_of_interrupted_runs(store):
    live = await store.create_run(wf())
    await store.set_status(live.id, "waiting")
    done = await store.create_run(wf())
    await store.set_status(done.id, "completed")
    pending = await store.write_approval_add(live.id, "flow", "py", 1, {"input": "hi"})
    other = await store.write_approval_add(done.id, "flow", "py", 1, {})
    page = await store.esc_add("flow", live.id, "x", 300, 1800, 0.0, "write", pending)
    kept = await store.esc_add("flow", done.id, "y", 300, 1800, 0.0, "write", other)
    await store.mark_interrupted()
    assert (await store.esc_get(page))["acked_via"] == "interrupted"
    assert (await store.esc_get(kept))["acked_at"] is None
    assert (await store.write_approval_get(pending))["status"] == "cancelled"
    assert (await store.write_approval_get(other))["status"] == "pending"


async def test_mark_interrupted_closes_the_wakes_of_interrupted_runs(store):
    live = await store.create_run(wf())
    await store.set_status(live.id, "waiting")
    done = await store.create_run(wf())
    await store.set_status(done.id, "completed")
    stale = await store.wake_add("flow", live.id, "brief", 1, "a")
    run_end = await store.wake_add("flow", done.id, "run_end", None, {"status": "completed"})
    await store.mark_interrupted()
    row = await store.wake_get(stale)
    assert row["closed"] is not None and row["closed_by"] == "interrupted"
    assert [r["id"] for r in await store.wakes_open("flow")] == [run_end]  # informational, kept


async def test_mark_interrupted_closes_every_open_step_wake(store):
    """No run survives a restart: a step wake left open by an ended run is closed too."""
    done = await store.create_run(wf())
    await store.set_status(done.id, "completed")
    stray = await store.wake_add("flow", done.id, "agent_step", None, {"step": "judge"})
    kept = await store.wake_add("flow", done.id, "brief", 1, "a")
    await store.mark_interrupted()
    row = await store.wake_get(stray)
    assert row["closed"] is not None and row["closed_by"] == "interrupted"
    assert [r["id"] for r in await store.wakes_open("flow")] == [kept]


async def test_node_history_across_runs(store):
    r1 = await store.create_run(wf("a"))
    r2 = await store.create_run(wf("a"))
    r3 = await store.create_run(wf("b"))
    await store.record_node_io(r1.id, "n", 0, {"x": 1}, {"y": 1}, "ok", None, 1.0, 2.0, {"t": 1})
    await store.record_node_io(r2.id, "n", 0, {"x": 2}, None, "error", "boom", 3.0, 4.0, None)
    await store.record_node_io(r2.id, "n", 1, {"x": 3}, {"y": 3}, "ok", None, 5.0, 6.0, None)
    await store.record_node_io(r3.id, "n", 0, {"x": 9}, {}, "ok", None, 7.0, 8.0, None)
    h = await store.node_history("a", "n")
    assert [(d["run_id"], d["iteration"]) for d in h] == [(r2.id, 1), (r2.id, 0), (r1.id, 0)]
    assert h[1]["error"] == "boom" and h[1]["outputs"] is None
    assert h[2]["usage"] == {"t": 1} and h[2]["outputs"] == {"y": 1}
    assert await store.last_inputs(r2.id, "n") == {"x": 3}
    assert await store.last_inputs(r2.id, "zzz") is None


async def test_usage_accumulates(store):
    r = await store.create_run(wf())
    await store.add_usage(r.id, 10, 5, 0.5)
    await store.add_usage(r.id, 1, 2, 0.25)
    got = await store.get_run(r.id)
    assert (got.tokens_in, got.tokens_out, got.cost) == (11, 7, 0.75)


async def test_memory_and_goal_result(store):
    assert await store.memory_get("flow", "k") is None
    await store.memory_set("flow", "k", {"v": 1})
    await store.memory_set("flow", "k", [2])
    assert await store.memory_get("flow", "k") == [2]
    r = await store.create_run(wf())
    await store.set_status(r.id, "completed", {"answer": 42})
    got = await store.get_run(r.id)
    assert got.goal_result == {"answer": 42} and got.finished_at is not None


_MOVED = ("runs", "memory", "workflow_settings", "operator_sessions", "wake_queue",
          "telegram_messages", "escalations", "write_approvals", "proposals")


async def _count(store, table, slug):
    async with store.db.execute(f"SELECT COUNT(*) FROM {table} WHERE workflow_slug = ?", (slug,)) as cur:
        return (await cur.fetchone())[0]


async def _seed_every_table(store, slug):
    run = await store.create_run(wf(slug))
    await store.memory_set(slug, "k", 1)
    await store.set_operator_mode(slug, "edit", "owner")
    await store.operator_session_start(slug, 1, "edit", "owner")
    await store.wake_add(slug, run.id, "in", None, "v")
    await store.tg_add("out", "hi", slug=slug)
    await store.esc_add(slug, run.id, "page", 60, 600, 1.0)
    await store.write_approval_add(run.id, slug, "n", None, {})
    await store.proposal_add(slug, "graph", {}, None)
    return run


async def test_rename_workflow_moves_every_table(store):
    run = await _seed_every_table(store, "old")
    await store.tg_state_set("last_selected", "old")
    before = (await store.get_run(run.id)).workflow_snapshot
    await store.rename_workflow("old", "new")
    for table in _MOVED:
        assert await _count(store, table, "old") == 0, table
        assert await _count(store, table, "new") == 1, table
    assert await store.tg_state_get("last_selected") == "new"
    assert (await store.get_run(run.id)).workflow_snapshot == before


async def test_rename_workflow_leaves_other_last_selected(store):
    await store.tg_state_set("last_selected", "other")
    await store.rename_workflow("old", "new")
    assert await store.tg_state_get("last_selected") == "other"


async def test_slug_has_rows(store):
    assert not await store.slug_has_rows("new")
    await store.memory_set("new", "k", 1)
    assert await store.slug_has_rows("new")


async def test_rename_workflow_rolls_back_on_error(store, monkeypatch):
    await _seed_every_table(store, "old")
    real, calls = store.db.execute, []

    def execute(sql, *args):
        if sql.startswith("UPDATE"):
            calls.append(sql)
            if len(calls) == 3:
                raise RuntimeError("boom")
        return real(sql, *args)

    monkeypatch.setattr(store.db, "execute", execute)
    with pytest.raises(RuntimeError):
        await store.rename_workflow("old", "new")
    monkeypatch.undo()
    for table in _MOVED:
        assert await _count(store, table, "old") == 1, table


async def test_list_runs_pages_through_runs_sharing_a_start_time(store):
    ids = [(await store.create_run(wf())).id for _ in range(3)]
    await store.db.execute("UPDATE runs SET started_at = 5")
    await store.db.commit()
    newest_first = ids[::-1]
    first = await store.list_runs("flow", limit=2)
    assert [r.id for r in first] == newest_first[:2]
    second = await store.list_runs("flow", before=first[-1].started_at, before_id=first[-1].id, limit=2)
    assert [r.id for r in second] == newest_first[2:]


async def test_opening_a_super_messages_table_without_kind_adds_it(tmp_path):
    import sqlite3
    path = tmp_path / "old.sqlite"
    first = RunStore(path)
    await first.open()
    await first.close()
    db = sqlite3.connect(path)  # super_messages as it was before notices
    db.executescript(
        "DROP TABLE super_messages;"
        "CREATE TABLE super_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL,"
        " text TEXT NOT NULL, created REAL NOT NULL, delivered REAL);"
        "INSERT INTO super_messages (workflow_slug, text, created) VALUES ('wf', 'old', 1.0);")
    db.commit()
    db.close()
    s = RunStore(path)
    await s.open()
    try:
        assert [m["kind"] for m in await s.super_messages_open()] == ["operator"]
        row = await s.super_message_add("", "n", "shell")
        assert row["kind"] == "shell"
        assert [m["kind"] for m in await s.super_messages_recent()] == ["operator", "shell"]
    finally:
        await s.close()
