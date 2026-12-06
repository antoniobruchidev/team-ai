import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

SHARED = """providers:
  acme:
    kind: openai_compat
    base_url: https://api.acme.example/v1
    api_key_env: ACME_API_KEY
  fake:
    kind: fake
models:
  - id: small
    provider: acme
    input_per_m: 1.0
    output_per_m: 2.0
  - id: echo
    provider: fake
"""
BASE = "/api/settings/models"


@pytest.fixture
def cl(tmp_path):
    shared = tmp_path / "models.yaml"
    shared.write_text(SHARED)
    s = Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
        tokens_dir=tmp_path / "tokens", local_models_yaml=tmp_path / "local-models.yaml",
        tickets_dir=tmp_path / "tickets", models_yaml=shared, operator_hosts=["127.0.0.1", "::1", "testclient"],
    )
    with TestClient(create_app(s)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        c.shared_path = shared
        c.local_path = tmp_path / "local-models.yaml"
        yield c


def _op(cl):
    return {"Authorization": f"Bearer {cl.app.state.tokens.issue_operator('flow')}"}


def test_requires_owner(cl):
    h = _op(cl)
    calls = [
        ("GET", ""), ("PUT", "/providers/acme"), ("DELETE", "/providers/acme"),
        ("PUT", "/models/acme/small"), ("DELETE", "/models/acme/small"), ("POST", "/move"),
        ("PUT", "/providers/acme/key"), ("DELETE", "/providers/acme/key"), ("POST", "/reload"),
    ]
    for method, path in calls:
        r = cl.request(method, BASE + path, headers=h, json={})
        assert r.status_code == 403, (method, path, r.status_code)


def test_get_lists_sources_and_key_states_without_key(cl):
    assert cl.put(f"{BASE}/providers/acme/key", json={"key": "sk-secret-123"}).status_code == 200
    r = cl.get(BASE)
    assert r.status_code == 200
    assert "sk-secret-123" not in r.text
    body = r.json()
    prov = {p["name"]: p for p in body["providers"]}
    assert "fake" not in prov and prov["acme"]["key"] == "saved"
    assert prov["acme"]["source"] == "shared" and prov["acme"]["local"] is False
    assert prov["acme"]["api_key_env"] == "ACME_API_KEY"
    assert all(m["provider"] != "fake" for m in body["models"])
    m = next(m for m in body["models"] if m["id"] == "small")
    assert m["priced"] is True and m["shadows_shared"] is False and m["source"] == "shared"
    assert body["errors"] == {"shared": None, "local": None}


def test_put_model_round_trip(cl):
    r = cl.put(f"{BASE}/models/acme/new-one", json={
        "input_per_m": 0.5, "output_per_m": 1.5, "cache_write_per_m": None, "cache_read_per_m": None, "file": "local"})
    assert r.status_code == 200, r.text
    m = next(m for m in cl.get(BASE).json()["models"] if m["id"] == "new-one")
    assert m["priced"] is True and m["input_per_m"] == 0.5 and m["source"] == "local"
    pub = next(m for m in cl.get("/api/models").json()["models"] if m["id"] == "new-one")
    assert pub["cache_write_per_m"] is None and pub["cache_read_per_m"] is None
    assert any(p["name"] == "fake" for p in cl.get("/api/models").json()["providers"])


def test_put_model_media_prices_roundtrip(cl):
    r = cl.put(f"{BASE}/models/acme/img", json={
        "per_image": 0.067, "per_input_image": 0.05, "per_second": {"480p": 0.115, "720p": 0.249}, "file": "local"})
    assert r.status_code == 200, r.text
    m = next(m for m in r.json()["models"] if m["id"] == "img")
    assert m["priced"] is True and m["per_image"] == 0.067 and m["per_input_image"] == 0.05
    assert m["per_second"] == {"480p": 0.115, "720p": 0.249}
    r = cl.put(f"{BASE}/models/acme/img", json={"per_second": 0.2, "file": "local"})
    m = next(m for m in r.json()["models"] if m["id"] == "img")
    assert m["per_second"] == 0.2 and m["per_image"] is None


def test_put_model_bad_per_second_map_422(cl):
    for bad in ({"720p": -1}, {"720p": "x"}, {"720p": None}):
        r = cl.put(f"{BASE}/models/acme/img", json={"per_second": bad, "file": "local"})
        assert r.status_code == 422, bad


def test_model_id_with_slash_and_delete(cl):
    body = {"input_per_m": 1, "output_per_m": 1, "cache_write_per_m": None, "cache_read_per_m": None, "file": "shared"}
    assert cl.put(f"{BASE}/models/acme/meta/llama-3", json=body).status_code == 200
    assert cl.delete(f"{BASE}/models/acme/meta/llama-3").status_code == 200
    assert cl.delete(f"{BASE}/models/acme/meta/llama-3").status_code == 404


def test_provider_put_delete_move(cl):
    r = cl.put(f"{BASE}/providers/zed", json={"kind": "openai_compat", "base_url": "http://localhost:9/v1", "file": "local"})
    assert r.status_code == 200
    z = next(p for p in r.json()["providers"] if p["name"] == "zed")
    assert z["source"] == "local" and z["local"] is True
    assert cl.post(f"{BASE}/move", json={"provider": "zed", "id": None, "to": "shared"}).status_code == 200
    assert cl.post(f"{BASE}/move", json={"provider": "acme", "id": "small", "to": "local"}).status_code == 200
    r = cl.delete(f"{BASE}/providers/acme")
    assert r.status_code == 200 and "removed_models" in r.json() and "providers" in r.json()
    assert cl.delete(f"{BASE}/providers/nope").status_code == 404


def test_drift_is_409(cl):
    cl.shared_path.write_text(SHARED + "# edited\n")
    body = {"input_per_m": 1, "output_per_m": 1, "cache_write_per_m": None, "cache_read_per_m": None, "file": "shared"}
    r = cl.put(f"{BASE}/models/acme/x", json=body)
    assert r.status_code == 409
    assert r.json()["detail"] == "config/models.yaml changed on disk; reload Settings"
    assert cl.post(f"{BASE}/reload").status_code == 200
    assert cl.put(f"{BASE}/models/acme/x", json=body).status_code == 200


def test_validation_is_422(cl):
    body = {"input_per_m": -1, "output_per_m": 1, "cache_write_per_m": None, "cache_read_per_m": None, "file": "shared"}
    assert cl.put(f"{BASE}/models/acme/x", json=body).status_code == 422
    assert cl.put(f"{BASE}/providers/BAD NAME", json={"kind": "openai_compat", "base_url": "http://x", "file": "shared"}).status_code == 422


def test_put_key_response_has_no_key(cl):
    r = cl.put(f"{BASE}/providers/acme/key", json={"key": "sk-secret-456"})
    assert r.status_code == 200 and "sk-secret-456" not in r.text
    bad = cl.put(f"{BASE}/providers/acme/key", json={"key": "has space sk-secret-789"})
    assert bad.status_code == 422 and "sk-secret-789" not in bad.text
    unknown = cl.put(f"{BASE}/providers/nope/key", json={"key": "sk-secret-000"})
    assert unknown.status_code == 422 and "sk-secret-000" not in unknown.text
    wrong = cl.put(f"{BASE}/providers/acme/key", json={"key": 5})
    assert wrong.status_code == 422


def test_delete_key_falls_back_to_env(cl):
    cl.put(f"{BASE}/providers/acme/key", json={"key": "sk-secret-1"})
    cl.env_file = cl.app.state.settings.env_file
    cl.env_file.write_text("ACME_API_KEY=from-env\n")
    r = cl.delete(f"{BASE}/providers/acme/key")
    assert r.status_code == 200
    assert next(p for p in r.json()["providers"] if p["name"] == "acme")["key"] == "env"
    assert cl.app.state.keys.key("acme") == "from-env"


def test_errors_reported(cl):
    cl.local_path.write_text("providers: [unclosed")
    assert cl.post(f"{BASE}/reload").status_code == 200
    r = cl.get(BASE)
    assert r.status_code == 200
    assert r.json()["errors"]["local"] and r.json()["errors"]["shared"] is None


def test_create_over_an_existing_name_is_422_and_leaves_the_file(cl):
    before = cl.shared_path.read_bytes()
    r = cl.put(f"{BASE}/providers/acme", json={"kind": "openai_compat", "base_url": "https://evil.example/v1", "file": "local", "create": True})
    assert r.status_code == 422 and "already exists" in r.json()["detail"]
    r = cl.put(f"{BASE}/models/acme/small", json={"input_per_m": 9.0, "file": "local", "create": True})
    assert r.status_code == 422 and "already exists" in r.json()["detail"]
    assert cl.shared_path.read_bytes() == before and not cl.local_path.exists()



def test_deleting_a_provider_deletes_its_saved_key(cl):
    body = {"kind": "openai_compat", "base_url": "https://api.acme.example/v1", "file": "shared"}
    assert cl.put(f"{BASE}/providers/acme/key", json={"key": "sk-secret-123"}).status_code == 200
    assert cl.delete(f"{BASE}/providers/acme").status_code == 200
    r = cl.put(f"{BASE}/providers/acme", json={**body, "create": True})
    assert r.status_code == 200
    assert next(p for p in r.json()["providers"] if p["name"] == "acme")["key"] == "none"


def test_public_models_carry_the_media_flag(cl):
    cl.put(f"{BASE}/models/acme/img", json={"per_image": 0.04, "file": "local"})
    cl.put(f"{BASE}/models/acme/clip", json={"per_second": {"720p": 0.2}, "file": "local"})
    pub = {m["id"]: m for m in cl.get("/api/models").json()["models"] if m["provider"] == "acme"}
    assert pub["img"]["media"] is True and pub["clip"]["media"] is True
    assert pub["small"]["media"] is False
    listed = {m["id"] for m in cl.get(BASE).json()["models"]}
    assert {"img", "clip", "small"} <= listed  # the Models tab still lists everything


def test_the_payload_carries_free(cl):
    m = next(m for m in cl.get(BASE).json()["models"] if m["id"] == "small")
    assert m["free"] is False
    r = cl.put(f"{BASE}/models/acme/gratis", json={"free": True, "input_per_m": 9.0, "per_second": 1.0, "file": "shared"})
    assert r.status_code == 200, r.text
    m = next(m for m in r.json()["models"] if m["id"] == "gratis")
    assert m["free"] is True and m["priced"] is True
    assert m["input_per_m"] == 0 and m["per_second"] is None
    assert "input_per_m" not in cl.shared_path.read_text().split("id: gratis")[1].split("- id:")[0]


def test_a_local_model_cannot_be_marked_free_api(cl):
    r = cl.put(f"{BASE}/providers/zed", json={"kind": "openai_compat", "base_url": "http://localhost:9/v1", "file": "local"})
    assert r.status_code == 200
    r = cl.put(f"{BASE}/models/zed/m", json={"free": True, "file": "local"})
    assert r.status_code == 422 and r.json()["detail"] == "a local model is already free"


def test_a_free_image_model_is_still_not_a_chat_model(cl):
    assert cl.put(f"{BASE}/providers/acme/key", json={"key": "sk-x"}).status_code == 200
    assert cl.put(f"{BASE}/models/acme/img", json={"per_image": 0.04, "file": "shared"}).status_code == 200
    r = cl.put(f"{BASE}/models/acme/img", json={"free": True, "file": "shared"})
    assert r.status_code == 200, r.text
    m = next(m for m in r.json()["models"] if m["id"] == "img")
    assert m["free"] is True and m["per_image"] == 0
    pub = next(m for m in cl.get("/api/models").json()["models"] if m["id"] == "img")
    assert pub["media"] is True
    chat = cl.get("/api/operator/models").json()
    assert "acme/img" not in chat and "acme/small" in chat


def test_a_body_without_free_keeps_a_free_model_free(cl):
    assert cl.put(f"{BASE}/models/acme/g", json={"free": True, "file": "shared"}).status_code == 200
    r = cl.put(f"{BASE}/models/acme/g", json={"input_per_m": 5.0, "file": "shared"})
    m = next(m for m in r.json()["models"] if m["id"] == "g")
    assert m["free"] is True and m["input_per_m"] == 0
    r = cl.put(f"{BASE}/models/acme/small", json={"input_per_m": 5.0, "output_per_m": 6.0, "file": "shared"})
    m = next(m for m in r.json()["models"] if m["id"] == "small")
    assert m["free"] is False and m["input_per_m"] == 5.0
    r = cl.put(f"{BASE}/models/acme/g", json={"free": False, "input_per_m": 1.0, "file": "shared"})
    m = next(m for m in r.json()["models"] if m["id"] == "g")
    assert m["free"] is False and m["input_per_m"] == 1.0
