import json

from runs_helpers import edge, save, start, wait_status

from app.library.envs import EnvError
from app.main import create_app
from fastapi.testclient import TestClient
import sys

SPEC = {
    "name": "shout", "title": "Shout", "description": "upper-cases", "effect": "read",
    "inputs": [{"name": "text", "type": "text", "description": "in"}],
    "outputs": [{"name": "out", "type": "text"}],
    "code": "print(secrets['TOK'])\nout = inputs['text'].upper() + config.get('bang', '')",
    "secrets": ["TOK"], "packages": ["requests==2.32.3"],
}


class FakeEnvs:
    def __init__(self):
        self.purged = None
        self.fail = None

    async def ensure(self, packages):
        if self.fail:
            raise EnvError(self.fail)
        return sys.executable

    def purge(self, keep):
        self.purged = keep


def fake(client):
    client.app.state.library_envs = FakeEnvs()
    return client.app.state.library_envs


def use_in_workflow(client, type_key="lib:shout@1"):
    return save(
        client, "Uses",
        [{"id": "t", "type": "text", "config": {"text": "hi"}},
         {"id": "lib", "type": type_key, "config": {"bang": "!"}}],
        [edge(1, "t", "text", "lib", "text"), edge(2, "lib", "out", "goal", "result")],
    )


def test_owner_post_registers_the_type_and_it_runs_in_a_workflow(client):
    fake(client)
    client.put("/api/secrets/TOK", json={"value": "tok-secret-1"})
    r = client.post("/api/library", json=SPEC)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["version"] == 1 and body["proposal"] is None and body["proposed_by"] == "owner"
    row = next(n for n in client.get("/api/nodes").json() if n["name"] == "lib:shout@1")
    assert row["library"]["effect"] == "read" and row["family"] == "library"
    use_in_workflow(client)
    run = start(client, "uses")
    done = wait_status(client, run["id"], "completed", "failed")
    assert done["run"]["status"] == "completed", done
    assert done["run"]["goal_result"] == "HI!"
    assert "tok-secret-1" not in json.dumps(done)
    listed = client.get("/api/library").json()
    assert len(listed) == 1
    item = listed[0]
    assert item["type"] == "lib:shout@1" and item["used_by"] == ["uses"]
    assert item["secrets"] == [{"name": "TOK", "set": True}] and item["last_ran"] is not None
    assert "tok-secret-1" not in json.dumps(listed)
    again = client.post("/api/library", json=SPEC).json()
    assert again["version"] == 2


def test_failed_env_is_422_with_the_output_and_stores_nothing(client):
    fake(client).fail = "ERROR: no matching distribution"
    r = client.post("/api/library", json=SPEC)
    assert r.status_code == 422 and "no matching distribution" in r.text
    assert client.get("/api/library").json() == []


def test_invalid_spec_is_422(client):
    fake(client)
    assert client.post("/api/library", json={**SPEC, "packages": ["requests"]}).status_code == 422


def test_operator_cannot_post_or_delete_but_can_list(client, operator):
    fake(client)
    assert operator.post("/api/library", json=SPEC).status_code == 403
    client.post("/api/library", json=SPEC)
    assert operator.delete("/api/library/shout/1").status_code == 403
    assert operator.get("/api/library").status_code == 200
    assert len(client.get("/api/library").json()) == 1


def test_get_one_version_with_its_code_for_owner_and_operator(client, operator):
    fake(client)
    client.post("/api/library", json=SPEC)
    for c in (client, operator):
        r = c.get("/api/library/shout/1")
        assert r.status_code == 200
        assert r.json()["spec"]["code"] == SPEC["code"] and r.json()["version"] == 1
    assert client.get("/api/library/shout/2").status_code == 404


def test_get_odd_names_are_404(client):
    fake(client)
    for path in ("%2E%2E/1", "shout/0", "shout/-1", "nope/1"):
        assert client.get(f"/api/library/{path}").status_code == 404


def test_delete_refuses_a_version_a_workflow_uses(client, settings):
    envs = fake(client)
    client.post("/api/library", json=SPEC)
    use_in_workflow(client)
    r = client.delete("/api/library/shout/1")
    assert r.status_code == 409 and r.json() == {"used_by": ["uses"]}
    assert len(client.get("/api/library").json()) == 1
    client.delete("/api/workflows/uses")
    assert client.delete("/api/library/shout/1").status_code == 204
    assert client.get("/api/library").json() == []
    assert envs.purged == set()
    assert all(n["name"] != "lib:shout@1" for n in client.get("/api/nodes").json())
    assert client.delete("/api/library/shout/1").status_code == 404


def test_delete_refuses_a_version_a_shipped_example_uses(client, settings):
    fake(client)
    client.post("/api/library", json=SPEC)
    settings.workflows_dir.mkdir(parents=True, exist_ok=True)
    (settings.workflows_dir / "demo.json").write_text(
        json.dumps({"name": "Demo", "nodes": [{"id": "x", "type": "lib:shout@1"}]})
    )
    r = client.delete("/api/library/shout/1")
    assert r.status_code == 409 and r.json() == {"used_by": ["demo"]}


def test_library_types_are_registered_at_start(settings):
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        fake(c)
        c.post("/api/library", json=SPEC)
    with TestClient(create_app(settings)) as c2:
        assert "lib:shout@1" in [t.name for t in c2.app.state.registry.all()]


def test_odd_names_are_404(client, settings):
    fake(client)
    (settings.data_dir / "v1.json").write_text("{}")
    for path in ("%2E%2E/1", "shout/0", "shout/-1"):
        assert client.delete(f"/api/library/{path}").status_code == 404
    assert (settings.data_dir / "v1.json").exists()


def test_a_bad_or_duplicate_version_file_does_not_stop_startup(settings):
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        fake(c)
        c.post("/api/library", json=SPEC)
    lib = settings.data_dir / "library"
    (lib / "shout" / "v2.json").write_text("not json")
    (lib / "copy").mkdir()
    (lib / "copy" / "v1.json").write_text((lib / "shout" / "v1.json").read_text())
    with TestClient(create_app(settings)) as c2:
        names = [t.name for t in c2.app.state.registry.all()]
        assert names.count("lib:shout@1") == 1


def test_delete_refuses_a_version_a_live_run_uses(client):
    fake(client)
    client.put("/api/secrets/TOK", json={"value": "t"})
    client.post("/api/library", json=SPEC)
    save(
        client, "Uses",
        [{"id": "ask", "type": "human_input", "config": {"prompt": "go?"}},
         {"id": "lib", "type": "lib:shout@1", "config": {}}],
        [edge(1, "ask", "value", "lib", "text"), edge(2, "lib", "out", "goal", "result")],
    )
    run = start(client, "uses")
    wait_status(client, run["id"], "waiting")
    # the saved workflow no longer uses it, the live run's graph still does
    doc = client.get("/api/workflows/uses").json()["workflow"]
    doc["nodes"] = [n for n in doc["nodes"] if n["id"] != "lib"]
    doc["edges"] = []
    assert client.put("/api/workflows/uses", json=doc).status_code == 200
    r = client.delete("/api/library/shout/1")
    assert r.status_code == 409 and r.json() == {"used_by": [f"run {run['id']}"]}
    client.post(f"/api/runs/{run['id']}/stop")
    wait_status(client, run["id"], "stopped", "failed", "completed")
    assert client.delete("/api/library/shout/1").status_code == 204


def test_services_listed_and_their_key_handed_by_the_app(client, tmp_path):
    from app.services.catalog import ServiceCatalog

    path = tmp_path / "services.yaml"
    path.write_text("services:\n  render-farm: {charge: unit, unit: frame, price: 1.0, key: RENDER_KEY}\n")
    client.app.state.service_catalog.replace_with(ServiceCatalog(path, tmp_path / "none.yaml"))
    fake(client)
    client.put("/api/secrets/TOK", json={"value": "tok-secret-1"})
    spec = {**SPEC, "services": ["render-farm"],
            "code": "spend('render-farm', 2)\nout = inputs['text'] + str(sorted(secrets))"}
    assert client.post("/api/library", json=spec).status_code == 201
    [row] = client.get("/api/library").json()
    assert row["services"] == ["render-farm"]
    assert client.get("/api/library/shout/1").json()["spec"]["services"] == ["render-farm"]
    node = next(n for n in client.get("/api/nodes").json() if n["name"] == "lib:shout@1")
    assert node["services"] == ["render-farm"] and node["spends_money"] is True
    use_in_workflow(client)
    done = wait_status(client, start(client, "uses")["id"], "completed", "failed")
    assert done["run"]["status"] == "failed"
    assert "add a key for render-farm in Settings → Services" in json.dumps(done, ensure_ascii=False)
    client.put("/api/secrets/RENDER_KEY", json={"value": "rk-secret-1"})
    done = wait_status(client, start(client, "uses")["id"], "completed", "failed")
    assert done["run"]["status"] == "completed", done
    assert done["run"]["goal_result"] == "hi['RENDER_KEY', 'TOK']"
    assert done["run"]["cost"] == 2.0


def test_the_operator_lists_local_services_without_addresses_or_values(client, operator):
    base = "/api/settings/services/local"
    body = {"address": "127.0.0.1:6379", "note": "a cache, holds nothing", "create": True,
            "settings": {"db": "7"}, "test_settings": {"db": "9"}, "key": "REDIS_KEY", "test_key": "REDIS_TEST_KEY"}
    assert client.put(f"{base}/redis", json=body).status_code == 200
    assert client.put(f"{base}/redis/test-key", json={"value": "tk-secret"}).status_code == 200
    r = operator.get("/api/library/local-services")
    assert r.status_code == 200, r.text
    assert r.json() == [{
        "id": "redis", "title": "", "where": "this machine", "note": "a cache, holds nothing",
        "settings": ["db"], "test_settings": ["db"], "key": True, "test_key": True, "tests": "key",
        "ready_for_tests": True, "problem": None}]
    for hidden in ("127.0.0.1", "6379", "tk-secret", "REDIS_KEY", "REDIS_TEST_KEY", '"7"', '"9"'):
        assert hidden not in r.text
    assert client.get("/api/library/local-services").status_code == 200
    client.put(f"{base}/open", json={"address": "10.0.0.5:80", "tests": "open", "create": True})
    client.put(f"{base}/bare", json={"address": "127.0.0.1:7000", "create": True})
    rows = {row["id"]: row for row in operator.get("/api/library/local-services").json()}
    assert rows["open"]["where"] == "home network" and rows["open"]["ready_for_tests"] is True
    assert rows["bare"]["ready_for_tests"] is False
    assert rows["bare"]["problem"] == "bare has no test key: add one in Settings → Services, or mark it open"
