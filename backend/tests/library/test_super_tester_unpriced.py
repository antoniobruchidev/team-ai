"""A node test runs under its workflow's budget: with one set, a service it uses with no price refuses it."""

import logging

import pytest

from test_tester import SLUG, World, done, draft, request

REFUSED = ("the test could not start: this workflow has a budget, and no price is set for: service free-api "
           "(node test). Add the price in Settings, or remove the budget.")


@pytest.fixture
async def w(tmp_path):
    world = await World().open(tmp_path)
    try:
        yield world
    finally:
        await world.close()


async def test_a_budgeted_test_of_a_draft_with_an_unpriced_service_is_refused(w):
    await w.store.set_limits(SLUG, 5.0, None, "owner")
    started = await w.tester.submit(SLUG, request(target=draft(network=True, services=["free-api"])))
    assert started["status"] == "error"
    row = await done(w, started["id"])
    assert row["status"] == "error" and row["error"] == REFUSED and row["run_id"] is None
    assert await w.store.list_runs(SLUG) == []
    assert [x["value"]["status"] for x in w.wake.woken] == ["error"]


async def test_a_priced_service_still_runs_under_a_budget(w):
    await w.store.set_limits(SLUG, 5.0, None, "owner")
    started = await w.tester.submit(SLUG, request(target=draft(network=True, services=["paid-api"])))
    assert started["status"] == "waiting"  # a paid service waits for the owner, as before
    assert await w.tester.decide(started["id"], True, "telegram") is True
    row = await done(w, started["id"])
    assert row["status"] == "passed", row["error"]


async def test_with_no_budget_an_unpriced_service_runs_as_before(w):
    started = await w.tester.submit(SLUG, request(target=draft(network=True, services=["free-api"])))
    assert started["status"] == "running"
    assert (await done(w, started["id"]))["status"] == "passed"


async def test_the_refusal_is_logged_without_a_traceback(w, caplog):
    await w.store.set_limits(SLUG, 5.0, None, "owner")
    with caplog.at_level(logging.INFO, logger="app.library.tester"):
        started = await w.tester.submit(SLUG, request(target=draft(network=True, services=["free-api"])))
        row = await done(w, started["id"])
    assert row["error"] == REFUSED
    mine = [r for r in caplog.records if r.name == "app.library.tester"]
    assert not [r for r in mine if r.levelno >= logging.ERROR or r.exc_info]
    assert any(r.levelno == logging.INFO and "refused" in r.getMessage() for r in mine)
