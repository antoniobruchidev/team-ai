import pytest

from app.store.runs import RunStore


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


async def test_settings_default_to_edit(store):
    assert await store.get_workflow_settings("flow") == {
        "operator_mode": "edit",
        "wake_on_run_end": True,
        "operator_agent": "claude_code",
        "operator_model": "",
        "operator_cap_usd": 5.0,
        "budget_usd": None,
        "ceiling_usd": None,
        "notify_phone": False,
    }


async def test_set_mode_round_trip_is_per_workflow(store):
    await store.set_operator_mode("flow", "monitor", "owner")
    assert (await store.get_workflow_settings("flow"))["operator_mode"] == "monitor"
    assert (await store.get_workflow_settings("other"))["operator_mode"] == "edit"
    await store.set_operator_mode("flow", "edit", "owner")
    assert (await store.get_workflow_settings("flow"))["operator_mode"] == "edit"


async def test_set_mode_rejects_unknown_mode(store):
    with pytest.raises(ValueError):
        await store.set_operator_mode("flow", "yolo", "owner")


async def test_operator_session_rows(store):
    assert await store.last_operator_session("flow") is None
    first = await store.operator_session_start("flow", 101, "edit", "owner")
    await store.operator_session_set_session_id(first, "s1")
    await store.operator_session_stop(first)
    second = await store.operator_session_start("flow", 102, "monitor", "owner")
    assert second != first
    row = await store.last_operator_session("flow")
    assert row["id"] == second and row["pid"] == 102 and row["mode"] == "monitor"
    assert row["session_id"] is None and row["stopped_at"] is None and row["started_by"] == "owner"
    assert await store.last_operator_session("other") is None
    await store.operator_session_stop(second)
    stopped = (await store.last_operator_session("flow"))["stopped_at"]
    await store.operator_session_stop(second)  # idempotent: keeps the first stop time
    assert (await store.last_operator_session("flow"))["stopped_at"] == stopped


async def test_resumable_flag_round_trips(store):
    sid = await store.operator_session_start("flow", 101, "edit", "owner")
    row = await store.last_operator_session("flow")
    assert row["resumable"] == 0 and row["os_user"] is None
    await store.operator_session_set_resumable(sid, True)
    assert (await store.last_operator_session("flow"))["resumable"] == 1


async def test_migration_adds_the_columns_to_an_old_database(tmp_path):
    import aiosqlite

    path = tmp_path / "old.sqlite"
    async with aiosqlite.connect(path) as db:
        await db.execute(
            "CREATE TABLE operator_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " workflow_slug TEXT NOT NULL, pid INTEGER, session_id TEXT, mode TEXT NOT NULL,"
            " started_at REAL NOT NULL, stopped_at REAL, started_by TEXT)"
        )
        await db.execute(
            "INSERT INTO operator_sessions (workflow_slug, pid, session_id, mode, started_at)"
            " VALUES ('flow', 5, 'old', 'edit', 1.0)"
        )
        await db.commit()
    store = RunStore(path)
    await store.open()
    try:
        row = await store.last_operator_session("flow")
        assert row["session_id"] == "old" and row["resumable"] == 0 and row["os_user"] is None
    finally:
        await store.close()
    again = RunStore(path)  # a second open finds the columns already there
    await again.open()
    await again.close()
