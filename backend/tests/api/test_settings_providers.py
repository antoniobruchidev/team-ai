import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

GPU = "NVIDIA GeForce RTX 4090"
SHARED = f"""providers:
  acme:
    title: Acme
    key: ACME_KEY
  runpod:
    title: RunPod
    kind: runpod
    key: RUNPOD_API_KEY
services:
  acme-ocr: {{charge: unit, unit: page, price: 1, provider: acme}}
  runpod-4090: {{charge: hour, price: 0.69, provider: runpod, gpu: {{type: {GPU}, count: 1}}}}
  own: {{charge: hour, key: OWN_KEY}}
"""
BASE = "/api/settings/services"
PROV = f"{BASE}/providers"


@pytest.fixture
def cl(tmp_path):
    shared = tmp_path / "ext.yaml"
    shared.write_text(SHARED)
    s = Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
        tokens_dir=tmp_path / "tokens", local_models_yaml=tmp_path / "local-models.yaml",
        tickets_dir=tmp_path / "tickets", services_yaml=shared, local_services_yaml=tmp_path / "local-ext.yaml",
        operator_hosts=["127.0.0.1", "::1", "testclient"],
    )
    with TestClient(create_app(s)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        c.shared_path = shared
        yield c


def _prov(body, id):
    return next(p for p in body["providers"] if p["id"] == id)


def test_get_lists_providers_with_key_state(cl):
    cl.app.state.secrets.set("ACME_KEY", "sk-acme-111")
    r = cl.get(BASE)
    assert r.status_code == 200 and "sk-acme-111" not in r.text
    body = r.json()
    assert set(body) == {"providers", "services", "local_services", "errors"} and body["errors"] == []
    acme = _prov(body, "acme")
    assert acme == {"id": "acme", "title": "Acme", "kind": "plain", "key": "ACME_KEY",
                    "source": "shared", "key_state": "set"}
    assert _prov(body, "runpod")["key_state"] == "none"
    svc = {s["id"]: s for s in body["services"]}
    assert svc["runpod-4090"]["provider"] == "runpod"
    assert svc["runpod-4090"]["gpu"] == {"type": GPU, "count": 1}
    assert svc["acme-ocr"]["key_state"] == "not_needed"  # its key is on the provider


def test_non_owner_403(cl):
    h = {"Authorization": f"Bearer {cl.app.state.tokens.issue_operator('flow')}"}
    calls = [("PUT", "/acme"), ("DELETE", "/acme"), ("PUT", "/acme/key"), ("DELETE", "/acme/key"), ("POST", "/move")]
    for method, path in calls:
        r = cl.request(method, PROV + path, headers=h, json={"value": "sk-op-222"})
        assert r.status_code == 403, (method, path, r.status_code)
    assert "ACME_KEY" not in cl.app.state.secrets.names()


def test_put_provider_create_update_and_invalid(cl):
    r = cl.put(f"{PROV}/home", json={"title": "Home", "key": "HOME_KEY", "file": "local", "create": True})
    assert r.status_code == 200, r.text
    assert _prov(r.json(), "home")["source"] == "local"
    r = cl.put(f"{PROV}/home", json={"title": "Home 2", "key": "HOME_KEY"})
    assert r.status_code == 200 and _prov(r.json(), "home")["title"] == "Home 2"
    assert cl.put(f"{PROV}/home", json={"key": "HOME_KEY", "create": True}).status_code == 422
    assert cl.put(f"{PROV}/BAD ID", json={"key": "X_KEY"}).status_code == 422
    assert cl.put(f"{PROV}/x", json={"kind": "aws"}).status_code == 422
    assert cl.put(f"{PROV}/acme", json={"kind": "runpod", "key": "ACME_KEY"}).status_code == 422


def test_put_service_under_provider(cl):
    r = cl.put(f"{BASE}/services/runpod-h100", json={
        "charge": "hour", "price": 2.5, "provider": "runpod", "gpu": {"type": "NVIDIA H100 80GB HBM3", "count": 8},
    })
    assert r.status_code == 200, r.text
    assert cl.put(f"{BASE}/services/bad", json={"charge": "hour", "provider": "runpod"}).status_code == 422
    assert cl.put(f"{BASE}/services/bad", json={"charge": "hour", "provider": "nobody"}).status_code == 422


def test_provider_drift_409(cl):
    edited = SHARED + "# edited\n"
    cl.shared_path.write_text(edited)
    r = cl.put(f"{PROV}/acme", json={"key": "ACME_KEY", "file": "shared"})
    assert r.status_code == 409 and "changed on disk; reload Settings" in r.json()["detail"]
    assert cl.post(f"{PROV}/move", json={"id": "acme", "to": "local"}).status_code == 409
    assert cl.shared_path.read_text() == edited


def test_delete_provider(cl):
    r = cl.delete(f"{PROV}/acme")
    assert r.status_code == 422 and r.json()["detail"] == "acme still has services: acme-ocr"
    cl.app.state.secrets.set("ACME_KEY", "v")
    cl.delete(f"{BASE}/services/acme-ocr")
    r = cl.delete(f"{PROV}/acme", params={"forget_key": True})
    assert r.status_code == 200 and all(p["id"] != "acme" for p in r.json()["providers"])
    assert "ACME_KEY" not in cl.app.state.secrets.names()
    assert cl.delete(f"{PROV}/acme").status_code == 404


def test_move_provider(cl):
    r = cl.post(f"{PROV}/move", json={"id": "acme", "to": "local"})
    assert r.status_code == 200 and _prov(r.json(), "acme")["source"] == "local"
    assert cl.post(f"{PROV}/move", json={"id": "nope", "to": "local"}).status_code == 422


def test_provider_key_put_never_echoed(cl):
    r = cl.put(f"{PROV}/runpod/key", json={"value": "rp-secret-456"})
    assert r.status_code == 200 and "rp-secret-456" not in r.text
    assert cl.app.state.secrets.get_many(["RUNPOD_API_KEY"]) == {"RUNPOD_API_KEY": "rp-secret-456"}
    assert _prov(r.json(), "runpod")["key_state"] == "set"
    for bad in ({"value": 5}, {"other": "rp-secret-789"}, ["rp-secret-789"]):
        r = cl.put(f"{PROV}/runpod/key", json=bad)
        assert r.status_code == 422 and "rp-secret-789" not in r.text
    r = cl.put(f"{PROV}/runpod/key", content="rp-secret-789 not json")
    assert r.status_code == 422 and "rp-secret-789" not in r.text
    assert cl.app.state.secrets.get_many(["RUNPOD_API_KEY"]) == {"RUNPOD_API_KEY": "rp-secret-456"}
    assert cl.put(f"{PROV}/nope/key", json={"value": "rp-secret-789"}).status_code == 404
    assert "rp-secret" not in cl.get(BASE).text


def test_provider_key_delete(cl):
    cl.app.state.secrets.set("RUNPOD_API_KEY", "v")
    r = cl.delete(f"{PROV}/runpod/key")
    assert r.status_code == 200 and "RUNPOD_API_KEY" not in cl.app.state.secrets.names()
    assert _prov(r.json(), "runpod")["key_state"] == "none"


def test_service_key_route_refers_to_provider(cl):
    r = cl.put(f"{BASE}/services/acme-ocr/key", json={"value": "sk-x-333"})
    assert r.status_code == 422 and "sk-x-333" not in r.text and "provider acme" in r.json()["detail"]


def test_forget_service_key_kept_while_a_provider_names_it(cl):
    cl.put(f"{BASE}/services/own", json={"charge": "hour", "key": "ACME_KEY"})
    cl.app.state.secrets.set("ACME_KEY", "v")
    r = cl.delete(f"{BASE}/services/own", params={"forget_key": True})
    assert r.status_code == 200 and "ACME_KEY" in cl.app.state.secrets.names()
