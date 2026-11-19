import pytest

from app.library.tester import TestError

SPEC = {
    "name": "shout", "title": "Shout", "description": "upper-cases", "effect": "read",
    "inputs": [{"name": "text", "type": "text", "description": "in"}],
    "outputs": [{"name": "out", "type": "text"}],
    "code": "out = inputs['text'].upper()",
}
BODY = {"target": {"spec": SPEC}, "inputs": {"text": "hi"}, "expected": {"out": {"equals": "HI"}}}


class FakeTester:
    """Stands in for the engine: these tests cover the HTTP layer only."""

    def __init__(self):
        self.rows = {1: {"id": 1, "workflow_slug": "flow", "status": "waiting"},
                     2: {"id": 2, "workflow_slug": "other", "status": "waiting"}}
        self.submitted = []
        self.refuse = None
        self.decisions = []

    async def submit(self, slug, request):
        if self.refuse:
            raise TestError(self.refuse)
        self.submitted.append((slug, request))
        return {"id": 1, "status": "running"}

    async def get(self, id):
        if id not in self.rows:
            raise TestError(f"no test {id}")
        return dict(self.rows[id])

    async def decide(self, id, approved, via):
        row = self.rows[id]
        if row["status"] != "waiting":
            return False
        row["status"] = "running" if approved else "rejected"
        self.decisions.append((id, approved, via))
        return True


@pytest.fixture
def tester(client):
    client.app.state.tester = FakeTester()
    return client.app.state.tester


def test_operator_runs_a_test_for_its_workflow(client, operator, tester):
    r = operator.post("/api/workflows/flow/tests", json=BODY)
    assert r.status_code == 201
    assert r.json() == {"id": 1, "status": "running"}
    [(slug, req)] = tester.submitted
    assert slug == "flow" and req.target.spec.name == "shout"
    assert operator.post("/api/workflows/other/tests", json=BODY).status_code == 403
    assert operator.post("/api/workflows/flow/tests", json={**BODY, "target": {}}).status_code == 422


def test_operator_cannot_read_another_workflows_test(client, operator, tester):
    assert operator.get("/api/tests/1").json()["workflow_slug"] == "flow"
    assert operator.get("/api/tests/2").status_code == 403
    assert operator.get("/api/tests/99").status_code == 404


def test_operator_cannot_approve(client, operator, tester):
    assert operator.post("/api/tests/1/approve").status_code == 403
    assert operator.post("/api/tests/1/reject").status_code == 403
    assert tester.decisions == []
    assert client.post("/api/tests/1/approve").status_code == 200
    assert tester.decisions == [(1, True, "canvas")]


def test_refusal_is_a_400_with_the_reason(client, operator, tester):
    tester.refuse = "5 tests of flow are running or waiting already"
    r = operator.post("/api/workflows/flow/tests", json=BODY)
    assert r.status_code == 400
    assert r.json()["detail"] == "5 tests of flow are running or waiting already"


def test_approve_twice_is_a_409(client, tester):
    assert client.post("/api/tests/1/approve").status_code == 200
    r = client.post("/api/tests/1/approve")
    assert r.status_code == 409 and r.json()["detail"] == "the test is not waiting for you"
    assert client.post("/api/tests/1/reject").status_code == 409
    assert client.post("/api/tests/99/approve").status_code == 404


def test_list_is_the_workflows_recent_tests(client, operator):
    r = operator.get("/api/workflows/flow/tests")
    assert r.status_code == 200 and r.json() == []
    assert operator.get("/api/workflows/other/tests").status_code == 403


def _add(client, slug, status):
    return client.portal.call(client.app.state.run_store.test_add, slug, {"target": {}}, None, status)


def test_owner_lists_the_waiting_tests_of_every_workflow(client):
    a = _add(client, "flow", "waiting")
    b = _add(client, "other", "waiting")
    _add(client, "flow", "running")
    r = client.get("/api/tests?status=waiting")
    assert r.status_code == 200
    assert [(t["id"], t["workflow_slug"]) for t in r.json()] == [(b, "other"), (a, "flow")]


def test_operator_lists_only_its_own_waiting_tests(client, operator):
    a = _add(client, "flow", "waiting")
    _add(client, "other", "waiting")
    r = operator.get("/api/tests?status=waiting")
    assert r.status_code == 200
    assert [t["id"] for t in r.json()] == [a]


def test_only_waiting_can_be_listed_across_workflows(client):
    assert client.get("/api/tests?status=passed").status_code == 400
    assert client.get("/api/tests").status_code == 400


def test_each_waiting_test_says_where_it_reaches_a_local_service_directly(client, monkeypatch):
    a = _add(client, "flow", "waiting")
    seen = []

    def overlaps(body):
        seen.append(body)
        return ["port 6379 is Cache; this test reaches it directly, without its test settings."]

    monkeypatch.setattr(client.app.state.tester, "overlaps", overlaps)
    [row] = client.get("/api/tests?status=waiting").json()
    assert row["id"] == a and seen == [{"target": {}}]
    assert row["overlaps"] == ["port 6379 is Cache; this test reaches it directly, without its test settings."]


def test_each_waiting_test_lists_the_real_folders_it_reads(client, monkeypatch):
    a = _add(client, "flow", "waiting")
    seen = []
    reads = [{"port": "docs", "storage_id": "s1", "title": "Notes", "kind": "folder"}]

    def storage_reads(slug, body):
        seen.append((slug, body))
        return reads

    monkeypatch.setattr(client.app.state.tester, "storage_reads", storage_reads)
    [row] = client.get("/api/tests?status=waiting").json()
    assert row["id"] == a and seen == [("flow", {"target": {}})]
    assert row["storage_reads"] == reads


def test_a_test_request_carries_its_storage_to_the_tester(client, operator, tester):
    r = operator.post("/api/workflows/flow/tests", json={**BODY, "storage": {"docs": "s1"}})
    assert r.status_code == 201
    assert tester.submitted[-1][1].storage == {"docs": "s1"}


def test_a_waiting_test_whose_folders_cannot_be_resolved_never_breaks_the_list(client, monkeypatch):
    _add(client, "flow", "waiting")
    body = {**BODY, "storage": {"docs": "s1"}}
    b = client.portal.call(client.app.state.run_store.test_add, "flow", body, None, "waiting")

    def boom(*a, **k):
        raise OSError("disk on fire")

    monkeypatch.setattr(client.app.state.tester, "_resolve_storage", boom)
    r = client.get("/api/tests?status=waiting")
    assert r.status_code == 200
    row = next(t for t in r.json() if t["id"] == b)
    assert "disk on fire" in row["storage_reads"][0]["problem"]
