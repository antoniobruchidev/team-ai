import asyncio
import sys
import time

from app.operator.launcher import Launcher, SpawnSpec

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
