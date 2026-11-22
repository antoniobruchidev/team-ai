import json
import stat

BASE = "/api/destinations"
URL = "https://hooks.example.com/in"


def _op(client):
    return {"Authorization": f"Bearer {client.app.state.tokens.issue_operator('flow')}"}


def _file(client):
    return client.app.state.settings.tokens_dir / "destinations.json"


def test_put_list_get_delete(client):
    r = client.put(f"{BASE}/crm", json={"url": URL, "secret": "s3cret"})
    assert r.status_code == 200 and r.json() == {"name": "crm", "url": URL}
    assert client.get(BASE).json() == {"destinations": [{"name": "crm", "url": URL}]}
    assert client.app.state.destinations.get("crm") == {"url": URL, "secret": "s3cret"}
    assert client.delete(f"{BASE}/crm").status_code == 200
    assert client.get(BASE).json() == {"destinations": []}
    assert client.app.state.destinations.get("crm") is None


def test_secret_never_in_get(client):
    client.put(f"{BASE}/crm", json={"url": URL, "secret": "s3cret"})
    assert "s3cret" not in client.get(BASE).text


def test_operator_gets_403_on_all_routes(client):
    h = _op(client)
    assert client.get(BASE, headers=h).status_code == 403
    assert client.put(f"{BASE}/crm", json={"url": URL, "secret": "x"}, headers=h).status_code == 403
    assert client.delete(f"{BASE}/crm", headers=h).status_code == 403


def test_bad_url_is_422(client):
    for bad in ("ftp://x.example.com", "example.com/in", "https://x.example.com/" + "a" * 2000,
                "http://", "https:///x", "file:///etc/passwd", "javascript:alert(1)"):
        r = client.put(f"{BASE}/crm", json={"url": bad, "secret": "x"})
        assert r.status_code == 422 and r.json()["detail"] == "a destination is an http(s) address"


def test_new_destination_needs_a_secret(client):
    r = client.put(f"{BASE}/crm", json={"url": URL})
    assert r.status_code == 422 and r.json()["detail"] == "a new destination needs its secret"
    assert client.get(BASE).json() == {"destinations": []}


def test_bad_name_is_422(client):
    assert client.put(f"{BASE}/Bad_Name", json={"url": URL, "secret": "x"}).status_code == 422


def test_update_without_secret_keeps_the_old_one(client):
    client.put(f"{BASE}/crm", json={"url": URL, "secret": "s3cret"})
    r = client.put(f"{BASE}/crm", json={"url": "https://other.example.com/in"})
    assert r.status_code == 200
    assert client.app.state.destinations.get("crm") == {"url": "https://other.example.com/in", "secret": "s3cret"}


def test_update_with_secret_replaces_it(client):
    client.put(f"{BASE}/crm", json={"url": URL, "secret": "old"})
    client.put(f"{BASE}/crm", json={"url": URL, "secret": "new"})
    assert json.loads(_file(client).read_text())["crm"]["secret"] == "new"


def test_file_mode_is_600(client):
    client.put(f"{BASE}/crm", json={"url": URL, "secret": "s3cret"})
    assert stat.S_IMODE(_file(client).stat().st_mode) == 0o600


def test_uppercase_scheme_is_accepted(client):
    assert client.put(f"{BASE}/crm", json={"url": "HTTPS://example.com/x", "secret": "x"}).status_code == 200


def test_malformed_put_never_echoes_the_secret(client):
    for body in ({"secret": "s3cret-xyz"}, {"url": 5, "secret": "s3cret-xyz"}, {"url": URL, "secret": 5},
                 ["s3cret-xyz"]):
        r = client.put(f"{BASE}/crm", json=body)
        assert r.status_code == 422 and "s3cret-xyz" not in r.text
    r = client.put(f"{BASE}/crm", content=b'{"secret": "s3cret-xyz"', headers={"Content-Type": "application/json"})
    assert r.status_code == 422 and "s3cret-xyz" not in r.text
    assert not _file(client).exists()


def test_secret_must_be_non_empty_text(client):
    for bad in ("", 5, ["x"]):
        r = client.put(f"{BASE}/crm", json={"url": URL, "secret": bad})
        assert r.status_code == 422 and r.json()["detail"] == "a secret is text"


def test_name_with_trailing_newline_is_refused(client):
    assert client.put(f"{BASE}/crm%0A", json={"url": URL, "secret": "x"}).status_code == 422
    assert not _file(client).exists()


def test_box_and_step_tokens_get_403(client):
    for path in ("b1", "agent-step.b1"):
        h = {"Authorization": f"Bearer {client.app.state.tokens.issue_box('flow', path)}"}
        assert client.get(BASE, headers=h).status_code == 403
        assert client.put(f"{BASE}/crm", json={"url": URL, "secret": "x"}, headers=h).status_code == 403
        assert client.delete(f"{BASE}/crm", headers=h).status_code == 403


def test_a_refused_put_leaves_the_file_unchanged(client):
    client.put(f"{BASE}/crm", json={"url": URL, "secret": "s3cret"})
    before = _file(client).read_text()
    for body in ({"url": "ftp://x"}, {"url": URL, "secret": ""}, {"secret": "y"}):
        assert client.put(f"{BASE}/crm", json=body).status_code == 422
    assert client.put(f"{BASE}/new", json={"url": URL}).status_code == 422
    assert _file(client).read_text() == before
