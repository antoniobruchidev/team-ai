import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

SHARED = """services:
  render:
    title: Render farm
    charge: hour
    price: 2.0
    key: RENDER_KEY
  clip:
    title: Clip API
    charge: unit
    unit: clip
    per: 10
    price: 1.5
    key: RENDER_KEY
  free:
    charge: hour
"""
BASE = "/api/settings/services"
HOUR = {"title": "T", "charge": "hour", "unit": None, "per": 1, "price": 1.0, "key": None}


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
        c.local_path = tmp_path / "local-ext.yaml"
        yield c


def test_get_lists_services_with_key_state(cl):
    cl.app.state.secrets.set("RENDER_KEY", "sk-abc-123")
    r = cl.get(BASE)
    assert r.status_code == 200 and "sk-abc-123" not in r.text
    body = r.json()
    by = {s["id"]: s for s in body["services"]}
    assert by["render"]["key_state"] == "set" and by["render"]["source"] == "shared"
    assert by["free"]["key_state"] == "not_needed"
    assert by["clip"]["per"] == 10 and by["clip"]["unit"] == "clip"
    cl.app.state.secrets.delete("RENDER_KEY")
    assert {s["id"]: s for s in cl.get(BASE).json()["services"]}["render"]["key_state"] == "none"
    assert body["errors"] == []


def test_non_owner_403(cl):
    h = {"Authorization": f"Bearer {cl.app.state.tokens.issue_operator('flow')}"}
    calls = [
        ("GET", ""), ("POST", "/reload"), ("PUT", "/services/render"), ("DELETE", "/services/render"),
        ("POST", "/move"), ("PUT", "/services/render/key"), ("DELETE", "/services/render/key"),
    ]
    for method, path in calls:
        r = cl.request(method, BASE + path, headers=h, json={})
        assert r.status_code == 403, (method, path, r.status_code)


def test_put_create_and_update(cl):
    r = cl.put(f"{BASE}/services/newone", json={**HOUR, "file": "local", "create": True})
    assert r.status_code == 200, r.text
    n = next(s for s in r.json()["services"] if s["id"] == "newone")
    assert n["source"] == "local" and n["price"] == 1.0
    r = cl.put(f"{BASE}/services/newone", json={**HOUR, "price": 3.0})
    assert r.status_code == 200
    assert next(s for s in r.json()["services"] if s["id"] == "newone")["price"] == 3.0


def test_put_service_drift_409(cl):
    edited = SHARED + "# edited\n"
    cl.shared_path.write_text(edited)
    r = cl.put(f"{BASE}/services/render", json={**HOUR, "file": "shared"})
    assert r.status_code == 409
    assert "changed on disk; reload Settings" in r.json()["detail"]
    assert cl.shared_path.read_text() == edited


def test_put_invalid_422(cl):
    assert cl.put(f"{BASE}/services/x", json={**HOUR, "price": -1}).status_code == 422
    assert cl.put(f"{BASE}/services/BAD ID", json=HOUR).status_code == 422
    assert cl.put(f"{BASE}/services/x", json={**HOUR, "charge": "unit"}).status_code == 422
    assert cl.put(f"{BASE}/services/x", json={**HOUR, "file": "nowhere"}).status_code == 422


def test_create_existing_422(cl):
    r = cl.put(f"{BASE}/services/render", json={**HOUR, "create": True})
    assert r.status_code == 422


def test_key_put_never_echoed(cl):
    r = cl.put(f"{BASE}/services/render/key", json={"value": "sk-secret-456"})
    assert r.status_code == 200 and "sk-secret-456" not in r.text
    assert cl.app.state.secrets.get_many(["RENDER_KEY"]) == {"RENDER_KEY": "sk-secret-456"}
    assert next(s for s in r.json()["services"] if s["id"] == "render")["key_state"] == "set"
    for bad in ({"value": 5}, {"other": "sk-secret-789"}, ["sk-secret-789"]):
        r = cl.put(f"{BASE}/services/render/key", json=bad)
        assert r.status_code == 422 and "sk-secret-789" not in r.text
    r = cl.put(f"{BASE}/services/render/key", content="sk-secret-789 not json")
    assert r.status_code == 422 and "sk-secret-789" not in r.text
    assert cl.app.state.secrets.get_many(["RENDER_KEY"]) == {"RENDER_KEY": "sk-secret-456"}


def test_key_put_without_key_name_422(cl):
    r = cl.put(f"{BASE}/services/free/key", json={"value": "sk-x"})
    assert r.status_code == 422 and "sk-x" not in r.text
    assert cl.put(f"{BASE}/services/nope/key", json={"value": "v"}).status_code == 404


def test_key_delete(cl):
    cl.app.state.secrets.set("RENDER_KEY", "v")
    r = cl.delete(f"{BASE}/services/render/key")
    assert r.status_code == 200 and cl.app.state.secrets.names() == set()


def test_delete_forget_key_only_if_unshared(cl):
    cl.app.state.secrets.set("RENDER_KEY", "v")
    r = cl.delete(f"{BASE}/services/render", params={"forget_key": True})
    assert r.status_code == 200 and "RENDER_KEY" in cl.app.state.secrets.names()  # clip still names it
    r = cl.delete(f"{BASE}/services/clip", params={"forget_key": True})
    assert r.status_code == 200 and "RENDER_KEY" not in cl.app.state.secrets.names()
    assert cl.delete(f"{BASE}/services/clip").status_code == 404


def test_delete_keeps_key_by_default(cl):
    cl.app.state.secrets.set("RENDER_KEY", "v")
    cl.delete(f"{BASE}/services/render")
    cl.delete(f"{BASE}/services/clip")
    assert "RENDER_KEY" in cl.app.state.secrets.names()


def test_move(cl):
    r = cl.post(f"{BASE}/move", json={"id": "render", "to": "local"})
    assert r.status_code == 200
    assert next(s for s in r.json()["services"] if s["id"] == "render")["source"] == "local"
    assert cl.post(f"{BASE}/move", json={"id": "nope", "to": "local"}).status_code == 422


def test_runpod_provider_with_a_live_pod_keeps_its_key(cl):
    prov = {"title": "RunPod", "kind": "runpod", "key": "RUNPOD_API_KEY", "file": "local"}
    assert cl.put(f"{BASE}/providers/runpod", json={**prov, "create": True}).status_code == 200
    cl.app.state.secrets.set("RUNPOD_API_KEY", "rpa_TESTKEY000")
    store = cl.app.state.run_store
    rec = cl.portal.call(store.pod_add, "r1", "flow", "n", 1, "runpod-gpu", "runpod", "running", 1.0)
    detail = "runpod has a pod running; stop it first"
    for r in (cl.delete(f"{BASE}/providers/runpod"), cl.delete(f"{BASE}/providers/runpod/key"),
              cl.put(f"{BASE}/providers/runpod", json={**prov, "key": "OTHER_KEY"})):
        assert r.status_code == 409 and r.json()["detail"] == detail
    assert cl.app.state.secrets.get_many(["RUNPOD_API_KEY"]) == {"RUNPOD_API_KEY": "rpa_TESTKEY000"}
    assert cl.app.state.service_catalog.providers["runpod"].key == "RUNPOD_API_KEY"
    assert cl.put(f"{BASE}/providers/runpod", json={**prov, "title": "Pods"}).status_code == 200  # same key
    for status in ("starting", "stopping"):
        cl.portal.call(lambda: store.pod_update(rec, status=status))
        assert cl.delete(f"{BASE}/providers/runpod/key").status_code == 409
    cl.portal.call(lambda: store.pod_update(rec, status="stopped"))
    assert cl.delete(f"{BASE}/providers/runpod/key").status_code == 200
    assert cl.delete(f"{BASE}/providers/runpod").status_code == 200


# ---- local services ----

NO_TEST_KEY = "redis has no test key: add one in Settings → Services, or mark it open"


def test_owner_adds_a_local_service_and_sees_it_not_ready_for_tests(cl):
    r = cl.put(f"{BASE}/local/redis", json={"address": "127.0.0.1:6379", "create": True})
    assert r.status_code == 200, r.text
    row = r.json()["local_services"][0]
    assert row["id"] == "redis" and row["where"] == "this machine"
    assert row["host"] == "127.0.0.1" and row["port"] == 6379
    assert row["test_problem"] == NO_TEST_KEY and row["run_problem"] is None
    assert row["key_state"] == "not_needed"


def test_setting_the_test_key_makes_it_ready(cl):
    body = {"address": "127.0.0.1:6379", "key": "REDIS_KEY", "test_key": "REDIS_TEST_KEY", "create": True}
    r = cl.put(f"{BASE}/local/redis", json=body)
    assert r.status_code == 200, r.text
    row = r.json()["local_services"][0]
    assert row["key_state"] == "none" and row["test_key_state"] == "none"
    assert row["test_problem"] == NO_TEST_KEY
    r = cl.put(f"{BASE}/local/redis/test-key", json={"value": "x"})
    assert r.status_code == 200 and "\"x\"" not in r.text
    row = r.json()["local_services"][0]
    assert row["test_problem"] is None and row["test_key_state"] == "set"
    r = cl.put(f"{BASE}/local/redis/key", json={"value": "y"})
    assert r.json()["local_services"][0]["key_state"] == "set"


def test_local_key_routes_422_without_a_name(cl):
    cl.put(f"{BASE}/local/redis", json={"address": "127.0.0.1:6379", "create": True})
    r = cl.put(f"{BASE}/local/redis/key", json={"value": "v"})
    assert r.status_code == 422 and r.json()["detail"] == "local service redis has no key name"
    r = cl.put(f"{BASE}/local/redis/test-key", json={"value": "v"})
    assert r.status_code == 422 and r.json()["detail"] == "local service redis has no test key name"


def test_delete_forgets_keys_unless_shared(cl):
    cl.app.state.secrets.set("RENDER_KEY", "a")
    body = {"address": "127.0.0.1:6379", "key": "RENDER_KEY", "test_key": "REDIS_TEST_KEY", "create": True}
    cl.put(f"{BASE}/local/redis", json=body)
    cl.app.state.secrets.set("REDIS_TEST_KEY", "b")
    r = cl.delete(f"{BASE}/local/redis", params={"forget_key": "true"})
    assert r.status_code == 200 and r.json()["local_services"] == []
    names = cl.app.state.secrets.names()
    assert "RENDER_KEY" in names and "REDIS_TEST_KEY" not in names


def test_a_public_address_is_422(cl):
    r = cl.put(f"{BASE}/local/web", json={"address": "8.8.8.8:80", "create": True})
    assert r.status_code == 422


def test_an_operator_cannot_touch_local_services(cl):
    h = {"Authorization": f"Bearer {cl.app.state.tokens.issue_operator('flow')}"}
    assert cl.get(BASE, headers=h).status_code == 403
    r = cl.put(f"{BASE}/local/redis", headers=h, json={"address": "127.0.0.1:6379", "create": True})
    assert r.status_code == 403
