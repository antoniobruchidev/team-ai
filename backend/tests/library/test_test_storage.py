"""A test's Storage: a named port reads a real Storage folder read-only, every other port gets scratch."""
from pathlib import Path

import pytest

from app.config import Settings
from app.engine.graph import Node, Workflow
from app.library.spec import LibrarySpec
from app.library.test_storage import (
    SCRATCH_CAP_GB, SCRATCH_LIST_MAX, StorageRead, resolve_storage, scratch_listing,
)
from app.library.tester import TestError
from app.nodes.base import StorageMount
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry

GB = 1024 ** 3


class Gate:
    """Approves exactly the texts it was given."""

    def __init__(self, texts=()):
        self.texts = set(texts)

    def is_approved(self, text):
        return text in self.texts


@pytest.fixture
def settings(tmp_path):
    (tmp_path / "tokens").mkdir()
    return Settings(data_dir=tmp_path / "data", tokens_dir=tmp_path / "tokens")


@pytest.fixture
def registry():
    r = Registry()
    register_builtin(r)
    return r


def _spec(*ports):
    return LibrarySpec(name="x", title="X", description="d", effect="read", code="out = 1",
                       inputs=[{"name": p, "type": "storage", "description": "d"} for p in ports]
                       + [{"name": "q", "type": "text", "description": "d"}],
                       outputs=[{"name": "out"}])


def _wf(storage_cfg, title="Photos"):
    return Workflow(name="T", slug="t", nodes=[Node(id="s1", type="storage", title=title, config=storage_cfg)], edges=[])


def _approved(registry, wf):
    texts = []
    for n in wf.nodes:
        t = registry.get(n.type)
        texts += t.code_texts(registry.parse_config(n.type, n.config))
    return Gate(texts)


def _resolve(spec, named, wf, registry, settings, gate, tmp_path):
    return resolve_storage(ports=[p.name for p in spec.inputs if p.type == "storage"], named=named, workflow=wf, registry=registry, settings=settings,
                           code_gate=gate, scratch_root=tmp_path / "scratch", title=spec.title)


def test_a_named_port_reads_the_real_folder_read_only(registry, settings, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    wf = _wf({"kind": "folder", "path": str(media), "access": "read-write", "cap_gb": 3})
    mounts, reads = _resolve(_spec("media"), {"media": "s1"}, wf, registry, settings,
                             _approved(registry, wf), tmp_path)
    assert mounts == [StorageMount("media", media.resolve(), "/storage/media", False, 3 * GB, "folder",
                                   storage_id="s1")]
    assert mounts[0].writable is False
    assert reads == [StorageRead(port="media", storage_id="s1", title="Photos", kind="folder")]


def test_a_named_managed_port_reads_the_managed_folder(registry, settings, tmp_path):
    wf = _wf({"kind": "managed", "access": "read-write"}, title="")
    mounts, reads = _resolve(_spec("media"), {"media": "s1"}, wf, registry, settings,
                             _approved(registry, wf), tmp_path)
    [m] = mounts
    assert m.host == (settings.data_dir / "storage" / "t" / "s1").resolve()
    assert (m.writable, m.kind, m.inside) == (False, "managed", "/storage/media")
    assert reads == [StorageRead(port="media", storage_id="s1", title="s1", kind="managed")]


def test_an_unnamed_port_gets_a_scratch_folder_with_the_scratch_cap(registry, settings, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    wf = _wf({"kind": "folder", "path": str(media), "access": "read"})
    mounts, reads = _resolve(_spec("media", "out_dir"), {"media": "s1"}, wf, registry, settings,
                             _approved(registry, wf), tmp_path)
    scratch = [m for m in mounts if m.port == "out_dir"]
    assert scratch == [StorageMount("out_dir", (tmp_path / "scratch" / "out_dir").resolve(), "/storage/out_dir",
                                    True, SCRATCH_CAP_GB * GB, "managed")]
    assert (tmp_path / "scratch/out_dir").is_dir()
    assert SCRATCH_CAP_GB == 1
    assert [r.port for r in reads] == ["media"]


def test_no_named_ports_gives_scratch_only(registry, settings, tmp_path):
    mounts, reads = _resolve(_spec("a", "b"), {}, Workflow(name="T", slug="t", nodes=[], edges=[]), registry,
                             settings, Gate(), tmp_path)
    assert [(m.port, m.writable) for m in mounts] == [("a", True), ("b", True)]
    assert reads == []


def test_an_unknown_port_or_node_is_refused(registry, settings, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    wf = Workflow(name="T", slug="t", nodes=[
        Node(id="s1", type="storage", config={"kind": "folder", "path": str(media)}),
        Node(id="py", type="python_code", config={"code": "result = 1", "inputs": []})], edges=[])
    gate = _approved(registry, wf)
    with pytest.raises(TestError) as e:
        _resolve(_spec("media"), {"photos": "s1"}, wf, registry, settings, gate, tmp_path)
    assert str(e.value) == "X has no Storage port photos"
    with pytest.raises(TestError) as e:  # a port that is not a storage port
        _resolve(_spec("media"), {"q": "s1"}, wf, registry, settings, gate, tmp_path)
    assert str(e.value) == "X has no Storage port q"
    with pytest.raises(TestError) as e:
        _resolve(_spec("media"), {"media": "nope"}, wf, registry, settings, gate, tmp_path)
    assert str(e.value) == "nope is not a Storage node of this workflow"
    with pytest.raises(TestError) as e:  # a node of the workflow that is not a Storage node
        _resolve(_spec("media"), {"media": "py"}, wf, registry, settings, gate, tmp_path)
    assert str(e.value) == "py is not a Storage node of this workflow"
    assert not (tmp_path / "scratch").exists()


def test_an_unapproved_storage_node_is_refused(registry, settings, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    wf = _wf({"kind": "folder", "path": str(media), "access": "read"})
    with pytest.raises(TestError) as e:
        _resolve(_spec("media"), {"media": "s1"}, wf, registry, settings, Gate(), tmp_path)
    assert str(e.value) == "code waits for the owner's approval: Storage node s1 changed; propose it"
    with pytest.raises(TestError):
        _resolve(_spec("media"), {"media": "s1"}, wf, registry, settings, None, tmp_path)


def test_a_folder_swapped_for_a_symlink_is_refused(registry, settings, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    wf = _wf({"kind": "folder", "path": str(media), "access": "read"})
    gate = _approved(registry, wf)  # the owner approved the real folder
    media.rmdir()
    media.symlink_to(settings.tokens_dir)
    with pytest.raises(TestError) as e:
        _resolve(_spec("media"), {"media": "s1"}, wf, registry, settings, gate, tmp_path)
    assert "Storage node s1 changed" in str(e.value)
    # Approved as it is now, the runner's folder checks still refuse it.
    with pytest.raises(TestError) as e:
        _resolve(_spec("media"), {"media": "s1"}, wf, registry, settings, _approved(registry, wf), tmp_path)
    assert str(e.value) == "storage media: this folder holds the harness tokens"


def test_a_managed_folder_leading_outside_storage_is_refused(registry, settings, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (settings.data_dir / "storage" / "t").mkdir(parents=True)
    (settings.data_dir / "storage" / "t" / "s1").symlink_to(outside)
    wf = _wf({"kind": "managed", "access": "read"})
    with pytest.raises(TestError) as e:
        _resolve(_spec("media"), {"media": "s1"}, wf, registry, settings, _approved(registry, wf), tmp_path)
    assert str(e.value) == "storage media: the managed folder leads outside the storage folder"


def test_scratch_listing_lists_written_files_and_caps_the_list(tmp_path):
    a, b, real = tmp_path / "a", tmp_path / "b", tmp_path / "real"
    for d in (a, b, real):
        d.mkdir()
    (a / "sub").mkdir()
    (a / "sub" / "x.txt").write_text("hello")
    (a / "y.bin").write_bytes(b"12")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret").write_text("s" * 100)
    (a / "link").symlink_to(tmp_path / "outside")  # never followed
    for i in range(SCRATCH_LIST_MAX + 5):
        (b / f"f{i:03}").write_text("")
    (real / "kept").write_text("k")
    mounts = [StorageMount("a", a, "/storage/a", True, GB),
              StorageMount("b", b, "/storage/b", True, GB),
              StorageMount("real", real, "/storage/real", False, GB, "folder")]
    out = scratch_listing(mounts)
    assert set(out) == {"a", "b"}
    names = [e["name"] for e in out["a"]]
    assert names == ["link", "sub/x.txt", "y.bin"]
    assert {"name": "sub/x.txt", "size": 5} in out["a"]
    assert {"name": "y.bin", "size": 2} in out["a"]
    assert len(out["b"]) == SCRATCH_LIST_MAX + 1
    assert out["b"][0] == {"name": "f000", "size": 0}
    assert out["b"][-1] == {"more": 5}


@pytest.mark.parametrize("mac", [False, True])
def test_a_scratch_folder_the_node_locked_is_removed_completely(tmp_path, monkeypatch, mac):
    from app.library import test_storage
    from app.library.test_storage import remove_scratch

    if mac:  # it has no /proc
        monkeypatch.setattr(test_storage, "MAC", True)
        monkeypatch.setattr(test_storage, "_unlock", None)
    elif not Path("/proc/self/fd").is_dir():
        pytest.skip("needs /proc")
    root = tmp_path / "scratch"
    locked = root / "frames" / "locked"
    locked.mkdir(parents=True)
    (locked / "a.png").write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("k")
    outside.chmod(0o500)
    (root / "frames" / "link").symlink_to(outside)  # never followed
    locked.chmod(0o000)
    (root / "frames").chmod(0o500)
    try:
        remove_scratch(root)
        assert not root.exists()
        assert (outside / "keep").exists() and (outside.stat().st_mode & 0o777) == 0o500
    finally:
        outside.chmod(0o700)
    remove_scratch(root)  # nothing there: nothing to do


def test_removing_the_scratch_root_never_changes_the_folder_around_it(tmp_path, monkeypatch):
    import os

    from app.library.test_storage import remove_scratch

    around = tmp_path / "data"
    root = around / "test-scratch"
    (root / "1").mkdir(parents=True)
    around.chmod(0o750)  # shared with the Operator's user: must stay as it is
    real = os.rmdir
    failed = []

    def rmdir(p, *a, **k):
        if os.fspath(p) == str(root) and not failed:
            failed.append(p)
            raise PermissionError(13, "denied", str(p))
        return real(p, *a, **k)

    monkeypatch.setattr(os, "rmdir", rmdir)
    remove_scratch(root)
    assert failed and not root.exists()
    assert (around.stat().st_mode & 0o777) == 0o750


def test_a_storage_that_holds_a_containers_data_is_refused_and_no_folder_is_made(registry, settings, tmp_path):
    from app.store.volumes import VolumeRecord
    record = VolumeRecord(tmp_path / "volumes.json")
    record.make("t", "s1", "inst")
    wf = _wf({"kind": "managed", "access": "read-write"}, title="")
    with pytest.raises(TestError, match="Storage s1 holds a container's data; delete its data first to use it from code"):
        resolve_storage(ports=["media"], named={"media": "s1"}, workflow=wf, registry=registry, settings=settings,
                        code_gate=_approved(registry, wf), scratch_root=tmp_path / "scratch", title="X",
                        volumes=record)
    assert not (settings.data_dir / "storage" / "t" / "s1").exists()


# --- a Storage on a server folder ----------------------------------------------


def _server_wf(**over):
    return _wf({"kind": "server", "server": "srv", "folder": "c", "cap_gb": 2, **over})


def _snapshot(settings, version="v-1"):
    import json

    from app.deployer.folders import snapshot_dir
    snap = snapshot_dir(settings, "srv", "c")
    (snap / version).mkdir(parents=True)
    (snap / version / "embargo.yaml").write_text("active: true\n")
    (snap / "state.json").write_text(json.dumps({"fingerprint": {}, "fetched_at": 1.0, "warning": None,
                                                 "version": version}))
    return snap / version


def test_a_named_server_storage_reads_its_copy_read_only(registry, settings, tmp_path):
    files = _snapshot(settings)
    wf = _server_wf()
    mounts, reads = _resolve(_spec("media"), {"media": "s1"}, wf, registry, settings,
                             _approved(registry, wf), tmp_path)
    assert mounts == [StorageMount("media", files.resolve(), "/storage/media", False, 2 * GB, "server",
                                   storage_id="s1")]
    assert reads == [StorageRead(port="media", storage_id="s1", title="Photos", kind="server")]


def test_a_server_storage_never_fetched_says_to_run_the_workflow_first(registry, settings, tmp_path):
    wf = _server_wf()
    with pytest.raises(TestError, match="^storage media: server srv has no copy of folder c yet: "
                                        "run the workflow once first$"):
        _resolve(_spec("media"), {"media": "s1"}, wf, registry, settings, _approved(registry, wf), tmp_path)


class Folders:
    def __init__(self, settings):
        self.settings = settings
        self.calls = []

    async def ensure(self, server, folder, cap):
        self.calls.append((server, folder, cap))
        _snapshot(self.settings)


async def test_ensure_fetches_only_the_approved_named_server_storages(registry, settings, tmp_path):
    from app.library.test_storage import ensure_server_folders
    wf = _server_wf()
    wf.nodes.append(Node(id="s2", type="storage", config={"kind": "server", "server": "srv", "folder": "d"}))
    wf.nodes.append(Node(id="s3", type="storage", config={"kind": "server", "server": "srv", "folder": "e"}))
    gate = _approved(registry, wf)
    wf.nodes[2].config["cap_gb"] = 50  # s3 changed after approval
    folders = Folders(settings)
    await ensure_server_folders({"media": "s1", "other": "s3"}, wf, registry, gate, folders)
    assert folders.calls == [("srv", "c", 2 * GB)]  # s2 is not named; s3 is not approved
    await ensure_server_folders({"media": "s1"}, wf, registry, None, folders)
    assert len(folders.calls) == 1  # no gate approves nothing
