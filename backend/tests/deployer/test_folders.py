"""A Storage on a server folder runs against a local snapshot: fetched when the folder changed,
kept with a warning when the server cannot be reached, removed when the folder is no longer
listed or the archive is refused."""

import asyncio
import io
import json
import tarfile
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.deployer import servers
from app.deployer.folders import ServerFolders, current_version, forget, snapshot_dir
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
        self.paused: dict[str, asyncio.Event] = {}  # verb -> set once the verb is waiting
        self.release: dict[str, asyncio.Event] = {}  # verb -> the verb answers once this is set
        self.requests: list[dict] = []
        self.fetches = 0

    def pause(self, verb):
        self.paused[verb], self.release[verb] = asyncio.Event(), asyncio.Event()

    async def _gate(self, verb):
        if verb in self.release:
            self.paused[verb].set()
            await self.release[verb].wait()

    async def run(self, verb, stdin=b"", timeout=600):
        if self.down:
            raise TransportError("could not reach 192.168.1.10:22: Connection refused")
        assert verb == ["folderinfo"]
        await self._gate("folderinfo")
        self.requests.append(json.loads(stdin))
        if self.refuse:
            return Result(2, json.dumps({"error": self.refuse}).encode(), b"")
        return Result(0, json.dumps(self.info).encode(), b"")

    async def fetch(self, verb, stdin, dest, cap, timeout=1800):
        if self.down:
            raise TransportError("could not reach 192.168.1.10:22: Connection refused")
        assert verb == ["folderget"]
        await self._gate("folderget")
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
    """The version state.json names (a path that does not exist when it names none)."""
    snap = snapshot_dir(state.settings, "srv", "content")
    return current_version(snap) or snap / "no-version"


def _on_disk(state) -> list[str]:
    snap = snapshot_dir(state.settings, "srv", "content")
    return sorted(p.name for p in snap.iterdir()) if snap.is_dir() else []


async def test_first_use_fetches_and_unpacks(state, fake_transport):
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert (_files(state) / "embargo.yaml").read_text() == "active: true\n"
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
    assert len(_on_disk(state)) == 3  # the new version, the one it replaced, state.json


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
    assert len(fake_transport.requests) == 2  # the first ensure's folderinfo and folderget only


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
    assert _state_json(state)["error"] == "server srv: folder content: the folder is 20 bytes, over the cap of 10"


@pytest.mark.parametrize("refusal, reason", [
    ("/srv/content: not a directory", "not a directory"),
    ("/srv/content: /etc is a system folder", "/etc is a system folder"),
    ("/real/content: cannot be opened (Too many levels of symbolic links)",
     "cannot be opened (Too many levels of symbolic links)"),  # the path the helper resolved it to
    ("cannot read /srv/content now", "cannot read folder content now"),
])
async def test_a_refusal_never_carries_the_folders_path(state, fake_transport, refusal, reason):
    fake_transport.refuse = refusal
    await ServerFolders(state).ensure("srv", "content", 10**9)
    error = _state_json(state)["error"]
    assert error == f"server srv: folder content: {reason}"
    assert "/srv/content" not in error


async def test_a_transport_error_naming_the_path_never_carries_it(state, fake_transport, monkeypatch):
    async def run(verb, stdin=b"", timeout=600):
        raise TransportError("the deploy command failed on /srv/content")
    monkeypatch.setattr(fake_transport, "run", run)
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert "/srv/content" not in _state_json(state)["error"]


@pytest.mark.parametrize("answer", [
    Result(0, b"not json", b""),
    Result(0, json.dumps(["files"]).encode(), b""),
    Result(0, json.dumps({"files": 1}).encode(), b""),
    Result(0, json.dumps({"files": "1", "bytes": 13, "newest": 1.0, "skipped": 0}).encode(), b""),
    Result(1, b"", b"Traceback ..."),
])
async def test_a_garbled_fingerprint_keeps_the_copy(state, fake_transport, monkeypatch, answer):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)

    async def run(verb, stdin=b"", timeout=600):
        return answer
    monkeypatch.setattr(fake_transport, "run", run)
    await folders.ensure("srv", "content", 10**9)
    assert (_files(state) / "embargo.yaml").exists()
    assert "the folder's fingerprint could not be read" in _state_json(state)["warning"]
    assert "error" not in _state_json(state)


async def test_a_garbled_fingerprint_with_no_copy_is_an_error_not_a_refusal(state, fake_transport, monkeypatch):
    async def run(verb, stdin=b"", timeout=600):
        return Result(0, b"garbage", b"")
    monkeypatch.setattr(fake_transport, "run", run)
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert _state_json(state)["error"] == "server srv could not be reached: the folder's fingerprint could not be read"


async def test_skipped_entries_warn_on_every_run_until_none_are(state, fake_transport):
    folders = ServerFolders(state)
    fake_transport.info = {**fake_transport.info, "skipped": 3}
    await folders.ensure("srv", "content", 10**9)
    skipped = "folder content: 3 entries were not copied (links, special or unreadable files)"
    assert _state_json(state)["warning"] == skipped
    await folders.ensure("srv", "content", 10**9)  # unchanged: still warned
    assert _state_json(state)["warning"] == skipped and fake_transport.fetches == 1
    fake_transport.down = True  # the copy kept: both warnings
    await folders.ensure("srv", "content", 10**9)
    warning = _state_json(state)["warning"]
    assert warning.startswith("server srv could not be reached: using the copy of ") and warning.endswith(
        "; " + skipped)
    fake_transport.down = False
    fake_transport.info = {**fake_transport.info, "skipped": 0}
    await folders.ensure("srv", "content", 10**9)
    assert _state_json(state)["warning"] is None


@pytest.mark.parametrize("member", ["../x", "/abs", "a/../../x", "link", "hard", "chr", "fifo"])
async def test_archive_members_that_escape_are_refused(state, fake_transport, member):
    info = tarfile.TarInfo(member)
    if member == "link":
        info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
    elif member == "hard":
        info.type, info.linkname = tarfile.LNKTYPE, "embargo.yaml"
    elif member == "chr":
        info.type, info.devmajor, info.devminor = tarfile.CHRTYPE, 1, 3
    elif member == "fifo":
        info.type = tarfile.FIFOTYPE
    else:
        info.size = 1
    fake_transport.extra = (info,)
    await ServerFolders(state).ensure("srv", "content", 10**9)
    snap = snapshot_dir(state.settings, "srv", "content")
    assert "is not allowed" in _state_json(state)["error"]
    assert not _files(state).exists()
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
    kept = before["version"]
    fake_transport.files = {"embargo.yaml": b"active: false\n"}
    fake_transport.info = {**fake_transport.info, "newest": 200.0}
    fake_transport.fail_midway = True
    await folders.ensure("srv", "content", 10**9)
    assert (_files(state) / "embargo.yaml").read_text() == "active: true\n"
    after = _state_json(state)
    assert after["warning"].startswith("server srv could not be reached: using the copy of ")
    assert {**after, "warning": None} == before
    assert _on_disk(state) == ["state.json", kept]


async def test_an_archive_cut_at_a_member_boundary_is_a_transport_failure(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    kept = _state_json(state)["version"]
    fake_transport.files = {"a.txt": b"a" * 600, "b.txt": b"b"}
    fake_transport.info = {**fake_transport.info, "newest": 200.0}
    fake_transport.cut = 512 + 1024  # a.txt's header and its two data blocks: no b.txt, no end blocks
    await folders.ensure("srv", "content", 10**9)
    assert (_files(state) / "embargo.yaml").read_text() == "active: true\n"
    assert not (_files(state) / "a.txt").exists()
    assert _state_json(state)["warning"].startswith("server srv could not be reached")
    assert _on_disk(state) == ["state.json", kept]


async def test_an_archive_cut_with_no_copy_is_an_error(state, fake_transport):
    fake_transport.cut = 512 + 512  # embargo.yaml whole, then nothing
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert _state_json(state)["error"] == "server srv could not be reached: the folder's archive ended early"
    assert not _files(state).exists()


@pytest.mark.parametrize("cut", [512 + 512, 512 + 1024])  # inside a.txt's data, on a 512-byte boundary
async def test_an_archive_cut_inside_a_member_is_a_transport_failure(state, fake_transport, cut):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    kept = _state_json(state)["version"]
    fake_transport.files = {"a.txt": b"a" * 1500}
    fake_transport.info = {**fake_transport.info, "newest": 200.0}
    fake_transport.cut = cut
    await folders.ensure("srv", "content", 10**9)
    assert (_files(state) / "embargo.yaml").read_text() == "active: true\n"
    assert _state_json(state)["warning"].startswith("server srv could not be reached")
    assert _on_disk(state) == ["state.json", kept]  # nothing was unpacked


async def test_a_refresh_leaves_the_previous_version_readable(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    first = _files(state)  # what a node mounted before the refresh
    fake_transport.files = {"embargo.yaml": b"active: false\n"}
    fake_transport.info = {**fake_transport.info, "newest": 200.0}
    await folders.ensure("srv", "content", 10**9)
    assert _files(state) != first
    assert (first / "embargo.yaml").read_text() == "active: true\n"
    assert (_files(state) / "embargo.yaml").read_text() == "active: false\n"
    assert _state_json(state)["previous"] == first.name


async def test_a_second_refresh_removes_the_oldest(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    first = _files(state)
    for newest in (200.0, 300.0):
        fake_transport.info = {**fake_transport.info, "newest": newest}
        await folders.ensure("srv", "content", 10**9)
    st = _state_json(state)
    assert not first.exists()
    assert _on_disk(state) == sorted([st["previous"], st["version"], "state.json"])
    assert st["previous"] < st["version"]


async def test_a_crashed_refresh_is_cleaned_at_the_next_ensure(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    snap = snapshot_dir(state.settings, "srv", "content")
    (snap / "fetch.tar").write_bytes(b"half")
    (snap / "v-99999999999999999999").mkdir()
    (snap / "v-99999999999999999999" / "half.txt").write_text("x")
    await folders.ensure("srv", "content", 10**9)  # same fingerprint: nothing fetched
    assert _on_disk(state) == ["state.json", _state_json(state)["version"]]


async def test_a_name_collision_in_the_archive_is_a_refused_archive(state, fake_transport):
    clash = tarfile.TarInfo("embargo.yaml/inner")
    clash.size = 1
    fake_transport.extra = (clash,)
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert "collides with another" in _state_json(state)["error"]
    assert _on_disk(state) == ["state.json"]


async def test_forget_removes_the_copy(state, fake_transport):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    forget(state.settings, "srv", "content")
    assert _state_json(state) == {"error": "server srv has no folder content"}
    assert _on_disk(state) == ["state.json"]
    await folders.ensure("srv", "content", 10**9)  # still listed: fetched again
    forget(state.settings, "srv")
    assert _on_disk(state) == ["state.json"] and "error" in _state_json(state)
    forget(state.settings, "srv", "../x")  # not a folder name: nothing happens


LONG = "d/" + "n" * 148  # over 100 characters: sent behind a ././@LongLink header


@pytest.mark.parametrize("cut", [1536, 2048, 2560])  # after the LongLink header, after its data, in the member
async def test_an_archive_cut_around_a_long_name_is_a_transport_failure(state, fake_transport, cut):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    kept = _state_json(state)["version"]
    fake_transport.files = {"a.txt": b"a" * 10, LONG: b"b" * 1000}
    fake_transport.info = {**fake_transport.info, "newest": 200.0}
    fake_transport.cut = cut
    await folders.ensure("srv", "content", 10**9)
    assert (_files(state) / "embargo.yaml").read_text() == "active: true\n"
    assert _state_json(state)["warning"].startswith("server srv could not be reached")
    assert _on_disk(state) == ["state.json", kept]


async def test_a_long_name_unpacks_whole(state, fake_transport):
    fake_transport.files = {LONG: b"b" * 1000}
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert (_files(state) / LONG).read_bytes() == b"b" * 1000


@pytest.mark.parametrize("verb", ["folderinfo", "folderget"])
async def test_a_forget_during_a_refresh_leaves_no_copy(state, fake_transport, verb):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    fake_transport.info = {**fake_transport.info, "newest": 200.0}
    fake_transport.pause(verb)
    running = asyncio.create_task(folders.ensure("srv", "content", 10**9))
    await fake_transport.paused[verb].wait()
    await state.run_store.deploy_server_folder_delete("srv", "content")  # as the route does, then forget
    forgetting = asyncio.create_task(folders.forget("srv", "content"))
    await asyncio.sleep(0.05)
    assert not forgetting.done()  # it waits for the refresh running now
    fake_transport.release[verb].set()
    await asyncio.gather(running, forgetting)
    assert _state_json(state) == {"error": "server srv has no folder content"}
    assert _on_disk(state) == ["state.json"]
    assert not _files(state).exists()


@pytest.mark.parametrize("verb", ["folderinfo", "folderget"])
async def test_a_path_change_during_a_refresh_leaves_no_copy(state, fake_transport, verb):
    folders = ServerFolders(state)
    await folders.ensure("srv", "content", 10**9)
    fake_transport.info = {**fake_transport.info, "newest": 200.0}
    fake_transport.pause(verb)
    running = asyncio.create_task(folders.ensure("srv", "content", 10**9))
    await fake_transport.paused[verb].wait()
    await state.run_store.deploy_server_folder_put("srv", {"name": "content", "path": "/srv/other"})
    fake_transport.release[verb].set()
    await running  # no forget: the refresh sees the change itself before naming its version
    assert "changed its path" in _state_json(state)["error"]
    assert _on_disk(state) == ["state.json"]


def test_an_unpack_whose_folder_is_removed_fails_and_never_makes_it_again(tmp_path, monkeypatch):
    import shutil
    from app.deployer import folders as F
    archive = tmp_path / "a.tar"
    archive.write_bytes(_tar({"one.txt": b"1", "sub/two.txt": b"2", "three.txt": b"3"}))
    dest = tmp_path / "v-1"
    real = F._write_member

    def write_then_remove(tar, m, d, parts, total, cap):
        total = real(tar, m, d, parts, total, cap)
        shutil.rmtree(d)  # removed after its first member, as a forget would
        return total

    monkeypatch.setattr(F, "_write_member", write_then_remove)
    with pytest.raises(OSError):
        F.unpack(archive, dest, 10**9)
    assert not dest.exists()
    with pytest.raises(FileNotFoundError):  # a level below a removed folder: never made
        F._make_dir(tmp_path / "gone" / "sub")
