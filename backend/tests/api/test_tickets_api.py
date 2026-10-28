import json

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


def test_no_delete_route_for_the_owner(client):
    assert client.delete("/api/tickets/1").status_code == 405


def _filed(client, operator):
    save(client, "Flow", [], [])
    assert operator.post("/api/workflows/flow/tickets", json=T).status_code == 201


R = {"title": "Better", "body": "better body"}


def test_owner_edits_an_open_ticket(client, operator):
    _filed(client, operator)
    r = client.put("/api/tickets/1", json=R)
    assert r.status_code == 200 and r.json()["title"] == "Better"
    assert [v["author"] for v in r.json()["revisions"]] == ["operator", "owner"]
    assert operator.put("/api/tickets/1", json=R).status_code == 403
    assert operator.put("/api/tickets/1", json=R).json()["detail"] == "owner only"
    assert client.put("/api/tickets/9", json=R).status_code == 404
    assert client.put("/api/tickets/1", json={**R, "title": " "}).status_code == 422
    client.post("/api/tickets/1/return", json={"notes": "n"})
    assert client.put("/api/tickets/1", json=R).status_code == 409


def test_owner_returns_a_ticket(client, operator):
    _filed(client, operator)
    r = client.post("/api/tickets/1/return", json={"notes": "be specific"})
    assert r.status_code == 200 and r.json()["status"] == "returned"
    assert r.json()["returns"][0]["notes"] == "be specific"
    assert client.post("/api/tickets/1/return", json={"notes": "again"}).status_code == 409
    assert client.post("/api/tickets/1/return", json={"notes": " "}).status_code == 422
    assert operator.post("/api/tickets/1/return", json={"notes": "x"}).status_code == 403


def test_return_queues_a_ticket_wake(client, operator):
    import asyncio
    _filed(client, operator)
    client.post("/api/tickets/1/return", json={"notes": "be specific"})
    [row] = asyncio.run(client.app.state.run_store.wakes_open("flow"))
    assert row["port"] == "ticket" and row["run_id"] == ""
    assert json.loads(row["value_json"]) == {"id": 1, "event": "returned", "notes": "be specific"}


def test_return_with_blank_notes_is_422_and_queues_nothing(client, operator):
    import asyncio
    _filed(client, operator)
    assert client.post("/api/tickets/1/return", json={"notes": " "}).status_code == 422
    assert asyncio.run(client.app.state.run_store.wakes_open("flow")) == []


def test_owner_dismisses_a_ticket(client, operator):
    _filed(client, operator)
    assert operator.post("/api/tickets/1/dismiss", json={"reason": "no"}).status_code == 403
    assert client.post("/api/tickets/1/dismiss", json={"reason": " "}).status_code == 422
    r = client.post("/api/tickets/1/dismiss", json={"reason": "not a bug"})
    assert r.status_code == 200 and r.json()["status"] == "closed" and r.json()["dismissed"] == "not a bug"
    assert client.post("/api/tickets/1/dismiss", json={"reason": "again"}).status_code == 409


def test_operator_revises_a_returned_ticket(client, operator):
    _filed(client, operator)
    url = "/api/workflows/flow/tickets/1/revise"
    assert operator.post(url, json=R).status_code == 409  # still open
    client.post("/api/tickets/1/return", json={"notes": "n"})
    r = client.post(url, json=R)
    assert r.status_code == 403 and r.json()["detail"] == "operators revise tickets"
    r = operator.post(url, json=R)
    assert r.status_code == 200 and r.json()["status"] == "open" and r.json()["title"] == "Better"
    assert operator.post("/api/workflows/other/tickets/1/revise", json=R).status_code == 403


def test_revise_in_monitor_mode(client, operator):
    _filed(client, operator)
    client.post("/api/tickets/1/return", json={"notes": "n"})
    assert client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"}).status_code == 200
    assert operator.post("/api/workflows/flow/tickets/1/revise", json=R).status_code == 200


def test_operator_sees_revisions_and_returns(client, operator):
    _filed(client, operator)
    client.post("/api/tickets/1/return", json={"notes": "n"})
    got = operator.get("/api/tickets/1").json()
    assert len(got["revisions"]) == 1 and got["returns"][0]["notes"] == "n"
