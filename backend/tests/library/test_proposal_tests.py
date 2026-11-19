"""A node proposal names a test that passed on exactly its spec; a sites proposal changes a service's sites."""

from functools import partial

import pytest

from app.library.node_tests import spec_hash
from app.library.spec import LibrarySpec
from tests.library.passed_test import passed_test

_WHY = "because the owner asked for this and it cannot be done with the nodes that exist today. " * 3
_CASE = {"why": _WHY, "reach": "https://example.com", "effect": "read"}
_SPEC = {
    "name": "pair", "title": "Pair", "description": "makes two texts", "effect": "read",
    "inputs": [], "outputs": [{"name": "a", "type": "text"}, {"name": "b", "type": "text"}],
    "code": "a = 'x'\nb = 'y'",
}
_PAIR = {"family": "pairs", "variant": "plain", "family_description": "Makes pairs."}


class _NoEnvs:
    async def ensure(self, packages):
        import sys
        return sys.executable

    def purge(self, keep):
        pass


@pytest.fixture
def settings(settings, tmp_path):
    """A shared services file of this test's own: the sites tests write to it."""
    return settings.model_copy(update={"services_yaml": tmp_path / "external-resources.yaml"})


@pytest.fixture
def c(client):
    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    return client


def _store(client):
    return client.app.state.run_store


def _passed(client, spec=_SPEC, slug="flow"):
    return client.portal.call(passed_test, _store(client), slug, spec)


def _node(operator, **kw):
    return operator.post("/api/workflows/flow/proposals",
                         json={"kind": "node", "case": _CASE, "spec": _SPEC, **_PAIR, **kw})


def _refusal(test_id):
    return f"test #{test_id} is not a passing test of this code: run_test on exactly the spec you propose"


def _page(client):
    [page] = client.portal.call(_store(client).esc_open, "flow", "proposal")
    return page["text"]


def test_node_proposal_without_a_test_is_refused(c, operator):
    r = _node(operator)
    assert r.status_code == 422 and "test_id" in r.text
    r = _node(operator, test_id=999)
    assert r.status_code == 422 and r.json()["detail"] == _refusal(999)
    assert c.get("/api/proposals").json() == []


def test_proposal_with_a_failed_test_is_refused(c, operator):
    spec = LibrarySpec.model_validate(_SPEC)
    for status in ("failed", "error", "running", "waiting", "rejected"):
        tid = c.portal.call(_store(c).test_add, "flow", {"target": {"spec": _SPEC}}, spec_hash(spec), status)
        r = _node(operator, test_id=tid)
        assert r.status_code == 422 and r.json()["detail"] == _refusal(tid), status
    assert c.get("/api/proposals").json() == []


def test_proposal_with_a_test_of_other_code_is_refused(c, operator):
    tid = _passed(c, {**_SPEC, "code": _SPEC["code"] + " "})  # one character of code differs
    r = _node(operator, test_id=tid)
    assert r.status_code == 422 and r.json()["detail"] == _refusal(tid)
    assert _node(operator, test_id=_passed(c)).status_code == 201


def test_proposal_with_another_workflows_test_is_refused(c, operator):
    tid = _passed(c, slug="other")
    r = _node(operator, test_id=tid)
    assert r.status_code == 422 and r.json()["detail"] == _refusal(tid)


def test_page_names_the_passing_test(c, operator):
    tid = _passed(c)
    store = _store(c)
    row = c.portal.call(store.test_get, tid)
    sites = {"output": "(sites)", "expected": {"equals": []}, "actual": [], "ok": True, "note": ""}
    c.portal.call(partial(store.test_update, tid, checks=[*row["checks"], sites]))  # not an output: not counted
    assert _node(operator, test_id=tid).status_code == 201
    assert _page(c).startswith(
        f"wants to add library node pair. Registry: pairs[plain][v1]. Test #{tid} passed: 2/2 outputs as expected. "
        "New family pairs: Makes pairs. Effect: read. ")


def test_row_carries_the_test_record(c, operator):
    tid = _passed(c)
    pid = _node(operator, test_id=tid).json()["id"]
    row = c.get(f"/api/proposals/{pid}").json()
    assert row["body"]["test_id"] == tid
    assert row["test"] == {
        "id": tid, "status": "passed", "inputs": {}, "expected": {"a": {"present": True}, "b": {"present": True}},
        "checks": [{"output": n, "expected": {"present": True}, "actual": "x", "ok": True, "note": ""} for n in "ab"],
        "outputs": {"a": "x", "b": "x"}, "reached": [], "granted": None, "log": "", "cost": 0.0,
    }
    assert [r["test"]["id"] for r in c.get("/api/proposals").json()] == [tid]
    # the proposal keeps its test from the prune; a test gone anyway shows as missing
    c.portal.call(_store(c).test_prune, 10 ** 12, set())
    assert c.get(f"/api/proposals/{pid}").json()["test"] == {"id": tid, "status": "missing"}



def test_a_row_stored_before_tests_shows_no_test(c):
    body = {"case": _CASE, "spec": _SPEC, **_PAIR}  # no test_id: proposed before proposals carried one
    pid = c.portal.call(_store(c).proposal_add, "flow", "node", body, None)
    row = c.get(f"/api/proposals/{pid}").json()
    assert row["test"] is None and row["registry_name"] == "pairs[plain][v1]"


# ---- sites proposals ----

def _sites(operator, service, sites, reason="the API moved to api.example.org"):
    return operator.post("/api/workflows/flow/proposals",
                         json={"kind": "sites", "service": service, "sites": sites, "reason": reason})


_SEARCH = {"title": "Search", "charge": "unit", "unit": "query", "price": 0.01, "key": "SEARCH_KEY",
           "sites": ["api.example.com"]}


def test_sites_proposal_applies_the_list(c, operator):
    services = c.app.state.service_store
    services.put_service("search", _SEARCH, "shared", create=True)
    r = _sites(operator, "search", ["api.example.org", "*.example.net"])
    assert r.status_code == 201, r.text
    assert _page(c) == ("flow: wants the sites of search to be: api.example.org, *.example.net "
                        "(was: api.example.com). Why: the API moved to api.example.org")
    catalog = c.app.state.proposals.services
    assert catalog.find("search").sites == ["api.example.com"]  # nothing changes before the owner decides
    assert c.post(f"/api/proposals/{r.json()['id']}/approve").status_code == 200
    found = catalog.find("search")
    assert found.sites == ["api.example.org", "*.example.net"]
    assert {k: getattr(found, k) for k in _SEARCH if k != "sites"} == {k: v for k, v in _SEARCH.items() if k != "sites"}
    assert catalog.source("search") == "shared"  # written in the file it lives in
    assert c.get(f"/api/proposals/{r.json()['id']}").json()["status"] == "approved"
    # an empty list reads as none, on either side
    emptied = _sites(operator, "search", [])
    assert emptied.status_code == 201
    assert c.post(f"/api/proposals/{emptied.json()['id']}/approve").status_code == 200
    assert catalog.find("search").sites == []
    assert _sites(operator, "search", ["api.example.com"]).status_code == 201
    assert "to be: api.example.com (was: none). Why: " in _page(c)


def test_a_long_why_is_cut_never_a_site(c, operator):
    from app.library.proposals import PAGE_RESERVE
    from app.operator.escalation import MAX_TEXT
    c.app.state.service_store.put_service("search", _SEARCH, "local", create=True)
    sites = [f"{'s' * 63}.{'t' * 63}.example{n:02}.com" for n in range(20)]
    assert _sites(operator, "search", sites, reason="r" * 2000).status_code == 201
    page = _page(c)
    assert page.startswith(f"flow: wants the sites of search to be: {', '.join(sites)} "
                           "(was: api.example.com). Why: rrr")
    assert page.endswith("…") and len("[flow] " + page) + PAGE_RESERVE <= MAX_TEXT


def test_sites_proposal_for_an_unknown_service_is_refused(c, operator):
    r = _sites(operator, "nope", ["api.example.com"])
    assert r.status_code == 422 and r.json()["detail"] == "unknown service nope"
    c.app.state.service_store.put_service("search", _SEARCH, "local", create=True)
    for bad in (["https://api.example.com"], ["*"], ["a.example.com", "a.example.com"]):
        assert _sites(operator, "search", bad).status_code == 422, bad
    assert _sites(operator, "search", ["a.example.com"], reason=" ").status_code == 422
    long = [f"{'s' * 60}.{'t' * 60}.{'u' * 60}.example{n:02}.com" for n in range(20)]
    r = _sites(operator, "search", long)
    assert r.status_code == 422 and r.json()["detail"] == "too many sites to show on one page"
    assert c.get("/api/proposals").json() == []


def test_a_passing_test_with_this_machines_ports_lets_that_exact_spec_be_proposed(c, operator, monkeypatch):
    import app.library.node as node_mod

    async def fake_run_python(code, inputs, outputs, timeout_s, **kw):
        assert kw["network"] is True and kw["host_ports"] == [11434] and "hosts" not in kw
        return {"a": "x", "b": "y"}

    monkeypatch.setattr(node_mod, "run_python", fake_run_python)
    spec = {**_SPEC, "network": True, "host_ports": [11434]}
    r = operator.post("/api/workflows/flow/tests",
                      json={"target": {"spec": spec}, "inputs": {}, "expected": {"a": {"equals": "x"}}})
    assert r.status_code == 201 and r.json()["status"] == "waiting", r.text
    tid = r.json()["id"]
    assert "This machine's ports: 11434. " in _page_of(c, "test")
    assert c.post(f"/api/tests/{tid}/approve").status_code == 200
    c.portal.call(c.app.state.tester.settle)
    row = c.get(f"/api/tests/{tid}").json()
    assert row["status"] == "passed" and row["granted"] == {"lan": False, "host_ports": [11434]}
    r = operator.post("/api/workflows/flow/proposals",
                      json={"kind": "node", "case": _CASE, "spec": spec, **_PAIR, "test_id": tid})
    assert r.status_code == 201, r.text
    test = c.get(f"/api/proposals/{r.json()['id']}").json()["test"]
    assert test["granted"] == {"lan": False, "host_ports": [11434]} and test["reached"] is None


def _page_of(client, kind):
    [page] = client.portal.call(_store(client).esc_open, "flow", kind)
    return page["text"]
