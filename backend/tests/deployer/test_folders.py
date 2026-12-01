"""A Storage on a server folder runs against a local snapshot: fetched when the folder changed,
kept with a warning when the server cannot be reached, removed when the folder is no longer
listed or the archive is refused."""

import io
import json
import tarfile
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.deployer import servers
from app.deployer.folders import ServerFolders, snapshot_dir
from app.deployer.transport import Result, TransportError
from app.store.runs import RunStore


def _tar(files: dict[str, bytes], extra=()) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for info in extra:
            tar.addfile(info, io.BytesIO(b"x" * info.size) if info.isfile() else None)
    return buf.getvalue()


class FakeTransport:
    """folderinfo answers `info`; folderget writes `files` as a tar. `down` makes both fail as an
    unreachable server does."""

    def __init__(self):
        self.files = {"embargo.yaml": b"active: true\n"}
        self.extra = ()
        self.info = {"files": 1, "bytes": 13, "newest": 100.0, "skipped": 0}
        self.down = False
        self.refuse: str | None = None
        self.cut: int | None = None  # folderget's archive ends after this many bytes
        self.fail_midway = False  # folderget writes part of the archive, then fails as fetch does
        self.requests: list[dict] = []
        self.fetches = 0

    async def run(self, verb, stdin=b"", timeout=600):
        if self.down:
            raise TransportError("could not reach 192.168.1.10:22: Connection refused")
        assert verb == ["folderinfo"]
        self.requests.append(json.loads(stdin))
        if self.refuse:
            return Result(2, json.dumps({"error": self.refuse}).encode(), b"")
        return Result(0, json.dumps(self.info).encode(), b"")

    async def fetch(self, verb, stdin, dest, cap, timeout=1800):
        if self.down:
            raise TransportError("could not reach 192.168.1.10:22: Connection refused")
        assert verb == ["folderget"]
        self.requests.append(json.loads(stdin))
        self.fetches += 1
        data = _tar(self.files, self.extra)
        if self.fail_midway:
            dest.write_bytes(data[:700])
            dest.unlink()
            raise TransportError("could not reach 192.168.1.10:22: Connection reset")
        dest.write_bytes(data if self.cut is None else data[:self.cut])


@pytest.fixture
async def state(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    (tmp_path / "tokens").mkdir()
    st = SimpleNamespace(run_store=store,
                         settings=Settings(data_dir=tmp_path / "data", tokens_dir=tmp_path / "tokens"))
    await store.deploy_server_put({"name": "srv", "address": "192.168.1.10", "port": 22, "state": "connected",
                                   "helper": 3, "created_at": 1.0})
    await store.deploy_server_folder_put("srv", {"name": "content", "path": "/srv/content"})
    yield st
    await store.close()


@pytest.fixture
def fake_transport(monkeypatch):
    t = FakeTransport()

    async def transport_for(st, name):
        return t

    monkeypatch.setattr(servers, "transport_for", transport_for)
    return t


def _state_json(state) -> dict:
    return json.loads((snapshot_dir(state.settings, "srv", "content") / "state.json").read_text())


def _files(state):
    return snapshot_dir(state.settings, "srv", "content") / "files"


async def test_first_use_fetches_and_unpacks(state, fake_transport):
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert (snapshot_dir(state.settings, "srv", "content") / "files" / "embargo.yaml").read_text() == "active: true\n"
    assert fake_transport.requests[0] == {"path": "/srv/content", "cap": 10**9}
    st = _state_json(state)
    assert st["warning"] is None and st["fingerprint"]["bytes"] == 13
    assert (_files(state) / "embargo.yaml").stat().st_mode & 0o777 == 0o644


async def test_same_fingerprint_fetches_nothing(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    await folders.ensure("srv", "content", 10**9)
    assert fake_transport.fetches == 1


async def test_changed_fingerprint_replaces_the_copy(state, fake_transport):
    folders = ServerFolders(state)
    fake_transport.files = {"embargo.yaml": b"active: true\n", "old.txt": b"gone soon"}
    await folders.ensure("srv", "content", 10**9)
    assert (_files(state) / "old.txt").exists()
    fake_transport.files = {"embargo.yaml": b"active: false\n"}
    fake_transport.info = {**fake_transport.info, "newest": 200.0}
    await folders.ensure("srv", "content", 10**9)
    assert fake_transport.fetches == 2
    assert not (_files(state) / "old.txt").exists()
    assert (_files(state) / "embargo.yaml").read_text() == "active: false\n"
    assert not (snapshot_dir(state.settings, "srv", "content") / "files.new").exists()


async def test_unreachable_keeps_the_copy_and_warns(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    fake_transport.down = True
    await folders.ensure("srv", "content", 10**9)
    assert (_files(state) / "embargo.yaml").exists()
    assert _state_json(state)["warning"].startswith("server srv could not be reached: using the copy of ")
    fake_transport.down = False  # reached again: the warning goes
    await folders.ensure("srv", "content", 10**9)
    assert _state_json(state)["warning"] is None
    assert fake_transport.fetches == 1


async def test_unreachable_with_no_copy_is_an_error(state, fake_transport):
    fake_transport.down = True
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert _state_json(state)["error"].startswith("server srv could not be reached")
    assert not _files(state).exists()


async def test_old_helper_says_run_setup_again(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    await state.run_store.deploy_server_update("srv", helper=2)
    await folders.ensure("srv", "content", 10**9)
    assert "run its setup step again" in _state_json(state)["warning"]
    assert (_files(state) / "embargo.yaml").exists()
    assert fake_transport.requests == fake_transport.requests[:2]  # nothing asked of an old helper


async def test_old_helper_with_no_copy_is_an_error(state, fake_transport):
    await state.run_store.deploy_server_update("srv", helper=2)
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert _state_json(state)["error"] == "server srv: run its setup step again to read folders"
    assert fake_transport.requests == []


async def test_a_folder_no_longer_listed_removes_the_copy(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    await state.run_store.deploy_server_folder_delete("srv", "content")
    await folders.ensure("srv", "content", 10**9)
    assert not _files(state).exists()
    assert "no folder content" in _state_json(state)["error"]


async def test_a_server_no_longer_listed_removes_the_copy(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    await state.run_store.deploy_server_delete("srv")
    await folders.ensure("srv", "content", 10**9)
    assert not _files(state).exists()
    assert "error" in _state_json(state)


async def test_a_helper_refusal_removes_the_copy(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    fake_transport.refuse = "the folder is 20 bytes, over the cap of 10"
    await folders.ensure("srv", "content", 10)
    assert not _files(state).exists()
    assert _state_json(state)["error"] == "server srv: the folder is 20 bytes, over the cap of 10"


@pytest.mark.parametrize("member", ["../x", "/abs", "a/../../x", "link"])
async def test_archive_members_that_escape_are_refused(state, fake_transport, member):
    info = tarfile.TarInfo(member)
    if member == "link":
        info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
    else:
        info.size = 1
    fake_transport.extra = (info,)
    await ServerFolders(state).ensure("srv", "content", 10**9)
    snap = snapshot_dir(state.settings, "srv", "content")
    assert "is not allowed" in _state_json(state)["error"]
    assert not _files(state).exists() and not (snap / "files.new").exists()
    assert not (state.settings.data_dir / "server-folders" / "x").exists()
    assert sorted(p.name for p in snap.iterdir()) == ["state.json"]


async def test_over_the_cap_while_unpacking_is_refused(state, fake_transport):
    fake_transport.files = {"a.bin": b"a" * 600, "b.bin": b"b" * 600}
    await ServerFolders(state).ensure("srv", "content", 1000)
    assert "over its cap of 1000 bytes" in _state_json(state)["error"]
    snap = snapshot_dir(state.settings, "srv", "content")
    assert sorted(p.name for p in snap.iterdir()) == ["state.json"]


def test_snapshot_dir_refuses_names_that_are_not_slugs(state):
    assert snapshot_dir(state.settings, "srv", "content") == state.settings.data_dir / "server-folders" / "srv" / "content"
    for server, folder in [("srv", "../storage"), ("../x", "content"), ("srv", "a\n"), ("srv", "")]:
        with pytest.raises(ValueError):
            snapshot_dir(state.settings, server, folder)


async def test_a_fetch_failing_midway_keeps_the_old_copy(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    before = _state_json(state)
    fake_transport.files = {"embargo.yaml": b"active: false\n"}
    fake_transport.info = {**fake_transport.info, "newest": 200.0}
    fake_transport.fail_midway = True
    await folders.ensure("srv", "content", 10**9)
    assert (_files(state) / "embargo.yaml").read_text() == "active: true\n"
    after = _state_json(state)
    assert after["warning"].startswith("server srv could not be reached: using the copy of ")
    assert {**after, "warning": None} == before
    snap = snapshot_dir(state.settings, "srv", "content")
    assert sorted(p.name for p in snap.iterdir()) == ["files", "state.json"]


async def test_an_archive_cut_at_a_member_boundary_is_a_transport_failure(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    fake_transport.files = {"a.txt": b"a" * 600, "b.txt": b"b"}
    fake_transport.info = {**fake_transport.info, "newest": 200.0}
    fake_transport.cut = 512 + 1024  # a.txt's header and its two data blocks: no b.txt, no end blocks
    await folders.ensure("srv", "content", 10**9)
    assert (_files(state) / "embargo.yaml").read_text() == "active: true\n"
    assert not (_files(state) / "a.txt").exists()
    assert _state_json(state)["warning"].startswith("server srv could not be reached")
    snap = snapshot_dir(state.settings, "srv", "content")
    assert sorted(p.name for p in snap.iterdir()) == ["files", "state.json"]


async def test_an_archive_cut_with_no_copy_is_an_error(state, fake_transport):
    fake_transport.cut = 512 + 512  # embargo.yaml whole, then nothing
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert _state_json(state)["error"] == "server srv could not be reached: the folder's archive ended early"
    assert not _files(state).exists()
