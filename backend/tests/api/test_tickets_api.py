from runs_helpers import save

T = {"title": "Wrong line", "kind": "bug", "body": "b"}


def test_operator_files_and_reads_back(client, operator):
    save(client, "Flow", [], [])
    r = operator.post("/api/workflows/flow/tickets", json=T)
    assert r.status_code == 201 and r.json()["id"] == 1
    assert [t["id"] for t in operator.get("/api/tickets").json()] == [1]
    assert "body" not in operator.get("/api/tickets").json()[0]
    assert client.get("/api/tickets/1").json()["body"] == "b"


def test_filing_works_in_monitor_mode(client, operator):
    save(client, "Flow", [], [])
    assert client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"}).status_code == 200
    assert operator.post("/api/workflows/flow/tickets", json=T).status_code == 201


def test_owner_cannot_file(client):
    save(client, "Flow", [], [])
    r = client.post("/api/workflows/flow/tickets", json=T)
    assert r.status_code == 403 and r.json()["detail"] == "operators file tickets"


def test_operator_bound_to_its_workflow(client, operator):
    save(client, "Flow", [], [])
    assert operator.post("/api/workflows/other/tickets", json=T).status_code == 403
    import asyncio
    asyncio.run(client.app.state.tickets.file("other", "Theirs", "bug", "x", None))
    assert operator.get("/api/tickets").json() == []
    r = operator.get("/api/tickets/1")
    assert r.status_code == 403 and r.json()["detail"] == "operator token is bound to another workflow"
    assert [t["id"] for t in client.get("/api/tickets").json()] == [1]
    assert client.get("/api/tickets/1").status_code == 200
    assert client.get("/api/tickets/9").status_code == 404


def test_limits_map_to_409_and_422(client, operator):
    save(client, "Flow", [], [])
    url = "/api/workflows/flow/tickets"
    assert operator.post(url, json={**T, "kind": "nope"}).status_code == 422
    assert operator.post(url, json={**T, "title": " "}).status_code == 422
    assert operator.post(url, json={**T, "run_id": "a b"}).status_code == 422
    assert operator.post(url, json={**T, "run_id": "r" * 65}).status_code == 422
    assert operator.post(url, json={**T, "run_id": "run_1-a"}).status_code == 201
    for _ in range(19):
        assert operator.post(url, json=T).status_code == 201
    r = operator.post(url, json=T)
    assert r.status_code == 409 and "20 open" in r.json()["detail"]


def test_no_write_routes_for_the_owner(client):
    assert client.delete("/api/tickets/1").status_code == 405
    assert client.put("/api/tickets/1", json={}).status_code == 405
