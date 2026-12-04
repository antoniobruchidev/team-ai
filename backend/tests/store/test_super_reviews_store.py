import pytest

from app.store.runs import RunStore


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


async def test_add_get_and_for(store):
    r = await store.review_add("proposal", 7, "flow")
    assert r["state"] == "waiting" and r["slug"] == "flow" and r["kind"] == "proposal" and r["ref"] == 7
    assert r["reasons"] == [] and r["flags"] == [] and r["verdict"] is None and r["cost"] == 0
    assert (await store.review_get(r["id"]))["id"] == r["id"]
    assert await store.review_get(999) is None
    newer = await store.review_add("proposal", 7, "flow")
    assert (await store.review_for("proposal", 7))["id"] == newer["id"]
    assert await store.review_for("write", 7) is None


async def test_set_roundtrips_lists(store):
    r = await store.review_add("write", 1, "flow")
    out = await store.review_set(r["id"], state="approved", verdict="approve", reasons=["a", "b"],
                                 flags=[{"line": 3, "why": "x"}], note="ok", model="m", cost=0.5, decided=12.0)
    assert out["reasons"] == ["a", "b"] and out["flags"] == [{"line": 3, "why": "x"}]
    assert out["state"] == "approved" and out["note"] == "ok" and out["cost"] == 0.5 and out["decided"] == 12.0
    assert (await store.review_get(r["id"])) == out
    with pytest.raises(ValueError):
        await store.review_set(r["id"], bogus=1)


async def test_open_lists_waiting_and_reviewing_only(store):
    a = await store.review_add("test", 1, "flow")
    b = await store.review_add("test", 2, "flow")
    c = await store.review_add("test", 3, "flow")
    d = await store.review_add("test", 4, "flow")
    await store.review_set(b["id"], state="reviewing")
    await store.review_set(c["id"], state="approved")
    await store.review_set(d["id"], state="owner")
    assert [r["id"] for r in await store.reviews_open()] == [a["id"], b["id"]]


async def test_recent_is_newest_first(store):
    ids = [(await store.review_add("test", i, "flow"))["id"] for i in range(3)]
    assert [r["id"] for r in await store.reviews_recent()] == ids[::-1]
    assert len(await store.reviews_recent(limit=2)) == 2


async def test_rename_carries_reviews(store):
    r = await store.review_add("proposal", 1, "a")
    await store.rename_workflow("a", "b")
    assert (await store.review_get(r["id"]))["slug"] == "b"


async def test_set_none_lists_store_empty_and_state_is_checked(store):
    r = await store.review_add("write", 1, "flow")
    out = await store.review_set(r["id"], reasons=None, flags=None)
    assert out["reasons"] == [] and out["flags"] == []
    with pytest.raises(ValueError):
        await store.review_set(r["id"], state="bogus")


async def test_release_is_one_update_and_a_lost_race_changes_nothing(store):
    id = await store.esc_add("flow", None, "t", 300, 1800, 0.0, "write", 1, True)
    assert await store.esc_release(id, 5.0, "new") is True
    assert await store.esc_release(id, 9.0, "again") is False
    row = await store.esc_get(id)
    assert row["text"] == "new" and row["next_send"] == 5.0 and row["held"] == 0


async def test_claim_refuses_a_held_row(store):
    id = await store.esc_add("flow", None, "t", 300, 1800, 0.0, "write", 1, True)
    assert await store.esc_claim(id, 0.0, 300.0, 300) is False


async def test_an_old_database_gains_held(tmp_path):
    import sqlite3
    path = tmp_path / "old.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE escalations (id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL,"
                " run_id TEXT, text TEXT NOT NULL, created REAL NOT NULL, next_send REAL NOT NULL,"
                " interval_s REAL NOT NULL, cap_s REAL NOT NULL, sends INTEGER NOT NULL DEFAULT 0,"
                " acked_at REAL, acked_via TEXT, last_error TEXT, kind TEXT NOT NULL DEFAULT 'page', ref INTEGER)")
    con.commit()
    con.close()
    s = RunStore(path)
    await s.open()
    try:
        id = await s.esc_add("flow", None, "t", 300, 1800, 0.0, "write", 1, True)
        assert (await s.esc_get(id))["held"] == 1
    finally:
        await s.close()


async def _run(store):
    from app.engine.graph import Workflow

    return (await store.create_run(Workflow(name="flow", slug="flow", nodes=[], edges=[]))).id


async def _event(store, run_id, type_, node_id, iteration=None, payload=None):
    from app.engine.events import RunEvent

    ev = RunEvent(seq=0, run_id=run_id, ts=1.0, type=type_, node_id=node_id, iteration=iteration,
                  payload=payload or {})
    await store.append(ev)
    return ev.seq


async def test_node_ended_since_reads_its_iteration_after_the_request(store):
    run = await _run(store)
    asked = await _event(store, run, "write_approval_requested", "a", 0, {"approval_id": 1})
    assert not await store.node_ended_since(run, "a", 0, asked)
    await _event(store, run, "node_finished", "a", 1)  # another iteration
    await _event(store, run, "node_finished", "b", 0)  # another node
    assert not await store.node_ended_since(run, "a", 0, asked)
    await _event(store, run, "node_failed", "a", 0)
    assert await store.node_ended_since(run, "a", 0, asked)
    assert not await store.node_ended_since(run, "a", 0, asked + 10)  # before the request does not count


async def test_node_ended_since_counts_a_tool_call_answered(store):
    run = await _run(store)
    asked = await _event(store, run, "write_approval_requested", "tool", 0, {"approval_id": 1})
    await _event(store, run, "tool_result", "llm", 0, {"tool": "t", "node_id": "other", "iteration": 0})
    assert not await store.node_ended_since(run, "tool", 0, asked)
    await _event(store, run, "tool_result", "llm", 0, {"tool": "t", "node_id": "tool", "iteration": 0})
    assert await store.node_ended_since(run, "tool", 0, asked)


async def test_write_approvals_open_of_run_leaves_out_rejected_and_cancelled(store):
    run = await _run(store)
    ids = [await store.write_approval_add(run, "flow", f"n{i}", None, {}) for i in range(4)]
    await store.write_approval_decide(ids[1], True, None, "owner")
    await store.write_approval_decide(ids[2], False, None, "owner")
    await store.write_approval_cancel(ids[3], "interrupted")
    other = await _run(store)
    await store.write_approval_add(other, "flow", "x", None, {})
    assert [r["id"] for r in await store.write_approvals_open_of_run(run)] == ids[:2]


async def test_move_is_compare_and_set(store):
    r = await store.review_add("test", 1, "flow")
    assert await store.review_move(r["id"], "waiting", "reviewing")
    assert not await store.review_move(r["id"], "waiting", "reviewing")  # not waiting any more
    assert not await store.review_move(999, "waiting", "reviewing")
    assert await store.review_move(r["id"], "reviewing", "approved", verdict="approve", reasons=["fine"],
                                   flags=[{"id": 1}], note="n", model="m", cost=0.25, decided=3.0)
    out = await store.review_get(r["id"])
    assert out["state"] == "approved" and out["reasons"] == ["fine"] and out["flags"] == [{"id": 1}]
    assert out["note"] == "n" and out["model"] == "m" and out["cost"] == 0.25 and out["decided"] == 3.0
    assert not await store.review_move(r["id"], "reviewing", "returned")
    assert (await store.review_get(r["id"]))["state"] == "approved"
    with pytest.raises(ValueError):
        await store.review_move(r["id"], "approved", "bogus")
    with pytest.raises(ValueError):
        await store.review_move(r["id"], "approved", "passed", state="owner")


async def test_reviews_in_lists_the_newest_in_those_states(store):
    a = await store.review_add("test", 1, "flow")
    b = await store.review_add("test", 2, "flow")
    c = await store.review_add("test", 3, "flow")
    await store.review_set(a["id"], state="approved")
    await store.review_set(c["id"], state="rejected")
    assert [r["id"] for r in await store.reviews_in(("approved", "rejected"))] == [c["id"], a["id"]]
    assert [r["id"] for r in await store.reviews_in(("approved", "rejected"), 1)] == [c["id"]]
    assert [r["id"] for r in await store.reviews_in(("waiting",))] == [b["id"]]
    with pytest.raises(ValueError):
        await store.reviews_in(("bogus",))


async def test_held_unreviewed_pages(store):
    def page(kind, ref, held=True, at=10.0):
        return store.esc_add("flow", None, "t", 300, 1800, at, kind, ref, held)

    lone = await page("proposal", 1)
    reviewed = await page("write", 2)
    await store.review_add("write", 2, "flow")
    ended = await page("test", 3)
    r = await store.review_add("test", 3, "flow")
    await store.review_set(r["id"], state="passed")
    await page("proposal", 4, held=False)
    await page("budget", 5)
    await page("proposal", 6, at=100.0)  # too new
    assert [p["id"] for p in await store.esc_held_unreviewed(50.0)] == [lone, ended]
    assert [p["id"] for p in await store.esc_held_unreviewed(50.0, 1)] == [lone]
    assert reviewed not in [p["id"] for p in await store.esc_held_unreviewed(1000.0)]


async def test_a_review_claimed_approved_or_rejected_still_holds_its_page(store):
    pages = []
    for ref, state in ((1, "approved"), (2, "rejected"), (3, "passed")):
        pages.append(await store.esc_add("flow", None, "t", 300, 1800, 10.0, "proposal", ref, True))
        r = await store.review_add("proposal", ref, "flow")
        await store.review_set(r["id"], state=state)
    assert [p["id"] for p in await store.esc_held_unreviewed(50.0)] == [pages[2]]
