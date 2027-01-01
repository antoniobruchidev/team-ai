"""How the open folders of a run's mounts get from the backend into the run, with the real sandbox."""
import asyncio
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.nodes import subprocess_runner
from app.nodes.base import NodeError, StorageMount
from app.sandbox import Limits, Mount, systemd
from app.sandbox.command import FETCH_SCRIPT
from test_mount_links import PY, _answer, _start, sb  # noqa: F401

pytestmark = [pytest.mark.real_sandbox, pytest.mark.skipif(sys.platform == "darwin", reason="bubblewrap; a Mac has its own: test_mac_sandbox.py")]
RUNTIME = Path(f"/run/user/{os.getuid()}")
OPEN_FILES = r'''
import os
for pid in filter(str.isdigit, os.listdir("/proc")):
    for name in ("fd", "root", "cwd"):
        at = f"/proc/{pid}/{name}"
        try:
            for p in [f"{at}/{fd}" for fd in os.listdir(at)] if name == "fd" else [at]:
                print(p, os.readlink(p), sorted(os.listdir(p + "/..")) if os.path.isdir(p) else "")
        except OSError as e:
            print(at, e.strerror)
'''


def _free_ports(count):
    held = [socket.create_server(("127.0.0.1", 0)) for _ in range(count)]  # all at once, so that they differ
    ports = [s.getsockname()[1] for s in held]
    for s in held:
        s.close()
    return ports


async def _sh(sb, argv, mounts=(), **kw):
    run = await sb.spawn(argv, python=PY, mounts=list(mounts), timeout_s=60, **{
        "limits": Limits(memory_mb=256), "network": False, **kw})
    return await _answer(run)


@pytest.fixture
def with_network(sb):
    """Also where the start check finds no names in the sandbox: no name is looked up here."""
    if shutil.which("pasta") is None:
        pytest.skip("no pasta")
    sb.network = True
    return sb


async def test_no_process_in_the_run_keeps_the_open_folder(with_network, tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "BESIDE").write_text("x")
    for kw in ({}, {"inbound_ports": _free_ports(1)}):
        code, out, _ = await _sh(with_network, [PY, "-I", "-c", OPEN_FILES], [Mount(tmp_path / "d", "/s", True)], **kw)
        assert code == 0 and "/fd/" in out and "BESIDE" not in out


async def test_every_network_kind_with_a_mount(with_network, tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d/f").write_text("x")
    one, two = _free_ports(2)
    for kw in ({}, {"network": True}, {"network": True, "lan": True}, {"network": True, "host_ports": [7999]},
               {"inbound_ports": [one]}, {"inbound_ports": [(two, 80)], "network": True}):
        assert await _sh(with_network, ["ls", "/s"], [Mount(tmp_path / "d", "/s")], **kw) == (0, "f\n", ""), kw


async def test_runs_at_once_never_mix(with_network, tmp_path):
    ports = _free_ports(40)

    async def one(n):
        (tmp_path / f"d{n}").mkdir()
        (tmp_path / f"d{n}/n").write_text(str(n))
        code, out, err = await _sh(with_network, ["cat", "/s/n"], [Mount(tmp_path / f"d{n}", "/s", n % 2 == 0)],
                                 **({"inbound_ports": [ports[n]]} if n % 3 == 0 else {}))
        return None if code == 0 and out == str(n) else (n, code, out, err)

    assert not [bad for bad in await asyncio.gather(*(one(n) for n in range(40))) if bad]


async def test_a_run_whose_folders_went_to_another_program_does_not_start(sb, tmp_path, monkeypatch):
    (tmp_path / "d").mkdir()
    real, thief = systemd.build_command, socket.socket(socket.AF_UNIX)

    def steal(*a, **kw):
        path = Path(kw["fetch"][1])
        assert path.parent.stat().st_mode & 0o777 == 0o700
        thief.connect(str(path))
        return real(*a, **kw)

    monkeypatch.setattr(systemd, "build_command", steal)
    with thief:
        code, out, _ = await _sh(sb, ["echo", "ran"], [Mount(tmp_path / "d", "/s")])
    assert code != 0 and "ran" not in out


async def test_a_busy_backend_hands_over_later(sb, tmp_path):
    (tmp_path / "d").mkdir()
    run = await _start(sb, "print('ran')", mounts=[Mount(tmp_path / "d", "/s")])
    time.sleep(3)  # the event loop does nothing else meanwhile
    assert (await _answer(run))[:2] == (0, "ran\n")


KILLED = """
import asyncio, sys
from pathlib import Path
from app.sandbox import Mount
from app.sandbox.systemd import _HandOver
async def main():
    print(_HandOver([Mount(Path(sys.argv[1]), "/s")]).path, flush=True)
    await asyncio.sleep(60)
asyncio.run(main())
"""


@pytest.fixture
def other(tmp_path):
    """Another backend that waits to hand folders over: (its process, the socket)."""
    (tmp_path / "given").mkdir()
    p = subprocess.Popen([sys.executable, "-c", KILLED, tmp_path / "given"], stdout=subprocess.PIPE, text=True,
                         cwd=Path(__file__).parents[2])
    path = Path(p.stdout.readline().strip())
    yield p, path
    p.kill()
    p.wait()
    p.stdout.close()
    if path.parent.is_dir():
        path.unlink(missing_ok=True)
        path.parent.rmdir()


def test_a_run_whose_backend_died_ends(other):
    p, path = other
    p.kill()
    p.wait()
    r = subprocess.run([sys.executable, "-I", "-S", "-c", FETCH_SCRIPT, path, "1", "echo", "RAN"], capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 125 and "RAN" not in r.stdout


def _left(name, age, content="s"):
    """A folder in the runtime folder as a killed backend leaves it, `age` seconds old."""
    folder = RUNTIME / name
    folder.mkdir(mode=0o700)
    (folder / content).write_text("")
    os.utime(folder, (time.time() - age,) * 2)
    return folder


async def test_a_start_removes_what_a_killed_backend_left_and_nothing_in_use(other, tmp_path):
    p, path = other
    tag = os.urandom(4).hex()
    old = systemd.HAND_OVER_PREFIX + tag
    left, new = _left(old, 3600), _left(f"{systemd.HAND_OVER_PREFIX}{tag[:7]}n", 0)
    not_ours = _left(f"other-{tag}", 3600)
    (tmp_path / "private").mkdir()
    (tmp_path / "private/s").write_text("x")
    link = RUNTIME / f"{systemd.HAND_OVER_PREFIX}{tag[:7]}l"
    link.symlink_to(tmp_path / "private")
    os.utime(path.parent, (time.time() - 3600,) * 2)  # old, but its backend lives
    try:
        await asyncio.to_thread(systemd._sweep_hand_overs)
        assert not left.exists()
        assert new.is_dir() and not_ours.is_dir() and path.exists()
        assert link.is_symlink() and (tmp_path / "private/s").exists()
        p.kill()
        p.wait()
        await asyncio.to_thread(systemd._sweep_hand_overs)
        assert not path.parent.exists()
    finally:
        link.unlink(missing_ok=True)
        for folder in (left, new, not_ours):
            if folder.is_dir():
                (folder / "s").unlink(missing_ok=True)
                folder.rmdir()


async def test_the_sandbox_sweeps_when_it_starts(sb, tmp_path):
    left = _left(systemd.HAND_OVER_PREFIX + os.urandom(4).hex(), 3600)
    try:
        await systemd.SystemdSandbox.start(Settings(
            data_dir=tmp_path / "data", sandbox_slice=sb.slice, sandbox_unit_prefix=f"{sb.prefix}b-"))
        assert not left.exists()
    finally:
        if left.is_dir():
            (left / "s").unlink(missing_ok=True)
            left.rmdir()


async def test_the_folder_that_is_measured_is_the_one_the_run_gets(sb, tmp_path, monkeypatch):
    """Another real folder of that name when the run starts: the size limit would watch one, the run fill the other."""
    top = tmp_path.resolve()
    (top / "s").mkdir()
    (top / "other").mkdir()
    real = systemd._HandOver

    def late(mounts, env):
        (top / "s").rename(top / "aside")
        (top / "other").rename(top / "s")
        return real(mounts, env)

    monkeypatch.setattr(systemd, "_HandOver", late)
    monkeypatch.setattr(subprocess_runner, "get_sandbox", lambda: sb)
    monkeypatch.setattr(subprocess_runner, "STORAGE_FIRST_CHECK_S", 0.5)
    monkeypatch.setattr(subprocess_runner, "STORAGE_CHECK_S", 0.2)
    code = "import time\nopen('/storage/s/big', 'wb').write(b'x' * 3_000_000)\ntime.sleep(20)\nout = 1"
    with pytest.raises(NodeError, match="storage full"):
        await subprocess_runner.run_python(
            code, {}, ["out"], 40, print, lambda: False, python=PY, limits=Limits(memory_mb=512),
            storage=[StorageMount("s", top / "s", "/storage/s", True, 1_000_000, "folder", storage_id="s")])
    assert (top / "aside/big").exists() and not list((top / "s").iterdir())


@pytest.mark.parametrize("network", [False, True])
async def test_env_reaches_the_run_and_no_command_line(with_network, tmp_path, network):
    """Every user of the machine can read a command line, and systemd keeps it in its journal."""
    value = f"s3cret-{os.getpid()}-{network}\nand é"
    code = "import os, sys; print(repr(os.environ['KEY']), os.environ['EMPTY'] == '', flush=True); sys.stdin.read()"
    run = await with_network.spawn([PY, "-c", code], python=PY, mounts=[Mount(tmp_path, "/d")], timeout_s=60,
                                   limits=Limits(memory_mb=256), network=network, env={"KEY": value, "EMPTY": ""})
    assert await asyncio.wait_for(run.proc.stdout.readline(), 30) == f"{value!r} True\n".encode()
    mine = f"s3cret-{os.getpid()}".encode()
    seen = []
    for at in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            seen.append(at.read_bytes())
        except OSError:
            continue
    await run.kill()
    assert any(b"bwrap" in c for c in seen) and not any(mine in c for c in seen)
