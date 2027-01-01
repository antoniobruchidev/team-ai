"""M2 of the 2027-01-01 security review: a folder given read-only, with no network, must not reach the owner's sockets."""
import socket
import sys
from pathlib import Path

import pytest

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
