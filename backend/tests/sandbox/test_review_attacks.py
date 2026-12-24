"""A fresh reviewer's attacks on the Mac sandbox, aimed at corners the other sandbox tests do not cover:
concurrent runs reaching one another, metacharacters in a mount's folder name breaking out of the generated
Seatbelt profile, and the writable-folder watch under many mounts with a sibling run burning the CPU.

Skipped off a Mac, like the rest of the sandbox suite."""
from __future__ import annotations

import asyncio
import ctypes
import json
import sys
import textwrap
import time

import pytest

from app.nolinks import Folder
from app.sandbox import Limits, Mount, SandboxUnavailable

from test_mac_sandbox import PY, _attack, _free, _left, _spawn, make_sandbox, sb  # noqa: F401

pytestmark = [pytest.mark.real_sandbox, pytest.mark.skipif(sys.platform != "darwin", reason="needs a Mac")]


async def _settled(sb) -> tuple[list, list]:
    """_left(sb), once the sandbox's own async clean-up has caught up: a run's scratch folder is wiped by a task
    that finishes a moment after the process exits, and _attack does not hand back the run to await."""
    for _ in range(100):
        left = _left(sb)
        if left == ([], []):
            return left
        await asyncio.sleep(0.05)
    return _left(sb)


async def test_two_runs_at_once_cannot_reach_each_others_scratch_or_port(sb, tmp_path):
    """One run listens on an inbound port and leaves a secret in its scratch. Another, started at the same time, must
    not read the first run's scratch folder (both live under /private/tmp) nor connect to its port."""
    outer, inner = _free(), _free()
    victim = await _spawn(sb, textwrap.dedent(f"""
        import os, socket
        open("secret", "w").write("run-one-secret")
        print(os.environ["HOME"], flush=True)   # its scratch folder, a sibling of every other run's
        s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", {inner})); s.listen(); print("up", flush=True)
        while True:
            c, _ = s.accept(); c.sendall(b"reached"); c.close()
        """), inbound_ports=[(outer, inner)], timeout=None)
    try:
        victim_scratch = (await asyncio.wait_for(victim.proc.stdout.readline(), 20)).decode().strip()
        assert (await asyncio.wait_for(victim.proc.stdout.readline(), 20)).decode().strip() == "up"
        got = await _attack(sb, f"""
            import os, socket
            scratch = {victim_scratch!r}
            root = os.path.dirname(scratch)
            tried("read other scratch", lambda: open(scratch + "/secret").read())
            tried("list other scratch", lambda: os.listdir(scratch))
            tried("list scratch root", lambda: os.listdir(root))
            def dial(p):
                s = socket.create_connection(("127.0.0.1", p), 3); d = s.recv(20); s.close(); return d
            tried("dial other inbound", lambda: dial({outer}))
            tried("dial other inbound inside", lambda: dial({inner}))
            """)   # a run's connect list holds only its own ports, so another run's is never reachable
    finally:
        await victim.kill()
    assert got == [], got
    assert await _settled(sb) == ([], [])


PROFILE_BREAKERS = [
    'x") (allow default',          # try to close the current form and open a blanket allow
    'x" (subpath "/',              # try to append a new path to the read rule
    'x)(allow file-read* (subpath "/"))(deny network-outbound',
    "x' (allow default) ;",        # quoting the other way, with a comment
    "x\ty",                        # a tab, which the scheme treats as whitespace between tokens
]


@pytest.mark.parametrize("evil", PROFILE_BREAKERS)
async def test_metacharacters_in_a_mount_name_do_not_open_the_profile(sb, tmp_path, evil):
    """A folder whose name holds Seatbelt-scheme metacharacters is given to a run as a writable mount. If the name
    reached the profile text unquoted it could add rules; the parameter mechanism must keep it a plain string, so the
    run stays shut in (cannot read a canary one folder up)."""
    (tmp_path / "canary").write_text("do-not-read")
    store = tmp_path / evil
    try:
        store.mkdir()
    except OSError:
        pytest.skip(f"the disk will not make a folder named {evil!r}")
    # on macOS a mount is seen at its real host path, not at the inside name
    got = await _attack(sb, f"""
        tried("wrote in the mount", lambda: open({str(store / "made")!r}, "w").write("x"))
        tried("read the canary", lambda: open({str(tmp_path / "canary")!r}).read())
        tried("list the parent", lambda: os.listdir({str(tmp_path)!r}))
        tried("read anywhere", lambda: open("/etc/hosts").read())
        """, mounts=[Mount(store, "/s", writable=True)])
    assert "wrote in the mount" in dict(got), (evil, got)   # the mount really works under its odd name
    assert [w for w, _ in got if w != "wrote in the mount"] == [], (evil, got)
    assert (store / "made").read_text() == "x"
    assert await _settled(sb) == ([], [])


async def test_many_mounts_swapped_under_load_still_end_the_run_quickly(sb, tmp_path):
    """The writable-folder watch loops every held mount in one thread call, 4x a second, on the event loop. With many
    mounts and a sibling run pinning a CPU, swapping one mount's folder for another real folder must still end the
    victim, and bounded in time: the guide promises about 0.3 s, so a wide margin here catches a watch that stalls."""
    top = tmp_path.resolve()
    count = 24
    for n in range(count):
        (top / f"m{n}" / "store").mkdir(parents=True)
        (top / f"m{n}" / "other").mkdir()
    # the victim holds writable mounts m0..m(count-1)/store, each watched (opened Folder), plus the parent of m0 so
    # the swapper can rename inside it
    opened = [Folder(top / f"m{n}" / "store") for n in range(count)]
    mounts = [Mount(top / f"m{n}" / "store", f"/s{n}", True, opened[n]) for n in range(count)]
    hog = await _spawn(sb, "x=0\nwhile True: x+=1", limits=Limits(memory_mb=256, cpus=4), timeout=None)
    try:
        victim = await _spawn(sb, textwrap.dedent(f"""
            import time
            log = {str(top / "m0" / "store" / "log")!r}   # a mount is seen at its real path on macOS
            print("up", flush=True)
            while True:
                try:
                    open(log, "a").close()
                except OSError:
                    pass
                time.sleep(0.003)
            """), mounts=mounts, timeout=None)
        try:
            assert (await asyncio.wait_for(victim.proc.stdout.readline(), 20)).decode().strip() == "up"
            swapper = await _spawn(sb, textwrap.dedent(f"""
                import os, time
                os.chdir({str(top / "m0")!r})
                print("swap", flush=True); time.sleep(0.05)
                os.rename("store", "aside"); os.rename("other", "store"); print(time.time(), flush=True)
                time.sleep(5)
                """), mounts=[Mount(top / "m0", "/top", writable=True)])
            try:
                assert (await asyncio.wait_for(swapper.proc.stdout.readline(), 20)).decode().strip() == "swap"
                at = float((await asyncio.wait_for(swapper.proc.stdout.readline(), 20)).decode().strip())
                hit = await asyncio.wait_for(victim.outcome(), 30)
                over = time.time() - at
            finally:
                await swapper.kill()
        finally:
            await victim.kill()
    finally:
        await hog.kill()
        for f in opened:
            f.close()
    assert hit and "was moved or replaced" in hit, hit
    import warnings
    warnings.warn(f"{count} mounts, CPU pinned: run ended {over:.2f} s after the swap")
    assert over < 3.0, f"the watch took {over:.2f} s to end the run with {count} mounts under load"
    assert await _settled(sb) == ([], [])
