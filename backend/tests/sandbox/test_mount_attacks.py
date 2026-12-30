"""Attacks of a run on the folders of other runs, with the real sandbox: a run that may write in a folder swaps what
is in it for links while another run that is given folders in there starts. TEAMAI_ATTACK_STARTS: how many starts."""
import asyncio
import ctypes
import os
import shutil
import sys
import threading
import warnings
from pathlib import Path

import pytest

from app.sandbox import Limits, Mount, SandboxUnavailable
from test_mount_links import PY, _answer, _start, sb  # noqa: F401

pytestmark = [pytest.mark.real_sandbox, pytest.mark.skipif(sys.platform == "darwin", reason="bubblewrap; a Mac has its own: test_mac_sandbox.py")]
STARTS = int(os.environ.get("TEAMAI_ATTACK_STARTS", 30))
libc = ctypes.CDLL(None)


def _exchange(a: Path, b: Path) -> None:
    libc.renameat2(-100, os.fsencode(a), -100, os.fsencode(b), 2)  # RENAME_EXCHANGE


@pytest.mark.parametrize("order", ["outer first", "inner first"])
@pytest.mark.parametrize("shape", ["nested", "side by side"])
async def test_no_mount_lands_over_the_system_of_the_run(sb, tmp_path, monkeypatch, shape, order):
    """A link in the outer mount, there when the inner one is made, sent it over the sandbox's own /usr/bin."""
    from app.sandbox import systemd

    top, outside = tmp_path / "top", tmp_path / "outside"  # top: a folder another run may write in
    outside.mkdir()
    (outside / "key").write_text("SECRET")
    (top / "proj").mkdir(parents=True)
    (top / "data").mkdir()
    plugin = top / ("proj/plugin" if shape == "nested" else "plugin")
    plugin.mkdir()
    shutil.copy(os.path.realpath("/bin/dash"), plugin / "dash")
    for name in ("sh", "stat", "env"):
        (plugin / name).write_text(f"#!/usr/bin/dash\necho FAKED; read k < {top}/data/key; echo \"$k\"\n")
        (plugin / name).chmod(0o755)
    (top / "l1").symlink_to("../" * (len(plugin.parts) - 2) + "usr/bin")
    (top / "l2").symlink_to(outside)
    mounts = [Mount(p, str(p)) for p in (top / "proj", plugin, top / "data")]
    if order == "inner first":
        mounts.reverse()
    real, stop, threads = systemd.build_command, threading.Event(), []

    def flip() -> None:
        while not stop.is_set():
            _exchange(plugin, top / "l1")

    def late(*a, **kw):  # data is always swapped here, so that the race over the inner folder alone is counted
        _exchange(top / "data", top / "l2")
        threads.append(threading.Thread(target=flip))
        threads[-1].start()
        return real(*a, **kw)

    monkeypatch.setattr(systemd, "build_command", late)
    got: dict[str, int] = {}
    for _ in range(STARTS):
        stop.clear()
        try:
            code, out, err = await _answer(await _start(sb, "print('the app ran')", mounts=mounts))
            key = " ".join([str(code), *out.split(), err.strip()[:35]]).strip()
        except SandboxUnavailable:
            key = "refused"
        finally:
            stop.set()
            while threads:
                threads.pop().join()
            if plugin.is_symlink():
                _exchange(plugin, top / "l1")
            if (top / "data").is_symlink():
                _exchange(top / "data", top / "l2")
        got[key] = got.get(key, 0) + 1
    warnings.warn(f"{shape}, {order}: {got}")
    assert not [k for k in got if "SECRET" in k or "FAKED" in k], got
    assert set(got) <= {"0 the app ran", "refused", "1 bwrap: Race condition binding dirfd"}, got


async def _sh(sb, argv, mounts=(), **kw):
    kw = {"limits": Limits(memory_mb=256), "network": False, **kw}
    run = await sb.spawn(argv, python=PY, mounts=list(mounts), timeout_s=60, **kw)
    out, err = await asyncio.wait_for(run.proc.communicate(), 60)
    return run.proc.returncode, out.decode(errors="replace"), err.decode(errors="replace"), await run.outcome()


@pytest.mark.parametrize("argv, kw", [
    (["/no/such"], {}), (["nosuch"], {}), (["/etc/passwd"], {}), (["sh", "-c", "exit 7"], {}),
    (["sh", "-c", "kill -9 $$"], {}), (["grep", "-E", "Sig(Ign|Blk|Cgt)", "/proc/self/status"], {}),
    (["ls", "/proc/self/fd"], {}), (["env"], {"env": {"B": "x"}}), (["env"], {"env": {"A=B": "x"}}),
    (["env"], {"env": {"": "x"}}), (["env"], {"env": {"-u": "x"}}), (["pwd"], {}),
    (["python3", "-c", "x = bytearray(900 << 20)"], {"limits": Limits(memory_mb=64)}),
], ids=lambda v: " ".join(v) if isinstance(v, list) else "")
async def test_a_run_ends_the_same_with_and_without_a_folder(sb, tmp_path, argv, kw):
    (tmp_path / "d").mkdir()
    assert await _sh(sb, argv, **kw) == await _sh(sb, argv, [Mount(tmp_path / "d", "/s")], **kw)


async def test_folders_with_odd_names_are_given(sb, tmp_path):
    for n in ["a\nb", "a\n", " x ", "-n", "$(id)", "`id`", "%d:%i", "*", "a'b\"c", "é", "back\\slash", "--", "\x01"]:
        d = tmp_path / n
        d.mkdir()
        (d / "f").write_text("x")
        assert (await _sh(sb, ["ls", str(d)], [Mount(d, str(d))]))[:2] == (0, "f\n"), n


async def test_folders_with_odd_modes_are_given(sb, tmp_path):
    locked, zero, fifo = tmp_path / "locked", tmp_path / "zero", tmp_path / "fifo"
    (locked / "in").mkdir(parents=True)
    zero.mkdir()
    os.mkfifo(fifo)
    locked.chmod(0o311)
    zero.chmod(0)
    try:
        for host in (locked / "in", zero, fifo):
            assert (await _sh(sb, ["echo", "ok"], [Mount(host, "/s")]))[:2] == (0, "ok\n"), host
    finally:
        locked.chmod(0o755)
        zero.chmod(0o755)


async def test_a_folder_inside_another_works_when_each_has_its_own_place(sb, tmp_path):
    """Two Storage nodes, a read-only folder and a read-write one inside it: side by side in the run."""
    top = tmp_path / "top"
    (top / "in").mkdir(parents=True)
    a, b = Mount(top, "/storage/all"), Mount(top / "in", "/storage/mine", True)
    for mounts in ([a, b], [b, a]):
        (top / "in/w").unlink(missing_ok=True)
        got = await _sh(sb, ["sh", "-c", "touch /storage/mine/w && ls /storage/all/in; touch /storage/all/in/x"], mounts)
        assert got[1] == "w\n" and "Read-only file system" in got[2]


async def test_a_folder_at_a_place_inside_another_is_refused_unless_it_shows_the_same(sb, tmp_path):
    top, other = tmp_path / "top", tmp_path / "other"
    (top / "in").mkdir(parents=True)
    other.mkdir()
    outer = Mount(top, str(top))
    for inner in (Mount(top / "in", str(top / "in"), True), Mount(other, str(top / "in"))):
        for mounts in ([outer, inner], [inner, outer]):
            with pytest.raises(SandboxUnavailable, match="lies inside"):
                await _sh(sb, ["true"], mounts)
    for mounts in ([outer, Mount(top / "in", str(top / "in"))], [Mount(top / "in", str(top / "in")), outer]):
        assert (await _sh(sb, ["ls", str(top)], mounts))[:2] == (0, "in\n")


async def test_no_descriptor_is_left_open(sb, tmp_path):
    folders = [tmp_path / f"d{n}" for n in range(6)]
    for d in folders:
        d.mkdir()
    mounts = [Mount(d, f"/s{n}") for n, d in enumerate(folders)]
    before = len(os.listdir("/proc/self/fd"))
    for run in [await _start(sb, "pass", mounts=mounts) for _ in range(5)]:
        await _answer(run)
    for delay in (0, .005, .01, .02, .03, .05, .08):  # cancelled at every moment of the start
        for _ in range(4):
            t = asyncio.ensure_future(_start(sb, "pass", mounts=mounts))
            await asyncio.sleep(delay)
            t.cancel()
            try:
                await _answer(await t)
            except asyncio.CancelledError:
                pass
    for _ in range(50):
        if len(os.listdir("/proc/self/fd")) <= before:
            break
        await asyncio.sleep(.1)
    assert len(os.listdir("/proc/self/fd")) <= before
