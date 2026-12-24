"""Wired Storage folders are mounted into the code that runs, and only those."""
import asyncio
import errno
import json
import os
import sys
from collections import namedtuple

import pytest

import app.sandbox
from sandbox_fake import _keys
from app.config import Settings
from app.engine.codegate import CodeGate, node_texts
from app.engine.graph import Edge, Node, Workflow, validate
from app.engine.runner import CODE_WAITS, RunManager
from app.library.node import LibraryNodeType
from app.library.spec import LibrarySpec, LibraryVersion
from app.nodes.base import NodeError, StorageMount
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.nolinks import Folder
from app.nodes.subprocess_runner import cap_text, run_python
from app.providers.catalog import Catalog
from app.sandbox import Mount
from app.store.runs import RunStore
from app.store.secrets import SecretStore
from sandbox_fake import RecordingSandbox

GB = 1024 ** 3


class InsideRecording(RecordingSandbox):
    """Records spawns and shows code the inside path, as the real sandbox does."""

    def path_inside(self, mount: Mount) -> str:
        return mount.inside


@pytest.fixture
def settings(tmp_path):
    (tmp_path / "tokens").mkdir()
    return Settings(data_dir=tmp_path / "data", tokens_dir=tmp_path / "tokens")


@pytest.fixture
def sb(monkeypatch):
    s = InsideRecording()
    monkeypatch.setattr(app.sandbox, "_sandbox", s)
    return s


@pytest.fixture
async def manager(tmp_path, settings):
    s = RunStore(tmp_path / "r.sqlite")
    await s.open()
    r = Registry()
    register_builtin(r)
    m = RunManager(r, s, Catalog(Settings().models_yaml), _keys())
    m.settings = settings
    g = CodeGate()
    await g.load(s)
    m.code_gate = g
    yield m
    await m.shutdown()
    await s.close()


def _wf(storage_cfg, code="assert inputs['media'] == '/storage/media'\nresult = 1"):
    return Workflow(
        name="T", slug="t",
        nodes=[Node(id="s1", type="storage", config=storage_cfg),
               Node(id="py", type="python_code", config={"code": code, "inputs": [], "storage": ["media"]}),
               Node(id="goal", type="goal", config={"objective": "o"})],
        edges=[Edge(id="e1", source="s1", source_port="files", target="py", target_port="media"),
               Edge(id="e2", source="py", source_port="result", target="goal", target_port="result")],
    )


async def _approve(manager, wf):
    await manager.code_gate.approve([t for _, ts in node_texts(wf, manager.registry) for t in ts], "owner")


async def _failures(manager, wf):
    rec = await manager.start(wf)
    for _ in range(1000):
        if not manager.is_live(rec.id):
            break
        await asyncio.sleep(0.01)
    events = await manager.run_store.events(rec.id)
    return [e.payload.get("error") for e in events if e.type == "node_failed"]


async def test_mount_from_graph(manager, settings, sb):
    wf = _wf({"kind": "managed", "access": "read-write"})
    await _approve(manager, wf)
    assert await _failures(manager, wf) == []
    host = settings.data_dir / "storage" / "t" / "s1"
    assert host.is_dir()
    [call] = sb.calls
    assert call["mounts"] == [Mount(host.resolve(), "/storage/media", True)]


async def test_read_access_mounts_read_only(manager, tmp_path, sb):
    (tmp_path / "media").mkdir()
    wf = _wf({"kind": "folder", "path": str(tmp_path / "media"), "access": "read"})
    await _approve(manager, wf)
    assert await _failures(manager, wf) == []
    assert sb.calls[0]["mounts"] == [Mount((tmp_path / "media").resolve(), "/storage/media", False)]


async def test_forged_value_mounts_nothing(manager, tmp_path, sb):
    (tmp_path / "media").mkdir()
    wf = Workflow(
        name="T", slug="t",
        nodes=[Node(id="s1", type="storage", config={"kind": "folder", "path": str(tmp_path / "media")}),
               Node(id="a", type="python_code", config={"code": "out = {'storage': 's1'}", "inputs": [],
                                                         "outputs": ["out"]}),
               Node(id="b", type="python_code", config={
                   "code": "assert inputs['x'] == {'storage': 's1'}\nresult = 1", "inputs": ["x"]}),
               Node(id="goal", type="goal", config={"objective": "o"})],
        edges=[Edge(id="e1", source="a", source_port="out", target="b", target_port="x"),
               Edge(id="e2", source="b", source_port="result", target="goal", target_port="result")],
    )
    await _approve(manager, wf)
    assert await _failures(manager, wf) == []
    assert [c["mounts"] for c in sb.calls] == [[], []]
    # A value from another node can never reach a storage port.
    wf.nodes[2].config["storage"] = ["media"]
    wf.edges[0] = Edge(id="e1", source="a", source_port="out", target="b", target_port="media")
    issues = [i.message for i in validate(wf, manager.registry)[1] if i.edge_id == "e1"]
    assert issues == ["type mismatch: any -> storage"]


def _make_symlink_to_tokens(path, settings):
    path.rmdir()
    path.symlink_to(settings.tokens_dir)


async def test_refused_at_run(manager, settings, tmp_path, sb):
    media = tmp_path / "media"
    media.mkdir()
    wf = _wf({"kind": "folder", "path": str(media), "access": "read"})
    await _approve(manager, wf)
    _make_symlink_to_tokens(media, settings)
    # An approval that skipped the editor's checks still never mounts a refused folder.
    await _approve(manager, wf)
    assert await _failures(manager, wf) == ["storage media: this folder holds the harness tokens"]
    assert sb.calls == []


def _keeps_changing(monkeypatch, under):
    """os.path.realpath as Python 3.11 and 3.12 have it when a link becomes a folder during the call."""
    real = os.path.realpath

    def realpath(path, *args, **kw):
        if os.fspath(path).startswith(os.fspath(under)):
            raise OSError(errno.EINVAL, "Invalid argument", path)
        return real(path, *args, **kw)

    monkeypatch.setattr(os.path, "realpath", realpath)


@pytest.mark.parametrize("kind", ["folder", "managed"])
async def test_a_folder_whose_path_keeps_changing_is_not_mounted(manager, settings, tmp_path, sb, monkeypatch, kind):
    media = tmp_path.resolve() / "media" if kind == "folder" else settings.data_dir.resolve() / "storage/t/s1"
    media.mkdir(parents=True)
    wf = _wf({"kind": kind, "access": "read", **({"path": str(media)} if kind == "folder" else {})})
    await _approve(manager, wf)
    _keeps_changing(monkeypatch, media)
    [why] = await _failures(manager, wf)
    assert (why == CODE_WAITS if kind == "folder" else "keeps changing" in why) and sb.calls == []


async def test_a_folder_that_changes_after_the_gate_is_not_mounted(manager, tmp_path, sb, monkeypatch):
    """The gate passed; then the path leads elsewhere at one look and back at the next, or cannot be looked up. The other
    folder is approved with the same code, for another workflow, so no missing approval stops the mount."""
    media, other = tmp_path.resolve() / "media", tmp_path.resolve() / "other"
    media.mkdir()
    other.mkdir()
    cfg = {"kind": "folder", "path": str(media), "access": "read"}
    wf = _wf(cfg)
    await _approve(manager, _wf({**cfg, "path": str(other)}))
    await _approve(manager, wf)
    approved, real = manager._code_approved, os.path.realpath
    for away in ({0, 1}, {2, 3}, set(range(99)), "fails"):  # real_path looks twice for each answer
        looks = []

        def realpath(path, *args, **kw):
            if os.fspath(path) != str(media):
                return real(path, *args, **kw)
            looks.append(1)
            if away == "fails":
                raise OSError(errno.EINVAL, "Invalid argument", path)
            return str(other) if len(looks) - 1 in away else str(media)

        with monkeypatch.context() as m:
            def then_it_changes(*args):
                said = approved(*args)
                if args[1] == "py":
                    m.setattr(os.path, "realpath", realpath)
                return said

            m.setattr(manager, "_code_approved", then_it_changes)
            why = await _failures(manager, wf)
        assert looks and all(x.host != other for call in sb.calls for x in call["mounts"]), away
        assert why or away == {2, 3}, away
        sb.calls.clear()


def test_an_app_gets_no_folder_or_program_whose_path_keeps_changing(settings, tmp_path, monkeypatch):
    from app.nodes.builtin.app_service import mount_problem, program_problem
    from app.sandbox.paths import refused_reason
    _keeps_changing(monkeypatch, tmp_path.resolve() / "app")
    path = str(tmp_path.resolve() / "app")
    for why in (mount_problem(path, settings), program_problem(path, settings), refused_reason(path, settings)):
        assert why and "keeps changing" in why


async def test_swap_after_gate_waits(manager, settings, tmp_path, sb):
    """A folder that turns into a symlink between the gate and the mount is no longer approved."""
    media = tmp_path / "media"
    media.mkdir()
    wf = _wf({"kind": "folder", "path": str(media), "access": "read"})
    await _approve(manager, wf)
    gate = manager._gate

    async def gate_then_swap(live, nid, *a):
        out = await gate(live, nid, *a)
        if nid == "py":
            _make_symlink_to_tokens(media, settings)
        return out

    manager._gate = gate_then_swap
    assert await _failures(manager, wf) == [CODE_WAITS]
    assert sb.calls == []


async def test_workflow_applied_before_mount_waits(manager, tmp_path, sb):
    """The mounts come from the workflow at mount time, and its wires must be approved too."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    wf = _wf({"kind": "folder", "path": str(tmp_path / "a")})
    await _approve(manager, wf)
    gate = manager._gate

    async def gate_then_rewire(live, nid, *a):
        out = await gate(live, nid, *a)
        if nid == "py":
            other = wf.model_copy(deep=True)
            other.nodes[0].config["path"] = str(tmp_path / "b")
            live.workflow = other
        return out

    manager._gate = gate_then_rewire
    assert await _failures(manager, wf) == [CODE_WAITS]
    assert sb.calls == []


async def test_low_disk(manager, monkeypatch, sb):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr("shutil.disk_usage", lambda p: usage(100 * GB, 99 * GB, 1 * GB))
    wf = _wf({"kind": "managed", "access": "read-write"})
    await _approve(manager, wf)
    assert await _failures(manager, wf) == ["not enough free disk for storage media (under 2 GB free)"]
    assert sb.calls == []
    ro = _wf({"kind": "managed", "access": "read"})
    await _approve(manager, ro)
    assert await _failures(manager, ro) == []


async def test_not_configured(manager, sb):
    manager.settings = None
    wf = _wf({"kind": "managed", "access": "read-write"})
    await _approve(manager, wf)
    assert await _failures(manager, wf) == ["storage is not configured"]
    plain = Workflow(name="T", slug="t", nodes=[
        Node(id="py", type="python_code", config={"code": "result = 1", "inputs": []}),
        Node(id="goal", type="goal", config={"objective": "o"})],
        edges=[Edge(id="e2", source="py", source_port="result", target="goal", target_port="result")])
    await _approve(manager, plain)
    assert await _failures(manager, plain) == []


class FakeEnvs:
    async def ensure(self, packages):
        return sys.executable


async def test_library_node_mounts(manager, settings, tmp_path, sb):
    spec = LibrarySpec(name="x", title="X", description="d", effect="read",
                       code="assert inputs['media'] == '/storage/media'\nout = 1",
                       inputs=[{"name": "media", "type": "storage", "description": "d"}],
                       outputs=[{"name": "out"}])
    v = LibraryVersion(spec=spec, version=1, proposed_by="o", proposed_at=1.0, approved_by="o", approved_at=1.0)
    manager.registry.register_library(LibraryNodeType(v, FakeEnvs(), SecretStore(tmp_path / "s.json")))
    wf = Workflow(
        name="T", slug="t",
        nodes=[Node(id="s1", type="storage", config={"kind": "managed", "access": "read-write"}),
               Node(id="lib", type=v.type_key), Node(id="goal", type="goal", config={"objective": "o"})],
        edges=[Edge(id="e1", source="s1", source_port="files", target="lib", target_port="media"),
               Edge(id="e2", source="lib", source_port="out", target="goal", target_port="result")],
    )
    await _approve(manager, wf)
    assert await _failures(manager, wf) == []
    host = (settings.data_dir / "storage" / "t" / "s1").resolve()
    assert sb.calls[0]["mounts"] == [Mount(host, "/storage/media", True)]


# --- the growth watcher (passthrough: the code writes the host folder itself) ---

def test_cap_text():
    assert cap_text(int(0.01 * GB)) == "10 MB"
    assert cap_text(10 * GB) == "10 GB"
    assert cap_text(int(1.5 * GB)) == "1536 MB"


async def _run(code, storage, timeout=20):
    return await run_python(code, {}, ["result"], timeout, on_log=lambda m: None, cancelled=lambda: False,
                            storage=storage)


async def test_managed_over_cap_is_killed(tmp_path):
    host = tmp_path / "m"
    host.mkdir()
    code = ("import time\nopen(inputs['media'] + '/big', 'wb').write(b'x' * (3 * 1024 * 1024))\n"
            "time.sleep(20)\nresult = 1")
    m = StorageMount("media", host, "/storage/media", True, 2 * 1024 * 1024, "managed")
    started = asyncio.get_running_loop().time()
    with pytest.raises(NodeError, match=r"^storage full \(limit 2 MB\)$"):
        await _run(code, [m])
    assert asyncio.get_running_loop().time() - started < 10
    await asyncio.sleep(0)
    assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []


async def test_folder_counts_growth_only(tmp_path):
    host = tmp_path / "f"
    host.mkdir()
    (host / "old").write_bytes(b"x" * (3 * 1024 * 1024))
    code = ("import time\nopen(inputs['media'] + '/new', 'wb').write(b'x' * (1024 * 1024))\n"
            "time.sleep(1.5)\nresult = inputs['media']")
    m = StorageMount("media", host, "/storage/media", True, 2 * 1024 * 1024, "folder")
    assert await _run(code, [m]) == {"result": str(host)}
    grow = ("import time\nopen(inputs['media'] + '/more', 'wb').write(b'x' * (3 * 1024 * 1024))\n"
            "time.sleep(20)\nresult = 1")
    with pytest.raises(NodeError, match=r"storage full \(limit 2 MB\)"):
        await _run(grow, [m])


async def test_read_only_mount_is_not_watched(tmp_path):
    host = tmp_path / "r"
    host.mkdir()
    (host / "old").write_bytes(b"x" * (3 * 1024 * 1024))
    m = StorageMount("media", host, "/storage/media", False, 1024 * 1024, "managed")
    assert await _run("import time\ntime.sleep(1.5)\nresult = 1", [m]) == {"result": 1}


def test_the_size_never_follows_symlinks(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big").write_bytes(b"x" * (5 * 1024 * 1024))
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    (root / "small").write_bytes(b"x" * 100)
    (root / "big-link").symlink_to(outside / "big")
    (root / "sub" / "dir-link").symlink_to(outside)
    with Folder(root) as folder:
        assert folder.size() == 100


async def test_overshoot_then_exit_fails(tmp_path):
    """A node that writes past its cap and exits before the first check still fails."""
    host = tmp_path / "m"
    host.mkdir()
    code = "open(inputs['media'] + '/big', 'wb').write(b'x' * (3 * 1024 * 1024))\nresult = 1"
    m = StorageMount("media", host, "/storage/media", True, 2 * 1024 * 1024, "managed")
    with pytest.raises(NodeError, match=r"^storage full \(limit 2 MB\)$"):
        await _run(code, [m])
    folder = tmp_path / "f"
    folder.mkdir()
    (folder / "old").write_bytes(b"x" * (3 * 1024 * 1024))
    f = StorageMount("media", folder, "/storage/media", True, 2 * 1024 * 1024, "folder")
    assert await _run("result = 1", [f]) == {"result": 1}  # what was there before does not count
    with pytest.raises(NodeError, match=r"^storage full \(limit 2 MB\)$"):
        await _run(code.replace("/big", "/new"), [f])


async def test_managed_dir_escaping_storage_is_refused(manager, settings, sb):
    outside = settings.data_dir.parent / "elsewhere"
    outside.mkdir()
    (settings.data_dir / "storage" / "t").mkdir(parents=True)
    (settings.data_dir / "storage" / "t" / "s1").symlink_to(outside)
    wf = _wf({"kind": "managed", "access": "read-write"})
    await _approve(manager, wf)
    [err] = await _failures(manager, wf)
    assert err.startswith("storage media: ")
    assert sb.calls == []


async def test_dropped_wire_fails_the_node(manager, sb, monkeypatch):
    """A storage port whose Storage config cannot be read is not run with the raw value."""
    wf = _wf({"kind": "managed", "access": "read-write"})
    await _approve(manager, wf)
    monkeypatch.setattr("app.engine.runner.storage_wiring", lambda *a: [])
    assert await _failures(manager, wf) == ["storage media: not mounted"]
    assert sb.calls == []


async def test_a_storage_cap_raised_by_an_apply_waits_for_approval(manager, sb, tmp_path):
    """The Storage node ran with its approved cap; an apply raises it while a code node loops on."""
    release = tmp_path / "release"
    slow = (f"import os, time\nwhile not os.path.exists({str(release)!r}):\n    time.sleep(0.02)\n"
            "result = 1")

    def wf(cap):
        return Workflow(
            name="T", slug="t",
            nodes=[Node(id="s1", type="storage", config={"kind": "managed", "access": "read-write", "cap_gb": cap}),
                   Node(id="slow", type="python_code", config={"code": slow, "inputs": []}),
                   Node(id="py", type="python_code", config={"code": "result = 1", "storage": ["media"]}),
                   Node(id="goal", type="goal", config={"objective": "o"})],
            edges=[Edge(id="e1", source="s1", source_port="files", target="py", target_port="media"),
                   Edge(id="e0", source="slow", source_port="result", target="py", target_port="input"),
                   Edge(id="e2", source="py", source_port="result", target="goal", target_port="result")],
        )

    await _approve(manager, wf(10))
    rec = await manager.start(wf(10))
    for _ in range(2000):
        events = await manager.run_store.events(rec.id)
        if any(e.type == "node_finished" and e.node_id == "s1" for e in events) and \
                any(e.type == "node_started" and e.node_id == "slow" for e in events):
            break
        await asyncio.sleep(0.01)
    await manager.apply(rec.id, wf(500), "operator")
    release.write_text("go")
    for _ in range(2000):
        if not manager.is_live(rec.id):
            break
        await asyncio.sleep(0.01)
    events = await manager.run_store.events(rec.id)
    fails = [e.payload["error"] for e in events if e.type == "node_failed" and e.node_id == "py"]
    assert fails == [f"{CODE_WAITS}: Storage node s1 changed; propose it"]


async def test_code_refuses_a_storage_that_holds_a_containers_data(manager, settings, sb):
    from app.store.volumes import VolumeRecord
    manager.volumes = VolumeRecord(settings.data_dir / "volumes.json")
    manager.volumes.make("t", "s1", "inst")
    wf = _wf({"kind": "managed", "access": "read-write"})
    await _approve(manager, wf)
    assert await _failures(manager, wf) == [
        "Storage s1 holds a container's data; delete its data first to use it from code"]
    assert not (settings.data_dir / "storage" / "t" / "s1").exists()  # no empty folder made in its place
    assert sb.calls == []


async def test_code_mounts_a_storage_the_record_does_not_hold(manager, settings, sb):
    from app.store.volumes import VolumeRecord
    manager.volumes = VolumeRecord(settings.data_dir / "volumes.json")
    manager.volumes.make("t", "other", "inst")
    wf = _wf({"kind": "managed", "access": "read-write"})
    await _approve(manager, wf)
    assert await _failures(manager, wf) == []


class FakeServerFolders:
    """Writes the snapshot ensure would: one file, and a warning when given one."""

    def __init__(self, settings, warning=None):
        self.settings = settings
        self.warning = warning
        self.calls: list[tuple[str, str, int]] = []

    async def ensure(self, server, folder, cap_bytes):
        from app.deployer.folders import snapshot_dir
        self.calls.append((server, folder, cap_bytes))
        snap = snapshot_dir(self.settings, server, folder)
        (snap / "v-1").mkdir(parents=True, exist_ok=True)
        (snap / "v-1" / "embargo.yaml").write_text("active: true\n")
        (snap / "state.json").write_text(
            json.dumps({"fingerprint": {}, "fetched_at": 1.0, "warning": self.warning, "version": "v-1"}))


def _server_wf():
    wf = _wf({"kind": "server", "server": "srv", "folder": "c", "cap_gb": 1})
    wf.nodes.append(Node(id="s2", type="storage", config={"kind": "server", "server": "srv", "folder": "c",
                                                          "cap_gb": 2}))
    return wf


async def test_a_server_folder_is_snapshotted_once_and_mounted_read_only(manager, settings, sb):
    from app.deployer.folders import snapshot_dir
    manager.server_folders = FakeServerFolders(settings)
    wf = _server_wf()
    await _approve(manager, wf)
    assert await _failures(manager, wf) == []
    assert manager.server_folders.calls == [("srv", "c", 2 * GB)]  # one ensure per (server, folder)
    files = (snapshot_dir(settings, "srv", "c") / "v-1").resolve()
    assert sb.calls[0]["mounts"] == [Mount(files, "/storage/media", False)]


async def test_a_server_folder_warning_is_logged_once(manager, settings, sb):
    manager.server_folders = FakeServerFolders(
        settings, "server srv could not be reached: using the copy of 2026-11-30 14:02")
    wf = _server_wf()
    await _approve(manager, wf)
    rec = await manager.start(wf)
    for _ in range(1000):
        if not manager.is_live(rec.id):
            break
        await asyncio.sleep(0.01)
    events = await manager.run_store.events(rec.id)
    warns = [e.payload["message"] for e in events
             if e.type == "log" and e.node_id == "py" and e.payload.get("level") == "warn"]
    assert warns == ["server srv could not be reached: using the copy of 2026-11-30 14:02"]


async def test_a_server_folder_with_no_snapshot_fails_the_node(manager, settings, sb):
    wf = _server_wf()  # no server_folders: nothing fetched
    await _approve(manager, wf)
    [error] = await _failures(manager, wf)
    assert error.startswith("storage media: ")
    assert sb.calls == []


async def test_an_apply_brings_its_server_folders_up_to_date_first(manager, settings, sb, tmp_path):
    release = tmp_path / "release"
    slow = (f"import os, time\nwhile not os.path.exists({str(release)!r}):\n    time.sleep(0.02)\n"
            "result = 1")

    def wf(extra=()):
        return Workflow(
            name="T", slug="t",
            nodes=[Node(id="slow", type="python_code", config={"code": slow, "inputs": []}),
                   Node(id="goal", type="goal", config={"objective": "o"}), *extra],
            edges=[Edge(id="e2", source="slow", source_port="result", target="goal", target_port="result")],
        )

    manager.server_folders = FakeServerFolders(settings)
    await _approve(manager, wf())
    rec = await manager.start(wf())
    assert manager.server_folders.calls == []
    edited = wf([Node(id="s9", type="storage", config={"kind": "server", "server": "srv", "folder": "c"})])
    await _approve(manager, edited)
    await manager.apply(rec.id, edited, "operator")
    assert manager.server_folders.calls == [("srv", "c", 10 * GB)]
    release.write_text("go")
    for _ in range(2000):
        if not manager.is_live(rec.id):
            break
        await asyncio.sleep(0.01)


async def test_an_unapproved_server_storage_is_never_fetched(manager, settings, sb):
    manager.server_folders = FakeServerFolders(settings)
    wf = _server_wf()  # nothing approved: neither Storage may be copied here
    await _failures(manager, wf)
    assert manager.server_folders.calls == []


async def test_only_the_approved_server_storages_are_fetched_with_their_caps(manager, settings, sb):
    manager.server_folders = FakeServerFolders(settings)
    wf = _server_wf()
    await _approve(manager, wf)
    raised = wf.model_copy(deep=True)
    raised.nodes[-1].config["cap_gb"] = 50  # the Operator raises s2's cap: not approved
    raised.nodes.append(Node(id="s3", type="storage", config={"kind": "server", "server": "srv", "folder": "other"}))
    await _failures(manager, raised)
    assert manager.server_folders.calls == [("srv", "c", 1 * GB)]  # s1's approved cap; s2 and s3 skipped


async def test_an_apply_never_fetches_an_unapproved_server_storage(manager, settings, sb, tmp_path):
    release = tmp_path / "release"
    slow = (f"import os, time\nwhile not os.path.exists({str(release)!r}):\n    time.sleep(0.02)\n"
            "result = 1")
    base = Workflow(
        name="T", slug="t",
        nodes=[Node(id="slow", type="python_code", config={"code": slow, "inputs": []}),
               Node(id="goal", type="goal", config={"objective": "o"})],
        edges=[Edge(id="e2", source="slow", source_port="result", target="goal", target_port="result")],
    )
    manager.server_folders = FakeServerFolders(settings)
    await _approve(manager, base)
    rec = await manager.start(base)
    edited = base.model_copy(deep=True)
    edited.nodes.append(Node(id="s9", type="storage", config={"kind": "server", "server": "srv", "folder": "c"}))
    await manager.apply(rec.id, edited, "operator")
    assert manager.server_folders.calls == []
    release.write_text("go")
    for _ in range(2000):
        if not manager.is_live(rec.id):
            break
        await asyncio.sleep(0.01)


async def test_the_folder_of_a_node_without_code_is_the_one_that_was_checked(manager, tmp_path, monkeypatch):
    """Such a node's wires have no text of their own: only the Storage node's text guards the folder."""
    from types import SimpleNamespace

    from app.engine.runner import NodeContext
    chosen, other = tmp_path.resolve() / "chosen", tmp_path.resolve() / "other"
    chosen.mkdir()
    other.mkdir()
    wf = Workflow(name="T", slug="t", nodes=[
        Node(id="s1", type="storage", config={"kind": "folder", "path": str(chosen), "access": "read-write"}),
        Node(id="un", type="unhost", config={})],
        edges=[Edge(id="e1", source="s1", source_port="files", target="un", target_port="hosted")])
    await _approve(manager, wf)
    node_type = manager.registry.get("unhost")
    ctx = NodeContext(manager, SimpleNamespace(workflow=wf, registry=manager.registry, slug="t", run_id="r", goal=None), "un", None)
    real, n, looked = os.path.realpath, 0, True
    while looked:
        n, looks = n + 1, []

        def realpath(path, *args, **kw):
            if os.fspath(path) == str(chosen):
                looks.append(1)
                if len(looks) == n:  # the link goes just before this look
                    chosen.unlink()
                    chosen.mkdir()
            return real(path, *args, **kw)

        chosen.rmdir()
        chosen.symlink_to(other)
        with monkeypatch.context() as m:
            m.setattr(os.path, "realpath", realpath)
            try:
                assert [str(x.host) for x in ctx.storage_mounts(node_type, node_type.Config())] == [str(chosen)], n
            except NodeError:
                pass
        looked = len(looks) >= n
        if chosen.is_symlink():
            chosen.unlink()
            chosen.mkdir()
    assert n > 1
