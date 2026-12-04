import pytest

from app.store.runs import RunStore


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


async def test_one_live_incident_per_workflow(store):
    await store.incident_create("a", "r1")
    inc = await store.incident_open("a")
    assert inc["state"] == "open" and inc["attempts"] == 0 and inc["run_id"] == "r1"
    assert inc["fix_pending"] is False and inc["armed"] is False and inc["notes"] == []
    assert await store.incident_open("b") is None


async def test_attempts_count_up(store):
    inc = await store.incident_create("a", "r1")
    assert [await store.incident_add_attempt(inc["id"]) for _ in range(3)] == [1, 2, 3]
    await store.incident_set(inc["id"], fix_pending=True)
    assert (await store.incident_open("a"))["fix_pending"] is True
    await store.incident_add_attempt(inc["id"])
    assert (await store.incident_open("a"))["fix_pending"] is False


async def test_failures_count_apart_from_attempts(store):
    inc = await store.incident_create("a", "r1")
    assert [await store.incident_failed(inc["id"]) for _ in range(2)] == [1, 2]
    got = await store.incident_open("a")
    assert got["attempts"] == 0 and got["failures"] == 2


async def test_hand_then_close(store):
    inc = await store.incident_create("a", "r1")
    assert await store.incident_hand(inc["id"], "three attempts") is True
    assert await store.incident_hand(inc["id"], "again") is False
    got = await store.incident_open("a")
    assert got["state"] == "handed" and got["reason"] == "three attempts"
    assert await store.incident_close(inc["id"], "owner") is True
    assert await store.incident_open("a") is None
    assert await store.incident_close(inc["id"], "owner") is False


async def test_notes_come_back_in_order(store):
    inc = await store.incident_create("a", "r1")
    for kind in ("run", "note", "handed"):
        await store.incident_note_add(inc["id"], kind, f"text {kind}", run_id="r1" if kind == "run" else None)
    notes = (await store.incident_open("a"))["notes"]
    assert [n["kind"] for n in notes] == ["run", "note", "handed"]
    assert notes[0]["run_id"] == "r1" and notes[1]["run_id"] is None


async def test_list_puts_live_ones_first(store):
    c = await store.incident_create("c", "r1")
    await store.incident_close(c["id"], "run")
    h = await store.incident_create("h", "r2")
    await store.incident_hand(h["id"], "x")
    await store.incident_create("o", "r3")
    states = [i["state"] for i in await store.incidents_list()]
    assert len(states) == 3 and states[2] == "closed" and "closed" not in states[:2]


async def test_rename_carries_the_incident(store):
    inc = await store.incident_create("a", "r1")
    await store.rename_workflow("a", "b")
    assert (await store.incident_open("b"))["id"] == inc["id"]
    assert await store.incident_open("a") is None


async def test_delete_leaves_no_live_incident(store):
    await store.incident_create("a", "r1")
    await store.webhooks_delete_workflow("a")
    assert await store.incident_open("a") is None


async def test_a_second_live_incident_for_one_workflow_is_refused(store):
    first = await store.incident_create("a", "r1")
    with pytest.raises(Exception):
        await store.incident_create("a", "r2")
    await store.incident_hand(first["id"], "x")
    with pytest.raises(Exception):  # handed is still live
        await store.incident_create("a", "r2")
    await store.incident_close(first["id"], "owner")
    assert (await store.incident_create("a", "r3"))["run_id"] == "r3"


async def test_handed_count_counts_only_handed(store):
    a = await store.incident_create("a", "r1")
    await store.incident_create("b", "r2")
    c = await store.incident_create("c", "r3")
    assert await store.incidents_handed_count() == 0
    await store.incident_hand(a["id"], "x")
    await store.incident_hand(c["id"], "y")
    await store.incident_close(c["id"], "owner")
    assert await store.incidents_handed_count() == 1


async def test_arm_open_arms_only_open_ones(store):
    o = await store.incident_create("o", "r1")
    h = await store.incident_create("h", "r2")
    await store.incident_hand(h["id"], "x")
    c = await store.incident_create("c", "r3")
    await store.incident_close(c["id"], "run")
    assert await store.incidents_arm_open() == 1
    assert (await store.incident_open("o"))["armed"] is True
    assert (await store.incident_open("h"))["armed"] is False
