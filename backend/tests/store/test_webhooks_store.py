import hashlib
import hmac
import sqlite3
import stat

import pytest

from app.store.runs import RunStore
from app.store.webhook_secrets import WebhookSecrets
from app.webhooks import WEBHOOK_LOG_KEEP, sign


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


def test_sign_matches_a_vector_computed_here():
    digest = hmac.new(b"s3cret", b"1700000000." + b'{"a":1}', hashlib.sha256).hexdigest()
    assert sign("s3cret", "1700000000", b'{"a":1}') == "sha256=" + digest


async def test_put_get_and_list(store):
    await store.webhook_put("alpha", "flow", True)
    await store.webhook_put("beta", "other", False)
    assert await store.webhook_get("nope") is None
    got = await store.webhook_get("alpha")
    assert got["slug"] == "flow" and got["enabled"] is True and got["created_at"] > 0
    assert (await store.webhook_get("beta"))["enabled"] is False
    assert [w["name"] for w in await store.webhooks_list()] == ["alpha", "beta"]
    assert [w["name"] for w in await store.webhooks_list("other")] == ["beta"]
    await store.webhook_put("alpha", "flow", False)
    assert (await store.webhook_get("alpha"))["enabled"] is False


async def test_the_log_keeps_the_newest_twenty(store):
    await store.webhook_put("alpha", "flow", True)
    await store.webhook_put("beta", "flow", True)
    await store.webhook_post_add("beta", 200, "started", "rb")
    for i in range(25):
        await store.webhook_post_add("alpha", 202, f"o{i}", f"r{i}")
    posts = await store.webhook_posts("alpha")
    assert len(posts) == WEBHOOK_LOG_KEEP == 20
    assert [p["outcome"] for p in posts] == [f"o{i}" for i in range(24, 4, -1)]
    assert posts[0]["status"] == 202 and posts[0]["run_id"] == "r24"
    assert len(await store.webhook_posts("beta")) == 1


async def test_renaming_a_workflow_moves_its_webhooks(store):
    await store.webhook_put("alpha", "old", True)
    await store.webhook_put("beta", "keep", True)
    await store.webhooks_rename_workflow("old", "new")
    assert [w["name"] for w in await store.webhooks_list("new")] == ["alpha"]
    assert await store.webhooks_list("old") == []
    assert len(await store.webhooks_list("keep")) == 1


async def test_deleting_a_workflow_deletes_its_webhooks_and_their_posts(store):
    await store.webhook_put("alpha", "gone", True)
    await store.webhook_put("beta", "gone", True)
    await store.webhook_put("gamma", "stay", True)
    for n in ("alpha", "gamma"):
        await store.webhook_post_add(n, 200, "ok", None)
    assert await store.webhooks_delete_workflow("gone") == ["alpha", "beta"]
    assert await store.webhook_get("alpha") is None
    assert await store.webhook_posts("alpha") == []
    assert len(await store.webhook_posts("gamma")) == 1
    assert await store.webhooks_delete_workflow("gone") == []


async def test_deleting_a_webhook_deletes_its_posts(store):
    await store.webhook_put("alpha", "flow", True)
    await store.webhook_post_add("alpha", 200, "ok", None)
    await store.webhook_delete("alpha")
    assert await store.webhook_get("alpha") is None and await store.webhook_posts("alpha") == []


async def test_opening_a_database_made_without_the_tables_adds_them(tmp_path):
    path = tmp_path / "old.sqlite"
    first = RunStore(path)
    await first.open()
    await first.close()
    db = sqlite3.connect(path)  # what a database from before webhooks looks like
    db.executescript("DROP TABLE webhooks; DROP TABLE webhook_posts;")
    db.commit()
    db.close()
    s = RunStore(path)
    await s.open()
    try:
        await s.webhook_put("alpha", "flow", True)
        await s.webhook_post_add("alpha", 200, "ok", None)
        assert len(await s.webhook_posts("alpha")) == 1
    finally:
        await s.close()


async def test_a_repeated_refusal_coalesces_into_one_row(store):
    await store.webhook_post_add("alpha", 202, "started", "r1")
    for _ in range(30):
        await store.webhook_post_add("alpha", 401, "bad signature", None)
    await store.webhook_post_add("alpha", 403, "webhook is off", None)
    await store.webhook_post_add("alpha", 401, "bad signature", None)
    posts = await store.webhook_posts("alpha")
    assert [(p["status"], p["count"]) for p in posts] == [(401, 31), (403, 1), (202, 1)]


async def test_alternating_refusals_cannot_push_out_a_started_row(store):
    await store.webhook_post_add("alpha", 202, "started", "r1")
    for i in range(40):
        await store.webhook_post_add("alpha", 413 if i % 2 else 401, "x" if i % 2 else "y", None)
    posts = await store.webhook_posts("alpha")
    assert [(p["status"], p["count"]) for p in posts] == [(413, 20), (401, 20), (202, 1)]


async def test_successes_never_coalesce(store):
    await store.webhook_post_add("alpha", 202, "started", "r1")
    await store.webhook_post_add("alpha", 202, "started", "r2")
    assert [p["run_id"] for p in await store.webhook_posts("alpha")] == ["r2", "r1"]


async def test_opening_a_posts_table_without_count_adds_it(tmp_path):
    path = tmp_path / "old.sqlite"
    first = RunStore(path)
    await first.open()
    await first.close()
    db = sqlite3.connect(path)  # webhook_posts as Task 2 first made it
    db.executescript("DROP TABLE webhook_posts; CREATE TABLE webhook_posts (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                     " name TEXT NOT NULL, at REAL NOT NULL, status INTEGER NOT NULL, outcome TEXT NOT NULL,"
                     " run_id TEXT); INSERT INTO webhook_posts (name, at, status, outcome) VALUES"
                     " ('alpha', 1.0, 401, 'bad signature');")
    db.commit()
    db.close()
    s = RunStore(path)
    await s.open()
    try:
        await s.webhook_post_add("alpha", 401, "bad signature", None)
        assert [p["count"] for p in await s.webhook_posts("alpha")] == [2]
    finally:
        await s.close()


def test_secrets_round_trip_and_delete(tmp_path):
    ws = WebhookSecrets(tmp_path / "t" / "webhook-secrets.json")
    assert ws.get("alpha") is None
    ws.set("alpha", "one")
    ws.set("beta", "two")
    assert ws.get("alpha") == "one"
    ws.delete("alpha")
    ws.delete("missing")
    assert ws.get("alpha") is None and ws.get("beta") == "two"


def test_secrets_file_is_mode_600(tmp_path):
    ws = WebhookSecrets(tmp_path / "webhook-secrets.json")
    ws.set("alpha", "one")
    ws.set("alpha", "two")
    assert stat.S_IMODE(ws.path.stat().st_mode) == 0o600
