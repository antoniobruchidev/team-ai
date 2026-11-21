import pytest

from app.agents.profiles import ACTIONS, Profile, ProfileStore
from app.store.runs import RunStore


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield ProfileStore(s)
    await s.close()


def test_profile_rejects_unknown_actions_and_bad_names():
    with pytest.raises(ValueError):
        Profile(name="Ops", actions=[])
    with pytest.raises(ValueError):
        Profile(name="ops", actions=["deploy"])
    assert Profile(name="ops", actions=["stop_service", "rerun_step", "stop_service"]).actions == ["rerun_step", "stop_service"]
    assert set(Profile(name="ops", actions=list(ACTIONS)).actions) == set(ACTIONS)


def test_widens():
    p = Profile(name="w", actions=["rerun_step"])
    empty = Profile(name="w", actions=[])
    assert ProfileStore.widens(None, empty) is True
    assert ProfileStore.widens(p, empty) is False
    assert ProfileStore.widens(empty, p) is True
    assert ProfileStore.widens(p, p) is False


async def test_store_round_trip(store):
    assert await store.get("watch") is None
    await store.put(Profile(name="watch", actions=["run_tests"]))
    await store.put(Profile(name="ops", actions=["rerun_step", "stop_service"]))
    assert (await store.get("watch")).actions == ["run_tests"]
    assert [p.name for p in await store.list()] == ["ops", "watch"]
    await store.put(Profile(name="watch", actions=[]))
    assert (await store.get("watch")).actions == []
    await store.delete("watch")
    assert await store.get("watch") is None
    assert [p.name for p in await store.list()] == ["ops"]
