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
