"""M2 of the 2027-01-01 security review: a folder given read-only, with no network, must not reach the owner's sockets."""
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.engine.wiring import StorageWire, wire_mount
from app.nodes.base import NodeError
from app.nodes.builtin import app_service
from app.sandbox import Mount
from app.nolinks import StoragePath
from app.sandbox.paths import refused_reason, socket_in
from test_mount_links import _answer, _start, sb  # noqa: F401


@pytest.mark.parametrize("path", ["/tmp", "/tmp/.X11-unix", "/tmp/tmux-1000", "/tmp/ssh-XXXXabcd"])
def test_m2_tmp_is_refused(settings, path):
    assert refused_reason(Path(path), settings) is not None


def test_m2_a_folder_with_a_socket_is_found(tmp_path, monkeypatch):
    (tmp_path / "a/b").mkdir(parents=True)
    (tmp_path / "a/b/file").write_text("x")
    (tmp_path / "link").symlink_to("/run")  # not followed: it leads nowhere in the sandbox
    monkeypatch.chdir(tmp_path / "a/b")  # a socket's path has to be short
    with StoragePath(tmp_path).open() as folder, socket.socket(socket.AF_UNIX) as s:
        assert socket_in(folder) is None
        s.bind("s")
        assert socket_in(folder) == "a/b/s"


@pytest.fixture(params=["socket", "pipe"])
def with_one(request, tmp_path, monkeypatch):
    """A folder that holds a socket, or a named pipe."""
    folder = tmp_path / "given"
    (folder / "deep").mkdir(parents=True)
    monkeypatch.chdir(folder / "deep")
    if request.param == "pipe":
        os.mkfifo("s")
        yield folder
        return
    with socket.socket(socket.AF_UNIX) as s:
        s.bind("s")
        yield folder


def test_m2_a_run_is_not_given_a_storage_with_a_socket(with_one, settings):
    wire = StorageWire("s", "files", "folder", str(with_one), "read", 1)
    with pytest.raises(NodeError, match="deep/s"):
        wire_mount(wire, settings, "flow")
    (with_one / "deep/s").unlink()
    assert str(wire_mount(wire, settings, "flow").host.for_mount()) == str(with_one)


@pytest.mark.parametrize("what", [".", "deep", "deep/s"])
async def test_m2_an_app_is_not_given_a_folder_with_a_socket_nor_the_socket(with_one, settings, monkeypatch, what):
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr(app_service, "mount_problem", lambda *_: None)  # tmp_path itself may be refused
    started = []
    ctx = SimpleNamespace(services=SimpleNamespace(start=lambda *a, **k: started.append(a)),
                          storage_mounts=lambda *_: [], approved=lambda texts: True)
    config = app_service.AppConfig(program=sys.executable, mounts=[str((with_one / what).resolve())])
    monkeypatch.setattr(app_service.AppService, "problems", lambda *_: [])
    with pytest.raises(NodeError, match="socket or a pipe"):
        await app_service.AppService().run(ctx, {}, config)
    assert not started


@pytest.mark.real_sandbox
@pytest.mark.skipif(sys.platform == "darwin", reason="bubblewrap")
async def test_why_a_read_only_folder_with_a_socket_is_refused(sb, tmp_path, monkeypatch):  # noqa: F811
    """The reason for the check: neither read-only nor no network stops a run from using one. If this fails, the
    sandbox got better and the check can go."""
    monkeypatch.chdir(tmp_path)
    with socket.socket(socket.AF_UNIX) as s:
        s.bind("s")
        s.listen()
        s.settimeout(5)
        code = ("import os, socket; os.chdir('/given'); c = socket.socket(socket.AF_UNIX); c.connect('s'); "
                "c.send(b'from the sandbox'); print('CONNECTED')")
        got = await _answer(await _start(sb, code, mounts=[Mount(tmp_path, "/given")]))
        assert "CONNECTED" in got[1] and s.accept()[0].recv(50) == b"from the sandbox"
