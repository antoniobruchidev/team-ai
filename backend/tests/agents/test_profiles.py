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


def test_a_profile_lists_tools():
    assert Profile(name="p", actions=[], tools=["web"]).tools == ["web"]
    assert Profile(name="p", actions=[]).tools == []
    assert Profile(name="p", actions=[], tools=["web", "files", "web"]).tools == ["files", "web"]
    with pytest.raises(ValueError, match="unknown tools: shell"):
        Profile(name="p", actions=[], tools=["shell"])


def test_gaining_a_tool_widens():
    none = Profile(name="p", actions=[], tools=[])
    files = Profile(name="p", actions=[], tools=["files"])
    assert ProfileStore.widens(none, files) is True
    assert ProfileStore.widens(files, none) is False


async def test_tools_survive_the_store(store):
    await store.put(Profile(name="p", actions=["run_tests"], tools=["web", "files"]))
    assert (await store.get("p")).tools == ["files", "web"]
    assert [p.tools for p in await store.list()] == [["files", "web"]]


async def test_a_database_made_before_tools_opens_with_none(tmp_path):
    import aiosqlite

    path = tmp_path / "old.sqlite"
    async with aiosqlite.connect(path) as db:
        await db.execute("CREATE TABLE agent_profiles (name TEXT PRIMARY KEY, actions TEXT NOT NULL, updated REAL NOT NULL)")
        await db.execute("INSERT INTO agent_profiles VALUES ('old', '[\"run_tests\"]', 1.0)")
        await db.commit()
    s = RunStore(path)
    await s.open()
    try:
        old = await ProfileStore(s).get("old")
        assert old.actions == ["run_tests"] and old.tools == []
    finally:
        await s.close()
