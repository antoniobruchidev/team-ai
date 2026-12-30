import asyncio
import sys
import time

from app.operator.launcher import Launcher, SpawnSpec

import procs

ECHO = "import sys\nfor line in sys.stdin: sys.stdout.write('echo:' + line); sys.stdout.flush()"


def _spec(tmp_path):
    return SpawnSpec(slug="flow", cwd=tmp_path, env={"PATH": "/usr/bin:/bin"}, argv=[sys.executable, "-c", ECHO])


async def _read_until(proc, needle: bytes, timeout: float = 5.0) -> bytes:
    seen = b""
    deadline = time.monotonic() + timeout
    while needle not in seen:
        chunk = await asyncio.wait_for(proc.read(), max(0.01, deadline - time.monotonic()))
        if chunk == b"":
            break
        seen += chunk
    return seen


async def test_echo_resize_terminate_eof(tmp_path):
    proc = Launcher().spawn(_spec(tmp_path))
    assert proc.pid > 0 and proc.alive() and proc.returncode is None
    proc.write(b"hi\n")
    assert b"echo:hi" in await _read_until(proc, b"echo:hi")
    proc.resize(100, 40)
    await proc.terminate()
    deadline = time.monotonic() + 6
    while proc.alive() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not proc.alive()
    assert proc.returncode is not None
    rest = b""
    for _ in range(100):
        chunk = await asyncio.wait_for(proc.read(), 5)
        if chunk == b"":
            break
        rest += chunk
    else:
        raise AssertionError("no EOF")
    assert await asyncio.wait_for(proc.read(), 1) == b""


async def test_terminate_kills_after_grace(tmp_path):
    stubborn = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint('ready', flush=True)\ntime.sleep(60)"
    proc = Launcher().spawn(SpawnSpec(slug="flow", cwd=tmp_path, env={}, argv=[sys.executable, "-c", stubborn]))
    await _read_until(proc, b"ready")
    started = time.monotonic()
    await proc.terminate(grace_s=0.3)
    assert not proc.alive()
    assert time.monotonic() - started < 5


async def test_large_write_to_a_child_not_reading_does_not_block_the_loop(tmp_path):
    # Raw mode, as claude's TUI runs: the input queue fills and the master stops taking writes.
    idle = "import sys, time, tty\ntty.setraw(0)\nprint('ready', flush=True)\ntime.sleep(60)"
    proc = Launcher().spawn(SpawnSpec(slug="flow", cwd=tmp_path, env={}, argv=[sys.executable, "-c", idle]))
    await _read_until(proc, b"ready")
    started = time.monotonic()
    proc.write(b"x" * 4 * 1024 * 1024)  # far beyond the tty input buffer
    proc.write(b"y" * 1024)
    assert time.monotonic() - started < 1
    ticks = 0
    for _ in range(5):
        await asyncio.wait_for(asyncio.sleep(0.01), 1)
        ticks += 1
    assert ticks == 5
    await proc.terminate(grace_s=1)


async def test_write_after_exit_is_dropped(tmp_path):
    proc = Launcher().spawn(SpawnSpec(slug="flow", cwd=tmp_path, env={}, argv=[sys.executable, "-c", "pass"]))
    while await asyncio.wait_for(proc.read(), 5) != b"":
        pass
    proc.write(b"late\n")  # must not raise
    proc.resize(80, 24)


def _gone(pid: int) -> bool:
    return not procs.alive(pid)


async def test_eof_arrives_when_a_grandchild_keeps_the_pty(tmp_path):
    leaver = (
        "import subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c',"
        " 'import signal, time; signal.signal(signal.SIGHUP, signal.SIG_IGN); time.sleep(60)'])\n"
        "import time; time.sleep(0.5)\n"
        "print('grandchild', p.pid, flush=True)\n"
    )
    proc = Launcher().spawn(SpawnSpec(slug="flow", cwd=tmp_path, env={}, argv=[sys.executable, "-c", leaver]))
    seen = await _read_until(proc, b"\n", timeout=5)
    while b"grandchild" not in seen or not seen.rstrip().split()[-1].isdigit():
        seen += await asyncio.wait_for(proc.read(), 5)
    grandchild = int(seen.split(b"grandchild", 1)[1].split()[0])
    for _ in range(100):
        if await asyncio.wait_for(proc.read(), 8) == b"":
            break
    else:
        raise AssertionError("no EOF")
    assert not proc.alive()
    deadline = time.monotonic() + 5
    while not _gone(grandchild) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert _gone(grandchild)


DEAF = (
    "import signal, time\nfor s in (signal.SIGHUP, signal.SIGTERM): signal.signal(s, signal.SIG_IGN)\n"
    "print('ready', flush=True)\nwhile True: time.sleep(1)"
)


def _reap_stray(pid: int) -> None:
    import os, signal
    try:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
    except (ProcessLookupError, ChildProcessError):
        pass


async def test_a_refused_killpg_does_not_raise_or_hang(tmp_path, monkeypatch, caplog):
    import app.operator.launcher as launcher

    proc = Launcher().spawn(SpawnSpec(slug="flow", cwd=tmp_path, env={}, argv=[sys.executable, "-c", DEAF]))
    await _read_until(proc, b"ready")

    def refuse(pid, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(launcher.os, "killpg", refuse)
    started = time.monotonic()
    try:
        await proc.terminate(grace_s=0.2, kill_wait_s=0.2)
        assert time.monotonic() - started < 2
        assert proc.alive()
        assert "not permitted" in caplog.text and str(proc.pid) in caplog.text
    finally:
        monkeypatch.undo()
        _reap_stray(proc.pid)


async def test_a_kill_that_does_nothing_is_bounded(tmp_path, caplog):
    proc = Launcher().spawn(SpawnSpec(slug="flow", cwd=tmp_path, env={}, argv=[sys.executable, "-c", DEAF]))
    await _read_until(proc, b"ready")
    calls = []

    async def noop():
        calls.append(1)

    started = time.monotonic()
    try:
        await proc.terminate(grace_s=0.3, kill=noop, hang_up=True, kill_wait_s=0.3)
        assert time.monotonic() - started < 0.3 + 0.3 + 1.5
        assert calls == [1] and proc.alive()
        assert "still alive" in caplog.text and str(proc.pid) in caplog.text
        assert await asyncio.wait_for(proc.read(), 1) == b""  # hung up
    finally:
        _reap_stray(proc.pid)


async def test_hang_up_without_kill_ends_a_process_that_exits_on_sighup(tmp_path):
    proc = Launcher().spawn(SpawnSpec(slug="flow", cwd=tmp_path, env={},
                                      argv=[sys.executable, "-c", "import time\nprint('ready', flush=True)\ntime.sleep(60)"]))
    await _read_until(proc, b"ready")
    with_killpg = []
    import app.operator.launcher as launcher
    real = launcher.os.killpg
    launcher.os.killpg = lambda *a: with_killpg.append(a)
    try:
        await proc.terminate(grace_s=3, hang_up=True)
    finally:
        launcher.os.killpg = real
        _reap_stray(proc.pid)
    assert not proc.alive() and with_killpg == []


async def test_a_spec_umask_reaches_the_child(tmp_path):
    show = "import os\nprint('umask:%04o' % os.umask(0), flush=True)"
    proc = Launcher().spawn(SpawnSpec(slug="flow", cwd=tmp_path, env={}, argv=[sys.executable, "-c", show],
                                      umask=0o007))
    assert b"umask:0007" in await _read_until(proc, b"umask:")
    await proc.terminate()


async def test_after_an_early_eof_what_is_left_of_the_group_is_killed(tmp_path, monkeypatch):
    """macOS ends the terminal when the session's leader exits, though a grandchild lives on. Here the
    grandchild lets go of the terminal itself, so that EOF comes early on Linux too."""
    leaver = ("import subprocess, sys\n"
              "p = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGHUP, signal.SIG_IGN);"
              " time.sleep(60)'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
              "import time; time.sleep(0.5)\nprint(p.pid, flush=True)\n")
    monkeypatch.setattr("app.operator.launcher.sys.platform", "darwin")
    proc = Launcher().spawn(SpawnSpec(slug="flow", cwd=tmp_path, env={}, argv=[sys.executable, "-c", leaver]))
    seen = b""
    while chunk := await asyncio.wait_for(proc.read(), 8):
        seen += chunk
    grandchild = int(seen.split()[0])
    deadline = time.monotonic() + 5
    while procs.alive(grandchild) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not procs.alive(grandchild)
