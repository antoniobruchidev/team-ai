"""A draft's test may bring a service the catalog lacks (ticket 37): it always waits for the owner,
its page lists the new service's sites, and once approved the draft reaches them."""

import pytest

import test_box_tests as bt
import test_tester as tt
from app.library.tester import TestError

SLUG = tt.SLUG
HUB = {"title": "Model hub", "charge": "unit", "unit": "file", "sites": ["hub.example.org", "*.cdn.example.org"]}


@pytest.fixture
async def w(tmp_path):
    world = await tt.World().open(tmp_path)
    try:
        yield world
    finally:
        await world.close()


def hub_request(**over):
    return tt.request(target=tt.draft(network=True, services=["free-api", "model-hub"]),
                      new_services={"model-hub": HUB}, **over)


async def test_a_test_bringing_a_new_service_waits_and_its_page_lists_the_sites(w, monkeypatch):
    calls = tt._capture(monkeypatch)
    started = await w.tester.submit(SLUG, hub_request())
    assert started["status"] == "waiting"
    [page] = w.escalations.opened
    assert ("Model hub, new: not in the catalog, sites: hub.example.org, *.cdn.example.org, "
            "reached in this test only, no key") in page["text"]
    await w.tester.settle()
    assert calls == [] and await w.store.list_runs(SLUG) == []


async def test_once_approved_the_draft_reaches_the_new_sites_too(w, monkeypatch):
    calls = tt._capture(monkeypatch)
    started = await w.tester.submit(SLUG, hub_request())
    assert await w.tester.decide(started["id"], True, "web")
    assert (await tt.done(w, started["id"]))["status"] == "passed"
    [kw] = calls
    assert kw["hosts"] == ["*.cdn.example.org", "example.com", "hub.example.org"]
    assert kw["network"] is False and kw["lan"] is False
    assert w.services.find("model-hub") is None  # the test adds nothing to the catalog


@pytest.mark.parametrize("over,problem", [
    ({"new_services": {"free-api": HUB}}, "free-api is in the catalog already: leave it out of new_services"),
    ({"new_services": {"other-hub": HUB}}, "new service other-hub is not listed in the spec's services"),
    ({"new_services": {"Bad_Id": HUB}}, "service ids are lower-case letters, digits and hyphens: 'Bad_Id'"),
])
async def test_a_new_service_the_spec_does_not_need_is_refused(w, over, problem):
    req = tt.request(target=tt.draft(network=True, services=["free-api", "model-hub"]), **over)
    with pytest.raises(TestError, match="^" + problem.replace("(", r"\(").replace(")", r"\)") + "$"):
        await w.tester.submit(SLUG, req)
    assert await w.store.test_list(SLUG) == []


async def test_a_library_version_brings_no_new_service(w):
    key = bt.publish(w)
    name, version = key.split(":")[1].split("@")
    req = tt.request(target={"library": {"name": name, "version": int(version)}},
                     new_services={"model-hub": HUB})
    with pytest.raises(TestError, match="^a library version's services are in the catalog: new_services "
                                        "is for draft code$"):
        await w.tester.submit(SLUG, req)


async def test_a_box_test_gives_its_inner_draft_the_new_sites_once_approved(w, monkeypatch):
    calls = tt._capture(monkeypatch, out={"y": 6})
    fetch = tt.spec(title="Fetch", network=True, services=["model-hub"])
    m = bt.master(bt.one_node_graph("draft:fetch"), drafts={"fetch": fetch.model_dump()})
    started = await w.tester.submit(SLUG, bt.box_request(m, new_services={"model-hub": HUB}))
    assert started["status"] == "waiting"
    [page] = w.escalations.opened
    assert "Inside: dbl (Fetch): " in page["text"] and "sites: hub.example.org, *.cdn.example.org" in page["text"]
    assert await w.tester.decide(started["id"], True, "web")
    assert (await tt.done(w, started["id"]))["status"] == "passed"
    [kw] = calls
    assert kw["hosts"] == ["*.cdn.example.org", "hub.example.org"]


async def test_a_box_new_service_no_draft_inside_lists_is_refused(w):
    m = bt.master(bt.one_node_graph(bt.publish(w)))
    with pytest.raises(TestError, match="^new service model-hub is not listed in the spec's services$"):
        await w.tester.submit(SLUG, bt.box_request(m, new_services={"model-hub": HUB}))


async def test_a_rerun_on_the_published_version_leaves_the_new_services_out(w, monkeypatch):
    tt._capture(monkeypatch)
    started = await w.tester.submit(SLUG, hub_request())
    await w.tester.decide(started["id"], True, "web")
    assert (await tt.done(w, started["id"]))["status"] == "passed"
    # Published with the service now in the catalog (as approving the proposal would add it).
    info = type(w.services.find("free-api")).model_validate({"id": "model-hub", **HUB})
    w.services.services = {**w.services.services, "model-hub": info}
    version = w.library.add(tt.spec(network=True, services=["free-api", "model-hub"]), proposal=None,
                            proposed_by="o", proposed_at=1.0, approved_by="o")
    w.registry.register_library(tt.LibraryNodeType(version, w.envs, w.secrets, w.services))
    [result] = await w.tester.rerun_passed(SLUG, version.spec.name, version.version)
    assert "error" not in result, result
    row = await w.tester.get(result["id"])
    assert "new_services" not in row["body"]
