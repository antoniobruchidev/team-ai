def test_no_route_returns_a_value(client):
    assert client.put("/api/secrets/GH_TOKEN", json={"value": "s3cr3t-value"}).status_code == 204
    r = client.get("/api/secrets")
    assert r.status_code == 200
    body = r.json()
    assert body["secrets"] == [{"name": "GH_TOKEN", "set": True}]
    assert "s3cr3t-value" not in r.text
    assert isinstance(body["exposed"], bool)


def test_delete_removes_the_secret(client):
    client.put("/api/secrets/GH_TOKEN", json={"value": "s3cr3t-value"})
    assert client.delete("/api/secrets/GH_TOKEN").status_code == 204
    assert client.get("/api/secrets").json()["secrets"] == []


def test_operator_cannot_list_or_set_secrets(client, operator):
    assert operator.get("/api/secrets").status_code == 403
    assert operator.put("/api/secrets/GH_TOKEN", json={"value": "xxxxxxxx"}).status_code == 403
    assert operator.delete("/api/secrets/GH_TOKEN").status_code == 403
    assert client.get("/api/secrets").json()["secrets"] == []


def test_bad_secret_name_is_422(client):
    assert client.put("/api/secrets/lower", json={"value": "xxxxxxxx"}).status_code == 422
    assert client.put("/api/secrets/1ABC", json={"value": "xxxxxxxx"}).status_code == 422
