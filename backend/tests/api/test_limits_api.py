import pytest
from runs_helpers import save


@pytest.fixture
def flow(client):
    return save(client, "flow", [], [])


def test_limits_default_none(client, flow):
    r = client.get("/api/workflows/flow/limits")
    assert r.status_code == 200
    assert r.json() == {"budget_usd": None, "ceiling_usd": None, "paid_nodes": [], "unpriced": []}


def test_put_limits_roundtrip(client, flow):
    r = client.put("/api/workflows/flow/limits", json={"budget_usd": 20, "ceiling_usd": 40})
    assert r.status_code == 200
    assert r.json()["budget_usd"] == 20.0 and r.json()["ceiling_usd"] == 40.0
    got = client.get("/api/workflows/flow/limits").json()
    assert (got["budget_usd"], got["ceiling_usd"]) == (20.0, 40.0)
    client.put("/api/workflows/flow/limits", json={"budget_usd": None, "ceiling_usd": None})
    assert client.get("/api/workflows/flow/limits").json()["budget_usd"] is None


def test_ceiling_must_exceed_budget(client, flow):
    r = client.put("/api/workflows/flow/limits", json={"budget_usd": 20, "ceiling_usd": 20})
    assert r.status_code == 422
    assert r.json()["detail"] == "the ceiling must be higher than the budget"
    assert client.get("/api/workflows/flow/limits").json()["budget_usd"] is None


@pytest.mark.parametrize("body", [
    {"budget_usd": -1, "ceiling_usd": None},
    {"budget_usd": None, "ceiling_usd": -1},
    {"budget_usd": "nan", "ceiling_usd": None},
    {"budget_usd": None, "ceiling_usd": "inf"},
])
def test_negative_or_nan_refused(client, flow, body):
    assert client.put("/api/workflows/flow/limits", json=body).status_code == 422


def test_operator_cannot_put_limits(client, operator, flow):
    assert operator.put("/api/workflows/flow/limits", json={"budget_usd": 1, "ceiling_usd": 2}).status_code == 403
    assert operator.get("/api/workflows/flow/limits").status_code == 200


def test_operator_cannot_read_other_workflow_limits(client, operator, flow):
    save(client, "other", [], [])
    assert operator.get("/api/workflows/other/limits").status_code == 403


def test_unknown_workflow_is_404(client):
    assert client.get("/api/workflows/nope/limits").status_code == 404


def test_put_calls_limits_changed_when_present(client, flow):
    seen = []

    class Fake:
        async def limits_changed(self, slug):
            seen.append(slug)

    client.app.state.run_limits = Fake()
    client.put("/api/workflows/flow/limits", json={"budget_usd": 1, "ceiling_usd": 2})
    assert seen == ["flow"]


def test_paid_nodes_in_response(client):
    save(client, "pay", [{"id": "img", "type": "image_edit"}], [])
    assert client.get("/api/workflows/pay/limits").json()["paid_nodes"] == ["img"]


def test_paid_node_inside_a_box_is_in_the_response(client):
    save(client, "pay", [{"id": "img", "type": "image_edit"}, {"id": "t", "type": "text", "config": {"text": "hi"}}], [])
    box = client.post("/api/workflows/pay/group", json={"nodes": ["img", "t"]}).json()["box"]
    assert client.get("/api/workflows/pay/limits").json()["paid_nodes"] == [box]
