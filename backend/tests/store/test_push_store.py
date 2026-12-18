import sqlite3

import pytest

from app.store.runs import RunStore


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


async def test_token_add_is_idempotent_and_keeps_newest_device(store):
    await store.push_token_add("ExponentPushToken[a]", "d1")
    await store.push_token_add("ExponentPushToken[a]", "d2")
    [row] = await store.push_tokens()
    assert row["token"] == "ExponentPushToken[a]" and row["device"] == "d2" and row["created_at"] > 0
    await store.push_token_remove("ExponentPushToken[a]")
    await store.push_token_remove("ExponentPushToken[a]")
    assert await store.push_tokens() == []


async def test_tokens_remove_drops_only_named(store):
    for t in ("ExponentPushToken[a]", "ExponentPushToken[b]", "ExponentPushToken[c]"):
        await store.push_token_add(t, None)
    await store.push_tokens_remove(["ExponentPushToken[a]", "ExponentPushToken[c]"])
    assert [r["token"] for r in await store.push_tokens()] == ["ExponentPushToken[b]"]
    await store.push_tokens_remove([])


async def test_notify_phone_defaults_off_and_round_trips(store):
    assert (await store.get_workflow_settings("wf"))["notify_phone"] is False
    await store.set_notify_phone("wf", True, "owner")
    assert (await store.get_workflow_settings("wf"))["notify_phone"] is True
    assert await store.notify_phone_slugs() == ["wf"]
    await store.set_notify_phone("wf", False, "owner")
    assert await store.notify_phone_slugs() == []


async def test_rename_moves_notify_phone(store):
    await store.set_notify_phone("wf", True, "owner")
    await store.rename_workflow("wf", "wf2")
    assert await store.notify_phone_slugs() == ["wf2"]


async def test_migration_adds_notify_phone_to_old_db(tmp_path):
    path = tmp_path / "old.sqlite"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE workflow_settings (workflow_slug TEXT PRIMARY KEY,"
        " operator_mode TEXT NOT NULL DEFAULT 'edit', wake_on_run_end INTEGER NOT NULL DEFAULT 1,"
        " updated_at REAL, updated_by TEXT);"
        "INSERT INTO workflow_settings (workflow_slug) VALUES ('wf');"
    )
    con.commit()
    con.close()
    s = RunStore(path)
    await s.open()
    try:
        assert (await s.get_workflow_settings("wf"))["notify_phone"] is False
        await s.set_notify_phone("wf", True, "owner")
        assert await s.notify_phone_slugs() == ["wf"]
    finally:
        await s.close()


async def test_clear_notify_phone_switches_off_and_never_creates_a_row(store):
    await store.clear_notify_phone("ghost")
    assert await store.slug_has_rows("ghost") is False
    await store.set_notify_phone("wf", True, "owner")
    await store.clear_notify_phone("wf")
    assert await store.notify_phone_slugs() == []
