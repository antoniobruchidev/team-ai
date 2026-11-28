import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.main import create_app
from app.nodes.base import NodeType, Port
from app.store.workflows import WorkflowStore


class _Cfg(BaseModel):
    n: int = 1


def _node_type(name, inputs=(), outputs=()):
    return type(
        f"T_{name}",
        (NodeType,),
        {
            "family": "test",
            "name": name,
            "title": name,
            "inputs": list(inputs),
            "outputs": list(outputs),
            "Config": _Cfg,
        },
    )()


@pytest.fixture
def api(settings):
    app = create_app(settings)
    with TestClient(app) as c:  # lifespan registers the builtin nodes, including goal
        c.headers["Authorization"] = f"Bearer {app.state.tokens.owner_token()}"
        app.state.registry.register(
            _node_type("sink", inputs=[Port("in", "text")], outputs=[Port("out", "text")])
        )
        yield c


def _wf(api, name="Flow"):
    r = api.post("/api/workflows", json={"name": name})
    assert r.status_code == 201
    return r.json()


def test_get_nodes_lists_registered_types(api):
    names = {t["name"] for t in api.get("/api/nodes").json()}
    assert {"goal", "sink", "text", "llm_call"} <= names


def test_ports_endpoint_422_on_bad_config(api):
    assert api.post("/api/nodes/sink/ports", json={"config": {"n": "x"}}).status_code == 422
    assert api.post("/api/nodes/nope/ports", json={"config": {}}).status_code == 404
    ok = api.post("/api/nodes/sink/ports", json={"config": {}}).json()
    assert [p["name"] for p in ok["inputs"]] == ["in"]


def test_create_conflict_and_delete(api):
    _wf(api)
    assert api.post("/api/workflows", json={"name": "Flow"}).status_code == 409
    assert [w["slug"] for w in api.get("/api/workflows").json()] == ["flow"]
    assert api.delete("/api/workflows/flow").status_code == 204
    assert api.get("/api/workflows/flow").status_code == 404


def test_models_endpoint(api):
    body = api.get("/api/models").json()
    assert any(m["id"] == "claude-opus-5-5" for m in body["models"])
    assert any(p["name"] == "anthropic" for p in body["providers"])


def test_put_workflow_with_error_issue_returns_400_and_does_not_save(api):
    wf = _wf(api)
    wf["nodes"].append({"id": "x", "type": "unknown_type"})
    r = api.put("/api/workflows/flow", json=wf)
    assert r.status_code == 400
    assert r.json()["detail"]["issues"]
    assert len(api.get("/api/workflows/flow").json()["workflow"]["nodes"]) == 2


def test_put_drops_dangling_edge_with_warning(api):
    wf = _wf(api)
    wf["edges"].append(
        {"id": "e1", "source": "goal", "source_port": "nope", "target": "goal", "target_port": "x"}
    )
    r = api.put("/api/workflows/flow", json=wf)
    assert r.status_code == 200
    body = r.json()
    assert body["workflow"]["edges"] == []
    assert [i["level"] for i in body["issues"]] == ["warning"]
    assert api.get("/api/workflows/flow").json()["workflow"]["edges"] == []


def test_user_workflows_live_in_data_and_examples_stay_untouched(api, settings):
    settings.workflows_dir.mkdir(parents=True, exist_ok=True)
    example = WorkflowStore(settings.workflows_dir).create("Demo")
    before = (settings.workflows_dir / "demo.json").read_text()
    _wf(api)
    assert (settings.data_dir / "workflows" / "flow.json").exists()
    assert not (settings.workflows_dir / "flow.json").exists()
    doc = api.get("/api/workflows/demo").json()["workflow"]
    assert doc["revision"] == example.revision
    assert api.put("/api/workflows/demo", json={**doc, "name": "My demo"}).status_code == 200
    assert (settings.workflows_dir / "demo.json").read_text() == before
    assert {w["slug"]: w["name"] for w in api.get("/api/workflows").json()}["demo"] == "My demo"


def test_import_saves_an_opened_file_under_a_free_name(api):
    doc = _wf(api)
    r = api.post("/api/workflows/import", json={**doc, "slug": "ignored", "revision": 9})
    assert r.status_code == 201, r.text
    assert (r.json()["slug"], r.json()["revision"], r.json()["name"]) == ("flow-2", 0, "Flow")
    assert api.get("/api/workflows/flow-2").status_code == 200


def test_import_refuses_what_is_not_a_workflow(api):
    assert api.post("/api/workflows/import", json={"hello": 1}).status_code == 422
    doc = _wf(api)
    bad = {**doc, "nodes": [*doc["nodes"], {"id": "x", "type": "unknown_type"}]}
    r = api.post("/api/workflows/import", json=bad)
    assert r.status_code == 400 and r.json()["detail"]["issues"]
    assert [w["slug"] for w in api.get("/api/workflows").json()] == ["flow"]


def test_import_is_for_the_owner_only(api):
    doc = _wf(api)
    op = {"Authorization": f"Bearer {api.app.state.tokens.issue_operator('flow')}"}
    assert api.post("/api/workflows/import", json=doc, headers=op).status_code == 403


def _rename(api, slug, name, **kw):
    return api.post(f"/api/workflows/{slug}/rename", json={"name": name}, **kw)


def test_rename_moves_the_workflow_and_its_history(api):
    _wf(api, "Combo fees")
    state = api.app.state
    api.portal.call(state.run_store.memory_set, "combo-fees", "k", 1)
    ticket = api.portal.call(state.tickets.file, "combo-fees", "A bug", "bug", "body", None)
    r = _rename(api, "combo-fees", "Condo fees")
    assert r.status_code == 200
    body = r.json()
    assert body["workflow"]["slug"] == "condo-fees" and body["workflow"]["name"] == "Condo fees"
    assert body["warnings"] == []
    assert api.get("/api/workflows/combo-fees").status_code == 404
    assert api.get("/api/workflows/condo-fees").status_code == 200
    assert api.portal.call(state.run_store.memory_get, "condo-fees", "k") == 1
    assert state.tickets.get(ticket["id"])["workflow"] == "condo-fees"


def test_rename_same_slug_changes_only_the_name(api):
    before = _wf(api)
    r = _rename(api, "flow", "FLOW")
    assert r.status_code == 200
    wf = r.json()["workflow"]
    assert (wf["slug"], wf["name"], wf["revision"]) == ("flow", "FLOW", before["revision"] + 1)


def test_rename_refuses_live_workflows(api, monkeypatch):
    _wf(api)
    monkeypatch.setattr(api.app.state.operator, "is_running", lambda slug: True)
    r = _rename(api, "flow", "Other")
    assert r.status_code == 409 and r.json()["detail"] == "stop the operator and the run first"
    assert api.get("/api/workflows/flow").status_code == 200


def test_rename_refuses_while_voice_is_busy(api):
    _wf(api)
    api.app.state.voice_busy.add("flow")
    assert _rename(api, "flow", "Other").status_code == 409


def test_rename_refuses_a_taken_name(api):
    _wf(api)
    _wf(api, "Other")
    assert _rename(api, "flow", "Other").status_code == 409


def test_rename_refuses_a_slug_with_leftover_history(api):
    _wf(api)
    store = api.app.state.run_store
    api.portal.call(store.memory_set, "new-one", "k", 1)
    r = _rename(api, "flow", "New one")
    assert r.status_code == 409
    assert r.json()["detail"] == "a deleted workflow with that name left its history; pick another name"
    assert api.get("/api/workflows/flow").status_code == 200
    assert api.portal.call(store.memory_get, "new-one", "k") == 1


def test_rename_refuses_an_empty_name(api):
    _wf(api)
    assert _rename(api, "flow", "!!!").status_code == 422


def test_rename_refuses_examples_and_their_copies(api, settings):
    settings.workflows_dir.mkdir(parents=True, exist_ok=True)
    WorkflowStore(settings.workflows_dir).create("Demo")
    assert _rename(api, "demo", "Mine").status_code == 400
    doc = api.get("/api/workflows/demo").json()["workflow"]
    assert api.put("/api/workflows/demo", json={**doc, "name": "My demo"}).status_code == 200
    assert _rename(api, "demo", "Mine").status_code == 400
    assert api.get("/api/workflows/mine").status_code == 404


def test_rename_is_for_the_owner_only(api):
    _wf(api)
    op = {"Authorization": f"Bearer {api.app.state.tokens.issue_operator('flow')}"}
    assert _rename(api, "flow", "Other", headers=op).status_code == 403


def test_rename_rolls_back_the_new_file_when_the_database_fails(api, monkeypatch, settings):
    _wf(api, "Combo fees")

    async def boom(old, new):
        raise RuntimeError("disk full")

    monkeypatch.setattr(api.app.state.run_store, "rename_workflow", boom)
    assert _rename(api, "combo-fees", "Condo fees").status_code == 500
    assert not (settings.data_dir / "workflows" / "condo-fees.json").exists()
    assert api.get("/api/workflows/combo-fees").status_code == 200


def test_rename_reports_a_failed_step_as_a_warning(api, monkeypatch):
    _wf(api, "Combo fees")

    async def boom(old, new):
        raise OSError("unreadable")

    monkeypatch.setattr(api.app.state.tickets, "rename_workflow", boom)
    r = _rename(api, "combo-fees", "Condo fees")
    assert r.status_code == 200
    assert r.json()["warnings"] == ["tickets still name combo-fees"]


def test_rename_never_overwrites_a_workflow_that_appeared_meanwhile(api, monkeypatch, settings):
    _wf(api, "Combo fees")
    other = _wf(api, "Condo fees")
    before = (settings.data_dir / "workflows" / "condo-fees.json").read_text()
    store = api.app.state.workflow_store
    real = store._exists
    monkeypatch.setattr(store, "_exists", lambda slug: False if slug == "condo-fees" else real(slug))
    r = _rename(api, "combo-fees", "Condo fees")
    assert r.status_code == 409
    assert (settings.data_dir / "workflows" / "condo-fees.json").read_text() == before
    assert api.get("/api/workflows/combo-fees").status_code == 200
    assert other["slug"] == "condo-fees"


def _storage_flow(api, code_wired=True, name="Vol"):
    from app.engine.graph import Edge, Node
    slug = _wf(api, name)["slug"]
    stored = api.app.state.workflow_store.load(slug)
    stored.nodes += [Node(id="s1", type="storage"),
                     Node(id="py", type="python_code", config={"storage": ["vault"]})]
    if code_wired:
        stored.edges.append(Edge(id="e", source="s1", source_port="files", target="py", target_port="vault"))
    api.app.state.workflow_store.save(stored)
    return slug


HOLDS = "Storage s1 holds a container's data; delete its data first to use it from code"


def test_get_reports_a_storage_that_holds_a_containers_data_and_is_wired_into_code(api):
    slug = _storage_flow(api)
    api.app.state.volumes.make(slug, "s1", "inst")
    issues = api.get(f"/api/workflows/{slug}").json()["issues"]
    assert {"level": "error", "message": HOLDS, "node_id": "s1", "edge_id": None} in issues


def test_get_reports_nothing_without_a_record_entry_or_without_code_wired(api):
    slug = _storage_flow(api)
    assert HOLDS not in [i["message"] for i in api.get(f"/api/workflows/{slug}").json()["issues"]]
    slug2 = _storage_flow(api, code_wired=False, name="Vol2")
    api.app.state.volumes.make(slug2, "s1", "inst")
    assert HOLDS not in [i["message"] for i in api.get(f"/api/workflows/{slug2}").json()["issues"]]


# --- container volumes follow the workflow ---------------------------------------

@pytest.fixture
def fake_podman(monkeypatch, tmp_path):
    import sys
    from pathlib import Path
    from app.serving import volumes
    state = tmp_path / "podman"
    state.mkdir()
    fake = str(Path(__file__).parent.parent / "nodes" / "fake_podman.py")
    monkeypatch.setattr(volumes, "podman_argv", lambda args: [sys.executable, "-I", fake, str(state), *args])
    return state


def _calls(state):
    import json
    log = state / "argv.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_rename_keeps_the_volume_with_the_workflow(api, fake_podman):
    _wf(api, "Old")
    rec = api.app.state.volumes
    rec.make("old", "s1", "inst")
    name = rec.get("old", "s1")
    r = _rename(api, "old", "New")
    assert r.status_code == 200 and r.json()["warnings"] == []
    assert rec.get("new", "s1") == name
    assert rec.for_slug("old") == {}
    assert _calls(fake_podman) == []  # the volume is neither made nor removed


def test_rename_to_a_slug_with_leftover_volumes_is_refused(api):
    _wf(api, "Old")
    api.app.state.volumes.make("new", "s1", "inst")
    r = _rename(api, "old", "New")
    assert r.status_code == 409
    assert api.get("/api/workflows/old").status_code == 200
    assert list(api.app.state.volumes.for_slug("new")) == ["s1"]


def test_a_record_write_failure_refuses_the_rename(api, monkeypatch):
    _wf(api, "Old")
    rec = api.app.state.volumes
    rec.make("old", "s1", "inst")

    def boom(old, new):
        raise OSError("disk full")

    monkeypatch.setattr(rec, "rename_workflow", boom)
    r = _rename(api, "old", "New")
    assert r.status_code == 500
    assert api.get("/api/workflows/old").status_code == 200
    assert api.get("/api/workflows/new").status_code == 404
    assert list(rec.for_slug("old")) == ["s1"] and rec.for_slug("new") == {}


def test_a_later_failure_rolls_the_record_back(api, monkeypatch):
    _wf(api, "Old")
    rec = api.app.state.volumes
    name = rec.make("old", "s1", "inst")

    async def boom(old, new):
        raise RuntimeError("db down")

    monkeypatch.setattr(api.app.state.run_store, "rename_workflow", boom)
    assert _rename(api, "old", "New").status_code == 500
    assert rec.get("old", "s1") == name and rec.for_slug("new") == {}
    assert api.get("/api/workflows/old").status_code == 200


def test_delete_removes_volumes_then_the_workflow(api, fake_podman):
    _wf(api)
    rec = api.app.state.volumes
    rec.make("flow", "s1", "inst")
    rec.make("flow", "s2", "inst")
    names = list(rec.for_slug("flow").values())
    for n in names:
        (fake_podman / f"{n}.volume").touch()
    assert api.delete("/api/workflows/flow").status_code == 204
    assert [c for c in _calls(fake_podman) if c[:2] == ["volume", "rm"]] == [["volume", "rm", n] for n in names]
    assert rec.for_slug("flow") == {}
    assert api.get("/api/workflows/flow").status_code == 404


def test_delete_without_volumes_makes_no_podman_call(api, fake_podman):
    _wf(api)
    assert api.delete("/api/workflows/flow").status_code == 204
    assert _calls(fake_podman) == []


def test_delete_is_refused_and_nothing_goes_when_a_volume_cannot_be_removed(api, fake_podman):
    _wf(api)
    rec = api.app.state.volumes
    rec.make("flow", "s1", "inst")
    (fake_podman / f"{rec.get('flow', 's1')}.volume").touch()
    (fake_podman / "fail-volume-rm").touch()
    r = api.delete("/api/workflows/flow")
    assert r.status_code == 502
    assert r.json()["detail"].startswith("could not delete the data of Storage s1: ")
    assert "volume rm" in r.json()["detail"]
    assert api.get("/api/workflows/flow").status_code == 200
    assert list(rec.for_slug("flow")) == ["s1"]


def test_delete_forgets_the_volumes_removed_before_a_failure(api, fake_podman, monkeypatch):
    _wf(api)
    rec = api.app.state.volumes
    rec.make("flow", "a", "inst")
    rec.make("flow", "b", "inst")
    first = rec.get("flow", "a")
    (fake_podman / f"{first}.volume").touch()
    real = api.app.state.volumes

    from app.serving import volumes as vol
    orig = vol.remove_volume

    async def flaky(name):
        if name != first:
            raise vol.VolumeError("podman volume rm failed (exit 125)")
        await orig(name)

    monkeypatch.setattr(vol, "remove_volume", flaky)
    r = api.delete("/api/workflows/flow")
    assert r.status_code == 502
    assert list(real.for_slug("flow")) == ["b"]
    assert api.get("/api/workflows/flow").status_code == 200


def test_create_and_import_refuse_a_slug_with_leftover_volumes(api):
    api.app.state.volumes.make("gone", "s1", "inst")
    r = api.post("/api/workflows", json={"name": "Gone"})
    assert r.status_code == 409
    doc = _wf(api, "Other")
    doc = {**doc, "name": "Gone", "slug": "gone"}
    assert api.post("/api/workflows/import", json=doc).status_code == 409


def test_volumes_list_gives_title_size_and_null_when_unmeasurable(api, fake_podman):
    from app.engine.graph import Node
    slug = _wf(api)["slug"]
    stored = api.app.state.workflow_store.load(slug)
    stored.nodes.append(Node(id="s1", type="storage", title="Data"))
    api.app.state.workflow_store.save(stored)
    rec = api.app.state.volumes
    rec.make(slug, "s1", "inst")
    rec.make(slug, "gone", "inst")  # its box was removed from the canvas
    (fake_podman / f"{rec.get(slug, 's1')}.volume").touch()
    (fake_podman / f"{rec.get(slug, 's1')}.size").write_text("2048")
    rows = {r["node_id"]: r for r in api.get(f"/api/workflows/{slug}/volumes").json()}
    assert rows["s1"] == {"node_id": "s1", "title": "Data", "bytes": 2048}
    assert rows["gone"]["title"] == "gone"
    assert rows["gone"]["bytes"] is None  # the volume is not in Podman's list
    (fake_podman / "fail-volume").touch()
    assert api.get(f"/api/workflows/{slug}/volumes").json()[0]["bytes"] is None


def test_volumes_list_is_owner_only_and_empty_without_entries(api):
    slug = _wf(api)["slug"]
    assert api.get(f"/api/workflows/{slug}/volumes").json() == []
    op = {"Authorization": f"Bearer {api.app.state.tokens.issue_operator(slug)}"}
    assert api.get(f"/api/workflows/{slug}/volumes", headers=op).status_code == 403
    assert api.get("/api/workflows/ghost/volumes").status_code == 404


def test_delete_is_refused_while_voice_is_busy_and_no_volume_goes(api, fake_podman):
    _wf(api)
    api.app.state.volumes.make("flow", "s1", "inst")
    api.app.state.voice_busy.add("flow")
    assert api.delete("/api/workflows/flow").status_code == 409
    assert _calls(fake_podman) == []


def test_delete_checks_every_volume_before_removing_any(api, fake_podman):
    _wf(api)
    rec = api.app.state.volumes
    a, b = rec.make("flow", "a", "inst"), rec.make("flow", "b", "inst")
    for n in (a, b):
        (fake_podman / f"{n}.volume").touch()
    (fake_podman / "old-web.vols").write_text(b + "\n")  # an exited container still holds b
    r = api.delete("/api/workflows/flow")
    assert r.status_code == 409
    assert r.json()["detail"] == (f"Storage b (volume {b}) is still used by container old-web; nothing was deleted")
    assert not [c for c in _calls(fake_podman) if c[:2] == ["volume", "rm"]]
    assert rec.for_slug("flow") == {"a": a, "b": b} and (fake_podman / f"{a}.volume").exists()
    assert api.get("/api/workflows/flow").status_code == 200


def test_delete_is_refused_and_removes_nothing_when_a_check_fails(api, fake_podman):
    _wf(api)
    rec = api.app.state.volumes
    a, b = rec.make("flow", "a", "inst"), rec.make("flow", "b", "inst")
    for n in (a, b):
        (fake_podman / f"{n}.volume").touch()
    (fake_podman / "fail-ps").touch()
    r = api.delete("/api/workflows/flow")
    assert r.status_code == 502
    assert r.json()["detail"].startswith("could not check the data of Storage a: ")
    assert r.json()["detail"].endswith("; nothing was deleted")
    assert not [c for c in _calls(fake_podman) if c[:2] == ["volume", "rm"]]
    assert rec.for_slug("flow") == {"a": a, "b": b}
    (fake_podman / "fail-ps").unlink()
    (fake_podman / "fail-volume").touch()
    r = api.delete("/api/workflows/flow")
    assert r.status_code == 502 and "volume exists" in r.json()["detail"]
    assert rec.for_slug("flow") == {"a": a, "b": b}


def test_create_over_an_existing_workflow_with_volumes_says_it_exists(api):
    _wf(api)
    api.app.state.volumes.make("flow", "s1", "inst")
    r = api.post("/api/workflows", json={"name": "Flow"})
    assert r.status_code == 409 and r.json()["detail"] == "workflow already exists"


def test_a_failed_record_rollback_says_the_record_was_not_moved_back(api, monkeypatch):
    _wf(api, "Old")
    rec = api.app.state.volumes
    rec.make("old", "s1", "inst")
    real = rec.rename_workflow

    def once(old, new):
        if old == "new":
            raise OSError("disk full")
        real(old, new)

    async def boom(old, new):
        raise RuntimeError("db down")

    monkeypatch.setattr(rec, "rename_workflow", once)
    monkeypatch.setattr(api.app.state.run_store, "rename_workflow", boom)
    r = _rename(api, "old", "New")
    assert r.status_code == 500
    detail = r.json()["detail"]
    assert "nothing was renamed" not in detail
    assert "could not be moved back" in detail and "new" in detail


def test_volumes_list_names_the_entries_when_the_workflow_cannot_be_read(api, fake_podman):
    slug = _wf(api)["slug"]
    rec = api.app.state.volumes
    rec.make(slug, "s1", "inst")
    (api.app.state.workflow_store.dir / f"{slug}.json").write_text("{broken")
    r = api.get(f"/api/workflows/{slug}/volumes")
    assert r.status_code == 200
    assert r.json() == [{"node_id": "s1", "title": "s1", "bytes": None}]
