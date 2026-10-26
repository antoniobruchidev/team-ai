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
