import sqlite3

import pytest

from app.store.runs import RunStore


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


@pytest.fixture
async def legacy_db_store(tmp_path):
    path = tmp_path / "legacy.sqlite"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE operator_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL,"
        " pid INTEGER, session_id TEXT, mode TEXT NOT NULL, started_at REAL NOT NULL, stopped_at REAL,"
        " started_by TEXT, resumable INTEGER NOT NULL DEFAULT 0, os_user TEXT);"
        "CREATE TABLE workflow_settings (workflow_slug TEXT PRIMARY KEY,"
        " operator_mode TEXT NOT NULL DEFAULT 'edit', wake_on_run_end INTEGER NOT NULL DEFAULT 1,"
        " updated_at REAL, updated_by TEXT);"
        "INSERT INTO operator_sessions (workflow_slug, pid, mode, started_at) VALUES ('wf', 1, 'edit', 1.0);"
        "INSERT INTO workflow_settings (workflow_slug) VALUES ('wf');"
    )
    con.commit()
    con.close()
    s = RunStore(path)
    await s.open()
    yield s
    await s.close()


async def test_agent_defaults_to_claude_code(store):
    s = await store.get_workflow_settings("wf")
    assert s["operator_agent"] == "claude_code" and s["operator_model"] == ""


async def test_set_operator_agent_round_trips(store):
    await store.set_operator_agent("wf", "opencode", "openai/gpt-5.4-mini", "owner")
    s = await store.get_workflow_settings("wf")
    assert (s["operator_agent"], s["operator_model"]) == ("opencode", "openai/gpt-5.4-mini")
    assert s["operator_mode"] == "edit"  # untouched


async def test_set_operator_agent_keeps_mode(store):
    await store.set_operator_mode("wf", "monitor", "owner")
    await store.set_operator_agent("wf", "opencode", "", "owner")
    assert (await store.get_workflow_settings("wf"))["operator_mode"] == "monitor"


async def test_set_operator_agent_rejects_unknown(store):
    with pytest.raises(ValueError):
        await store.set_operator_agent("wf", "codex", "", "owner")


async def test_last_session_per_agent(store):
    a = await store.operator_session_start("wf", 10, "edit", "owner", agent="claude_code")
    b = await store.operator_session_start("wf", 11, "edit", "owner", agent="opencode")
    assert (await store.last_operator_session("wf", "claude_code"))["id"] == a
    assert (await store.last_operator_session("wf", "opencode"))["id"] == b
    assert (await store.last_operator_session("wf"))["id"] == b
    assert await store.last_operator_session("other", "opencode") is None


async def test_rows_before_migration_read_as_claude_code(legacy_db_store):
    row = await legacy_db_store.last_operator_session("wf", "claude_code")
    assert row is not None and row["agent"] == "claude_code"
    s = await legacy_db_store.get_workflow_settings("wf")
    assert s["operator_agent"] == "claude_code" and s["operator_model"] == ""
