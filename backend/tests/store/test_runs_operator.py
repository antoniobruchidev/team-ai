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
