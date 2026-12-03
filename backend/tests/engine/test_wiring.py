import json

import pytest

from sandbox_fake import _keys
from app.engine.codegate import CodeGate, code_hash, node_texts
from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import CODE_WAITS, RunManager
from app.engine.wiring import StorageWire, storage_wiring, texts_for_node
from app.config import Settings
from app.library.node import LibraryNodeType
from app.library.spec import LibrarySpec, LibraryVersion
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.store.runs import RunStore

CODE = "result = 1"


@pytest.fixture
def registry():
    r = Registry()
    register_builtin(r)
    return r


def _store(id, path="/srv/a", access="read", kind="folder"):
    cfg = {"kind": kind, "path": path, "access": access}
    return Node(id=id, type="storage", config=cfg)


def _wf(store=None, target="py", extra_nodes=(), extra_edges=()):
    store = store or _store("s1")
    py = Node(id="py", type="python_code", config={"code": CODE, "storage": ["data"]})
    return Workflow(
        name="T", slug="t", nodes=[py, store, *extra_nodes],
        edges=[Edge(id="e1", source=store.id, source_port="files", target=target, target_port="data"),
               *extra_edges],
    )


def _py_texts(wf):
    return dict(node_texts(wf, _reg()))["py"]


def _reg():
    r = Registry()
    register_builtin(r)
    return r


async def _gate(tmp_path, wf, registry):
    s = RunStore(tmp_path / "r.sqlite")
    await s.open()
    g = CodeGate()
    await g.load(s)
    await g.approve([t for _, ts in node_texts(wf, registry) for t in ts], "owner")
    return g, s


def test_wiring_lists_only_storage_edges(registry):
    wf = _wf()
    [w] = storage_wiring(wf, "py", registry)
    assert w == StorageWire("data", "s1", "folder", "/srv/a", "read", 10)
    wf.nodes.append(Node(id="t", type="text", config={"text": "x"}))
    wf.edges.append(Edge(id="e2", source="t", source_port="text", target="py", target_port="data"))
    assert len(storage_wiring(wf, "py", registry)) == 1
    wf2 = _wf()
    wf2.edges[0].target_port = "nope"
    assert storage_wiring(wf2, "py", registry) == []


def test_managed_wire_has_no_path(registry):
    wf = _wf(Node(id="s1", type="storage", config={"kind": "managed"}))
    [w] = storage_wiring(wf, "py", registry)
    assert (w.kind, w.path) == ("managed", "")


def test_no_wiring_keeps_the_exact_text(registry):
    wf = Workflow(name="T", slug="t", nodes=[Node(id="py", type="python_code", config={"code": CODE})], edges=[])
    assert dict(node_texts(wf, registry))["py"] == ["effect:read\n" + CODE]


async def test_wire_text_needs_approval(tmp_path, registry):
    bare = _wf(); bare.edges = []
    gate, s = await _gate(tmp_path, bare, registry)
    wf = _wf(_store("s1", access="read-write"))
    waiting = gate.unapproved(wf, registry)
    assert [t.startswith("storage-wire") for t in waiting["py"]] == [True]
    assert waiting["py"][0] == (
        f"storage-wire\ncode:{code_hash('effect:read' + chr(10) + CODE)}\nport:data\nstorage:s1\n"
        "kind:folder\npath:/srv/a\naccess:read-write")
    await s.close()


async def test_rewire_asks_again(tmp_path, registry):
    wf = _wf()
    wf.nodes.append(_store("s2", "/srv/b"))
    gate, s = await _gate(tmp_path, wf, registry)
    assert gate.unapproved(wf, registry) == {}
    wf.edges[0].source = "s2"
    [t] = gate.unapproved(wf, registry)["py"]
    assert t.startswith("storage-wire") and "storage:s2" in t
    await s.close()


async def test_access_change_asks_again(tmp_path, registry):
    wf = _wf()
    gate, s = await _gate(tmp_path, wf, registry)
    wf.nodes[1].config["access"] = "read-write"
    waiting = gate.unapproved(wf, registry)
    assert sorted(waiting) == ["py", "s1"] and waiting["py"][0].startswith("storage-wire")
    await s.close()


def _lib_registry(registry):
    spec = LibrarySpec(name="x", title="X", description="d", effect="read", code="out = 1",
                       inputs=[{"name": "data", "type": "storage", "description": "d"}],
                       outputs=[{"name": "out"}])
    v = LibraryVersion(spec=spec, version=1, proposed_by="o", proposed_at=1.0, approved_by="o", approved_at=1.0)
    registry.register_library(LibraryNodeType(v, None, None))
    return v.type_key


def _lib_wf(key):
    return Workflow(
        name="T", slug="t",
        nodes=[Node(id="lib", type=key), _store("s1"), Node(id="goal", type="goal", config={"objective": "o"})],
        edges=[Edge(id="e1", source="s1", source_port="files", target="lib", target_port="data"),
               Edge(id="e2", source="lib", source_port="out", target="goal", target_port="result")],
    )


def test_library_wire(registry):
    key = _lib_registry(registry)
    assert key == "lib:x@1"
    [t] = dict(node_texts(_lib_wf(key), registry))["lib"]
    assert t.startswith("storage-wire\ncode:library:lib:x@1\nport:data\nstorage:s1\n")


@pytest.fixture
async def manager(tmp_path):
    s = RunStore(tmp_path / "r.sqlite")
    await s.open()
    r = Registry()
    register_builtin(r)
    m = RunManager(r, s, Catalog(Settings().models_yaml), _keys())
    g = CodeGate()
    await g.load(s)
    m.code_gate = g
    yield m
    await m.shutdown()
    await s.close()


async def _fail_reason(manager, wf):
    import asyncio
    rec = await manager.start(wf)
    for _ in range(500):
        if not manager.is_live(rec.id):
            break
        await asyncio.sleep(0.01)
    events = await manager.run_store.events(rec.id)
    return [e.payload.get("error") for e in events if e.type == "node_failed"]


def _with_goal(wf, src="py", port="result"):
    wf.nodes.append(Node(id="goal", type="goal", config={"objective": "o"}))
    wf.edges.append(Edge(id="e9", source=src, source_port=port, target="goal", target_port="result"))
    return wf


async def test_runner_refuses_unapproved_wire_python(manager):
    wf = _with_goal(_wf())
    # approve the code and the storage, but not the wire
    rows = dict(node_texts(wf, manager.registry))
    await manager.code_gate.approve([rows["py"][0], *rows["s1"]], "owner")
    assert await _fail_reason(manager, wf) == [CODE_WAITS]


async def test_runner_refuses_unapproved_wire_library(manager):
    key = _lib_registry(manager.registry)
    wf = _lib_wf(key)
    await manager.code_gate.approve(dict(node_texts(wf, manager.registry))["s1"], "owner")
    assert CODE_WAITS in await _fail_reason(manager, wf)


async def test_runner_runs_approved_wire(manager, tmp_path):
    (tmp_path / "tokens").mkdir()
    manager.settings = Settings(data_dir=tmp_path / "data", tokens_dir=tmp_path / "tokens")
    (tmp_path / "a").mkdir()
    wf = _with_goal(_wf(_store("s1", path=str(tmp_path / "a"))))
    await manager.code_gate.approve([t for _, ts in node_texts(wf, manager.registry) for t in ts], "owner")
    assert await _fail_reason(manager, wf) == []


def test_managed_wire_carries_the_storage_access(registry):
    for access in ("read", "read-write"):
        wf = _wf(Node(id="s1", type="storage", config={"kind": "managed", "access": access}))
        [w] = storage_wiring(wf, "py", registry)
        assert w.access == access
        assert dict(node_texts(wf, registry))["py"][1].endswith(f"access:{access}")


async def test_managed_access_flip_asks_again(tmp_path, registry):
    wf = _wf(Node(id="s1", type="storage", config={"kind": "managed", "access": "read"}))
    gate, s = await _gate(tmp_path, wf, registry)
    wf.nodes[1].config["access"] = "read-write"
    [t] = gate.unapproved(wf, registry)["py"]
    assert t.startswith("storage-wire") and t.endswith("access:read-write")
    await s.close()


def test_code_approved_fails_closed(manager, monkeypatch):
    from types import SimpleNamespace

    wf = _wf()
    live = SimpleNamespace(workflow=wf, registry=manager.registry)
    nt = manager.registry.get("python_code")
    cfg = manager.registry.parse_config("python_code", wf.nodes[0].config)
    for t in (t for _, ts in node_texts(wf, manager.registry) for t in ts):
        manager.code_gate._approved.add(code_hash(t))
    assert manager._code_approved(live, "py", nt, cfg)
    assert not manager._code_approved(live, "gone", nt, cfg)
    monkeypatch.setattr("app.engine.runner.texts_for_node", lambda *a: 1 / 0)
    assert not manager._code_approved(live, "py", nt, cfg)


def test_wiring_of_a_server_storage(registry):
    st = Node(id="s1", type="storage", config={"kind": "server", "server": "srv", "folder": "c"})
    [w] = storage_wiring(_wf(st), "py", registry)
    assert (w.kind, w.server, w.folder, w.access, w.path) == ("server", "srv", "c", "read", "")


def _server_settings(tmp_path, state: dict | None, versions=()):
    from app.deployer.folders import snapshot_dir
    settings = Settings(data_dir=tmp_path / "data")
    snap = snapshot_dir(settings, "srv", "c")
    snap.mkdir(parents=True)
    for v in versions:
        (snap / v).mkdir()
    if state is not None:
        (snap / "state.json").write_text(json.dumps(state))
    return settings, snap


def test_a_server_wire_mounts_its_snapshot_read_only(tmp_path):
    from app.engine.wiring import wire_mount
    settings, snap = _server_settings(
        tmp_path, {"fingerprint": {}, "fetched_at": 1.0, "warning": None, "version": "v-2", "previous": "v-1"},
        versions=("v-1", "v-2"))
    w = StorageWire("data", "s1", "server", "", "read", 10, "srv", "c")
    m = wire_mount(w, settings, "t")
    assert (m.host, m.inside, m.writable, m.kind, m.storage_id) == (
        (snap / "v-2").resolve(), "/storage/data", False, "server", "s1")


def test_a_server_wire_follows_the_version_state_json_names(tmp_path):
    from app.engine.wiring import wire_mount
    settings, snap = _server_settings(tmp_path, {"version": "v-1"}, versions=("v-1", "v-2"))
    w = StorageWire("data", "s1", "server", "", "read", 10, "srv", "c")
    assert wire_mount(w, settings, "t").host == (snap / "v-1").resolve()
    (snap / "state.json").write_text(json.dumps({"version": "v-2", "previous": "v-1"}))
    assert wire_mount(w, settings, "t").host == (snap / "v-2").resolve()


@pytest.mark.parametrize("state", [{"version": "v-3"}, {"version": "../v-1"}, {"fingerprint": {}}])
def test_a_server_wire_whose_version_is_missing_is_refused(tmp_path, state):
    from app.nodes.base import NodeError
    from app.engine.wiring import wire_mount
    settings, _ = _server_settings(tmp_path, state, versions=("v-1",))
    w = StorageWire("data", "s1", "server", "", "read", 10, "srv", "c")
    with pytest.raises(NodeError, match="^storage data: server srv has no copy of folder c yet$"):
        wire_mount(w, settings, "t")


def test_a_server_wire_with_an_error_state_is_refused(tmp_path):
    from app.nodes.base import NodeError
    from app.engine.wiring import wire_mount
    settings, _ = _server_settings(tmp_path, {"error": "server srv has no folder c"})
    w = StorageWire("data", "s1", "server", "", "read", 10, "srv", "c")
    with pytest.raises(NodeError, match="^storage data: server srv has no folder c$"):
        wire_mount(w, settings, "t")


def test_a_server_wire_with_no_snapshot_is_refused(tmp_path):
    from app.nodes.base import NodeError
    from app.engine.wiring import wire_mount
    w = StorageWire("data", "s1", "server", "", "read", 10, "srv", "c")
    with pytest.raises(NodeError, match="^storage data: "):
        wire_mount(w, Settings(data_dir=tmp_path / "data"), "t")
    bad = StorageWire("data", "s1", "server", "", "read", 10, "srv", "../storage")
    with pytest.raises(NodeError, match="^storage data: "):
        wire_mount(bad, Settings(data_dir=tmp_path / "data"), "t")


async def test_a_server_wire_text_names_its_server_and_folder_and_asks_again_on_change(tmp_path, registry):
    server = Node(id="s1", type="storage", config={"kind": "server", "server": "srv", "folder": "content"})
    wf = _wf(server)
    [wire_text] = [t for t in _py_texts(wf) if t.startswith("storage-wire")]
    assert wire_text == (
        f"storage-wire\ncode:{code_hash('effect:read' + chr(10) + CODE)}\nport:data\nstorage:s1\n"
        "kind:server\npath:\naccess:read\nserver:srv\nfolder:content")
    gate, s = await _gate(tmp_path, wf, registry)
    for key, value in (("server", "other"), ("folder", "secrets")):
        changed = _wf(Node(id="s1", type="storage", config={**server.config, key: value}))
        waiting = gate.unapproved(changed, registry)
        assert any(t.startswith("storage-wire") and f"\n{key}:{value}" in t for t in waiting["py"]), key
    await s.close()
