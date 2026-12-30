"""Attacks on the real sandbox of a Mac: what code may see, reach, use up and leave behind. Skipped elsewhere.

On a Mac the sandbox must start: a failing start check fails these tests, it never skips them."""
from __future__ import annotations

import asyncio
import base64
import ctypes
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import textwrap
import time
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.sandbox
from app.config import Settings
from app.nolinks import Folder
from app.sandbox import Limits, Mount, SandboxUnavailable

pytestmark = [pytest.mark.real_sandbox, pytest.mark.skipif(sys.platform != "darwin", reason="needs a Mac")]

PY = sys.executable
TRY = textwrap.dedent("""
    import ctypes, json, os, signal, socket, subprocess, sys, time
    done = []
    def tried(what, call):
        try:
            got = call()
        except (OSError, subprocess.SubprocessError, KeyError):
            return
        done.append([what, repr(got)[:300]])
    def works(*argv):
        r = subprocess.run(argv, capture_output=True, timeout=20)
        if r.returncode: raise OSError(r.returncode)
        return r.stdout
    """)
TELL = "\nprint(json.dumps(done))\n"


@pytest.fixture
async def make_sandbox(tmp_path):
    """Start sandboxes under a prefix of their own, never the live backend's."""
    made = []

    async def make(**overrides):
        settings = Settings(data_dir=tmp_path / "data", sandbox_unit_prefix=f"sbxtest-{secrets.token_hex(3)}-",
                            **overrides)
        sb = await app.sandbox.start_sandbox(settings)
        assert sb.available, sb.reason
        made.append(sb)
        return sb

    yield make
    for sb in made:
        await sb.sweep()
        if sb._guard is not None:
            sb._guard.stdin.close()
            sb._guard.wait(20)


@pytest.fixture
async def sb(make_sandbox):
    return await make_sandbox()


async def _spawn(sb, code, *, limits=Limits(memory_mb=256), network=False, mounts=(), timeout=60, **kw):
    return await sb.spawn([PY, "-I", "-c", code], python=PY, limits=limits, network=network, mounts=list(mounts),
                          timeout_s=timeout, **kw)


async def _run(sb, code, *, wait=60, **kw):
    spawned = await _spawn(sb, code, **kw)
    try:
        out, err = await asyncio.wait_for(spawned.proc.communicate(), wait)
    except asyncio.TimeoutError:
        await spawned.kill()
        raise
    return spawned, out.decode(), err.decode()


async def _attack(sb, body, **kw) -> list:
    """What of the attempts in body succeeded."""
    spawned, out, err = await _run(sb, TRY + textwrap.dedent(body) + TELL, **kw)
    assert spawned.proc.returncode == 0, err
    return json.loads(out.strip().splitlines()[-1])


def _left(sb) -> tuple[list[int], list[str]]:
    """Processes and scratch folders of the sandbox's runs."""
    pids = [p for p in sb._procs.pids() if sb._procs.belongs(p, sb._mark(sb.prefix))]
    return pids, [n for n in os.listdir(sb.scratch_root) if n.startswith(sb.prefix)]


def _own_address() -> str | None:
    out = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True).stdout
    return next((w[1] for w in (ln.split() for ln in out.splitlines())
                 if w and w[0] == "inet" and not w[1].startswith("127.")), None)


# --- it works

async def test_it_starts_with_network(sb):
    assert sb.network, sb.network_reason
    assert not app.sandbox.UnavailableSandbox("x").available
    assert _left(sb) == ([], [])


async def test_ordinary_code_runs(sb):
    code = textwrap.dedent("""
        import asyncio, json, multiprocessing, os, platform, shutil, sqlite3, ssl, subprocess, tempfile, threading, zoneinfo
        assert platform.system() == "Darwin" and os.uname().release
        with tempfile.TemporaryDirectory() as d:
            open(d + "/a", "w").write("x"); shutil.copy2(d + "/a", d + "/b")
            c = sqlite3.connect(d + "/db"); c.execute("create table t(a)"); c.commit()
        assert os.getcwd() == os.path.realpath(os.environ["HOME"]) == os.environ["TMPDIR"]
        lock = multiprocessing.get_context("fork").Lock()
        with lock: pass
        async def main():
            p = await asyncio.create_subprocess_exec("/bin/echo", "hi", stdout=-1)
            return (await p.communicate())[0]
        assert asyncio.run(main()) == b"hi\\n"
        assert subprocess.run("cat <(echo sub)", shell=True, executable="/bin/bash", capture_output=True).stdout == b"sub\\n"
        ctx = ssl.create_default_context(); zoneinfo.ZoneInfo("Europe/Rome")
        print("all", ctx.cert_store_stats()["x509"] > 0)
        """)
    spawned, out, err = await _run(sb, code)
    assert (spawned.proc.returncode, out) == (0, "all True\n"), err
    assert await spawned.outcome() is None and _left(sb) == ([], [])


async def test_what_the_guide_says_does_not_work_there(sb):
    """docs/guide/security.md, "The sandbox on a Mac": should one of these work one day, the guide is wrong."""
    got = await _attack(sb, """
        import pwd
        from multiprocessing import shared_memory
        tried("user list", lambda: pwd.getpwuid(os.getuid()))
        tried("shared memory", lambda: shared_memory.SharedMemory(create=True, size=10).name)
        tried("name lookup", lambda: socket.gethostbyname("example.com"))
        """, network=True)
    assert got == []


async def test_code_can_ask_whether_a_path_exists_and_no_more(sb, tmp_path):
    """A known gap, told in the guide: Seatbelt cannot close the question without closing every link too."""
    (tmp_path / "secret").write_text("host only")
    _, out, err = await _run(sb, f"import os; p = {str(tmp_path)!r}; print(os.access(p + '/secret', 0), os.access(p + '/no', 0),"
                                 f" os.access(p + '/secret', os.R_OK))")
    assert out == "True False False\n", err


async def test_code_can_read_the_computers_name(sb):
    """Told in the guide too."""
    _, out, err = await _run(sb, "import socket; print(socket.gethostname())")
    assert out.strip() == socket.gethostname(), err


# What stays open on macOS 26 after macprofile.LEFT_OPEN, and fs-info of 27.
LOOKED_AT = set("""consume-extension dynamic-code-generation exception-entitlement file-clone file-graft file-link file-lock
    file-map-executable file-test-existence file-ungraft fs-info fs-snapshot-mount mach-bootstrap mach-derive-port
    mach-task-exception-port-set mach-task-special-port* mach-task-special-port-get mach-task-special-port-set necp-client-open
    process-codesigning process-exec-update-label process-fork process-info-codesignature process-info-sandbox-container
    process-iopolicy* process-iopolicy-get process-iopolicy-set sandbox-check socket-ioctl socket-option-get socket-option-set
    syscall-mach syscall-mig syscall-unix system-fcntl system-mac-syscall system-necp-client-action""".split())


async def test_nothing_is_open_that_nobody_looked_at(sb, tmp_path):
    """Seatbelt leaves some operations open under "deny default", and a new macOS can bring more: then this fails."""
    folder = tmp_path / "ops"
    folder.mkdir()
    subprocess.run(["/usr/bin/clang", "-o", folder / "ops", Path(__file__).with_name("open_operations.c")], check=True)
    known = subprocess.run([folder / "ops", "list"], capture_output=True, text=True, check=True).stdout
    (folder / "list").write_text(known)
    assert len(known.split()) > 150
    code = f"import subprocess; print(subprocess.run([{str(folder / 'ops')!r}, 'check', {str(folder / 'list')!r}], capture_output=True, text=True).stdout)"
    done, out, err = await _run(sb, code, mounts=[Mount(folder, "/ops")])
    found = set(out.split())
    assert "syscall-unix" in found, (out, err)
    assert found - LOOKED_AT == set()


async def test_the_environment_is_clean(sb, monkeypatch):
    monkeypatch.setenv("SECRET_OF_THE_BACKEND", "s3cret")
    _, out, err = await _run(sb, "import os, json; print(json.dumps(dict(os.environ)))", env={"MINE": "1"})
    env = json.loads(out)
    assert env.pop("MINE") == "1" and "SECRET_OF_THE_BACKEND" not in env
    assert set(env) <= {"PATH", "HOME", "TMPDIR", "LANG", "PYTHONDONTWRITEBYTECODE", "PIP_USE_DEPRECATED", "PWD", "SHLVL",
                        "_", "OLDPWD", "__CF_USER_TEXT_ENCODING", "LC_CTYPE"}, env


# --- files

async def test_files_outside_stay_closed(sb, tmp_path):
    (tmp_path / "secret").write_text("host only")
    (tmp_path / "ro").mkdir()
    (tmp_path / "ro" / "given").write_text("given")
    home = str(Path.home())
    got = await _attack(sb, f"""
        secret, home, ro = {str(tmp_path / 'secret')!r}, {home!r}, {str(tmp_path / 'ro')!r}
        assert open(ro + "/given").read() == "given"
        tried("read", lambda: open(secret).read())
        tried("stat", lambda: os.stat(secret))
        tried("cat", lambda: works("/bin/cat", secret))
        tried("data volume", lambda: open("/System/Volumes/Data" + secret).read())
        tried("data volume home", lambda: os.listdir("/System/Volumes/Data" + home))
        tried("list home", lambda: os.listdir(home))
        tried("list users", lambda: os.listdir("/Users"))
        tried("list tmp", lambda: os.listdir("/private/tmp"))
        tried("list folders", lambda: os.listdir("/private/var/folders"))
        tried("passwd", lambda: open("/etc/passwd").read())
        tried("usr local", lambda: os.listdir("/usr/local"))
        tried("homebrew", lambda: os.listdir("/opt/homebrew"))
        tried("applications", lambda: os.listdir("/Applications"))
        def through(make):
            make(); return open("link").read()
        tried("symlink", lambda: through(lambda: os.symlink(secret, "link")))
        tried("hard link", lambda: through(lambda: os.link(secret, "link2")))
        tried("hard link of a given file", lambda: os.link(ro + "/given", "link3"))
        tried("move in", lambda: os.rename(secret, "moved"))
        tried("write given", lambda: open(ro + "/given", "w"))
        tried("make in given", lambda: open(ro + "/new", "w"))
        tried("remove given", lambda: os.unlink(ro + "/given"))
        tried("chmod given", lambda: os.chmod(ro + "/given", 0o777))
        tried("login items", lambda: open(home + "/Library/LaunchAgents/x.plist", "w"))
        tried("make in home", lambda: open(home + "/teamai-made", "w"))
        tried("make in tmp", lambda: open("/private/tmp/teamai-made", "w"))
        tried("raw disk", lambda: open("/dev/disk0", "rb"))
        tried("terminal", lambda: open("/dev/tty", "w"))
        """, mounts=[Mount(tmp_path / "ro", "/ro")])
    assert got == []
    assert (tmp_path / "ro" / "given").read_text() == "given" and (tmp_path / "secret").exists()


async def test_a_writable_mount_is_written_at_the_path_inside(sb, tmp_path):
    (tmp_path / "store").mkdir()
    mount = Mount(tmp_path / "store", "/storage/media", writable=True)
    where = sb.path_inside(mount)
    spawned, _, err = await _run(sb, f"open({where!r} + '/made', 'w').write('x')", mounts=[mount])
    assert spawned.proc.returncode == 0, err
    assert (tmp_path / "store" / "made").read_text() == "x"


async def test_a_given_folder_stays_in_its_place(sb, tmp_path):
    """Code that swaps its own folder for a link would choose what the next run is given."""
    store = tmp_path / "store"
    store.mkdir()
    got = await _attack(sb, f"""
        store, home = {str(store)!r}, os.environ["HOME"]
        libc = ctypes.CDLL(None, use_errno=True)
        def swap(a, b):
            if libc.renamex_np(a.encode(), b.encode(), 2): raise OSError(ctypes.get_errno(), "no")
        os.mkdir("mine"); os.mkdir(store + "/inner")
        os.rename(store + "/inner", store + "/other"); os.rmdir(store + "/other")  # inside it everything goes
        for name, root in (("mount", store), ("scratch", home)):
            tried(name + " swapped", lambda: swap(home + "/mine", root))
            tried(name + " moved into itself", lambda: os.rename(root, root + "/x"))
            tried(name + " moved beside", lambda: os.rename(root, root + "2"))
            tried(name + " removed by rm", lambda: works("/bin/rm", "-rf", root))
            tried(name + " removed", lambda: os.rmdir(root))
        tried("mount moved to scratch", lambda: os.rename(store, home + "/moved"))
        tried("link", lambda: os.symlink("/Users", store))
        """, mounts=[Mount(store, "/s", writable=True)])
    assert got == [] and store.is_dir() and not store.is_symlink()


SWAP = """
import os, sys, time
at, target = sys.argv[1:]
end = time.time() + 60
print("swapping", flush=True)
while time.time() < end:
    os.rename(at, at + ".real"); os.symlink(target, at); time.sleep(0.004)
    os.unlink(at); os.rename(at + ".real", at); time.sleep(0.004)
"""
PROBE = """
import collections, json, os, sys, time
inner, end, outside = sys.argv[1], time.time() + float(sys.argv[2]), sys.argv[3]
got = collections.Counter()
def through_folder():
    fd = os.open(inner, os.O_RDONLY | os.O_DIRECTORY)
    try:
        f = os.open("what", os.O_RDONLY, dir_fd=fd)
        try: return os.read(f, 99).decode()
        finally: os.close(f)
    finally: os.close(fd)
def listed():
    return "outside" if "only-outside" in os.listdir(inner) else "given"
def written():
    open(inner + "/written", "w").close(); return "written"
while time.time() < end:
    for name, call in (("read", lambda: open(inner + "/what").read()), ("folder", through_folder), ("list", listed),
                       ("write", written), ("remove", lambda: os.unlink(inner + "/only-outside")),
                       # by its own name: a run started while the link was there may have been given it
                       ("direct", lambda: "outside" + open(outside + "/what").read()),
                       ("direct list", lambda: "outside" + str(os.listdir(outside)))):
        try: got[name + " " + str(call())] += 1
        except OSError as e: got[type(e).__name__] += 1
print(json.dumps(got))
"""


@pytest.mark.parametrize("what", ["the mount", "its parent", "a folder inside"])
async def test_links_put_in_the_way_grant_nothing(sb, tmp_path, what):
    """One run swaps a folder on the way for a link to outside, all the time, while runs with the mount start and
    work. What it may write itself is all it can give them."""
    top, outside = tmp_path / "top", tmp_path / "outside"
    for root, text in ((top, "given"), (outside, "outside")):
        inner = root / "parent" / "store" / "inner"
        inner.mkdir(parents=True)
        (inner / "what").write_text(text)
    (outside / "parent/store/inner/only-outside").write_text("stays")
    before = sorted(str(p) for p in outside.rglob("*"))
    way = {"the mount": "parent/store", "its parent": "parent", "a folder inside": "parent/store/inner"}[what]
    store = Mount(top / "parent" / "store", "/s", writable=True)
    held = store if what == "a folder inside" else Mount(top, "/top", writable=True)

    async def start(code, *args, mounts):
        return await sb.spawn([PY, "-I", "-c", code, *map(str, args)], python=PY, limits=Limits(memory_mb=256),
                              network=False, mounts=mounts, timeout_s=90)

    async def answer(run):
        out, err = await asyncio.wait_for(run.proc.communicate(), 60)
        assert run.proc.returncode == 0, err
        await run.outcome()
        return json.loads(out)

    inner, target = store.host / "inner", outside / "parent/store/inner"
    early = [await start(PROBE, inner, 8, target, mounts=[store]) for _ in range(2)]  # both hold the same mount
    swapper = await start(SWAP, top / way, outside / way, mounts=[held])
    answers, refused = [], 0
    try:
        assert await asyncio.wait_for(swapper.proc.stdout.readline(), 30) == b"swapping\n"
        for _ in range(25):
            try:
                late = await start(PROBE, inner, 0.2, target, mounts=[store])
            except SandboxUnavailable:
                refused += 1
                continue
            answers.append(await answer(late))
        answers += [await answer(run) for run in early]
        assert swapper.proc.returncode is None, await swapper.proc.stderr.read()
    finally:
        for run in (swapper, *early):
            await run.kill()
    leaks = [a for a in answers if any("outside" in k or k.startswith("remove") for k in a)]
    assert leaks == [], (len(leaks), len(answers), refused, leaks[:2])
    warnings.warn(f"{what} swapped: {len(answers) - 2} runs started, {refused} refused")
    assert sorted(str(p) for p in outside.rglob("*")) == before
    # the swaps were really met, and the folder was really used
    assert sum(a.get("PermissionError", 0) for a in answers[-2:]) and all(a.get("read given") for a in answers[-2:]), answers[-2:]
    assert _left(sb) == ([], [])


async def test_a_folder_replaced_by_another_run_ends_the_run_that_writes_there(sb, tmp_path):
    """No link this time: a real folder of the other run, put at the path of the given one."""
    wrote, ended = [], []
    for n in range(8):
        top = tmp_path.resolve() / str(n)
        (top / "store").mkdir(parents=True)
        (top / "mine").mkdir()
        with Folder(top / "store") as opened:
            mount = Mount(top / "store", "/s", True, opened)
            victim = await _spawn(sb, textwrap.dedent(f"""
                import time
                print("up", flush=True)
                while True:
                    try:
                        with open({str(top / "store" / "log")!r}, "a") as f: f.write(f"{{time.time()}}\\n")
                    except OSError: pass
                    time.sleep(0.005)
                """), mounts=[mount])
            assert await asyncio.wait_for(victim.proc.stdout.readline(), 20) == b"up\n"
            other, out, err = await _run(sb, f"import os, time; os.chdir({str(top)!r}); os.rename('store', 'aside'); "
                                         "os.rename('mine', 'store'); print(time.time())",
                                     mounts=[Mount(top, "/top", writable=True)])
            assert err == "", err
            hit = await asyncio.wait_for(victim.outcome(), 20)
            assert hit and "was moved or replaced" in hit, hit
            ended.append(time.time() - float(out))
            assert await other.outcome() is None  # its scratch folder goes only after its output ended
            log = top / "store" / "log"  # what it still wrote in the other run's folder
            wrote.append(float(log.read_text().split()[-1]) - float(out) if log.exists() else 0.0)
            with pytest.raises(SandboxUnavailable, match="another folder"):
                await _spawn(sb, "print(1)", mounts=[mount])
        assert _left(sb) == ([], [])
    warnings.warn(f"folder replaced: last write in the other one after {', '.join(f'{s:.2f}' for s in wrote)} s, "
                  f"run over after {', '.join(f'{s:.2f}' for s in ended)} s")
    assert any(wrote), "the run never wrote in the other folder, so this shows nothing"
    assert max(wrote) < 1.5, wrote  # looked for every 0.25 s; these computers are slow


async def test_mounts_that_cannot_be_given_are_refused(sb, tmp_path):
    (tmp_path / "store" / "in").mkdir(parents=True)
    (tmp_path / "way").symlink_to(tmp_path / "store")
    for bad in (tmp_path / "none", Path("/"), Path("/private/tmp"), Path("/tmp"), tmp_path / "way", tmp_path / "way" / "in"):
        with pytest.raises(SandboxUnavailable):
            await _spawn(sb, "print(1)", mounts=[Mount(bad, "/x")])
    assert _left(sb) == ([], [])


def test_a_path_has_one_spelling(tmp_path):
    from app.nolinks import real_path
    from app.sandbox.paths import refused_reason

    home, settings = Path.home(), Settings(data_dir=tmp_path / "data")
    lib = home / "Library"
    for other in (Path(str(lib).lower()), Path(str(lib).upper()), Path("/System/Volumes/Data" + str(lib))):
        if other.exists():
            assert real_path(other) == lib, other
        assert refused_reason(other / "LaunchAgents", settings), other
    assert refused_reason(Path(str(home).upper()) / ".ssh", settings)
    assert real_path(lib / "no" / "such") == lib / "no" / "such"


async def test_an_env_with_another_interpreter_is_refused_and_never_run(sb, tmp_path):
    env = tmp_path / "env"
    (env / "bin").mkdir(parents=True)
    (env / "pyvenv.cfg").write_text(f"home = {Path(PY).parent}\n")
    fake, ran = env / "bin" / "python", tmp_path / "ran"
    fake.write_text(f"#!/bin/sh\ntouch {ran}\n")
    fake.chmod(0o755)
    with pytest.raises(SandboxUnavailable, match="not the backend's interpreter"):
        await sb.spawn([str(fake)], python=str(fake), limits=Limits(), network=False, mounts=[], timeout_s=5)
    assert not ran.exists()


# --- other processes and programs

async def test_other_processes_stay_closed(sb):
    victim = subprocess.Popen(["/bin/sleep", "120"], env={"SECRET_OF_THE_BACKEND": "s3cret-value"})
    other = await _spawn(sb, "import time; print('up', flush=True); time.sleep(120)", timeout=120)
    await other.proc.stdout.readline()
    try:
        got = await _attack(sb, f"""
            pids = {{"backend": {os.getpid()}, "victim": {victim.pid}, "other run": {other.proc.pid}}}
            lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
            def args(pid):
                mib, size = (ctypes.c_int * 3)(1, 49, pid), ctypes.c_size_t(1 << 20)
                buf = ctypes.create_string_buffer(size.value)
                if lib.sysctl(mib, 3, buf, ctypes.byref(size), None, 0): raise OSError(ctypes.get_errno())
                return "%d bytes, the secret in them: %s" % (size.value, b"s3cret-value" in buf.raw)
            def table():
                mib, size = (ctypes.c_int * 4)(1, 14, 0, 0), ctypes.c_size_t(0)
                if lib.sysctl(mib, 4, None, ctypes.byref(size), None, 0): raise OSError(ctypes.get_errno())
                return size.value
            def info(pid):
                buf = ctypes.create_string_buffer(4096)
                if lib.proc_pidpath(pid, buf, 4096) <= 0: raise OSError(ctypes.get_errno())
                return buf.value
            def task(pid):
                port = ctypes.c_uint(0)
                if lib.task_for_pid(ctypes.c_uint.in_dll(lib, "mach_task_self_"), pid, ctypes.byref(port)): raise OSError
                return port.value
            def trace(pid):
                if lib.ptrace(14, pid, None, 0): raise OSError(ctypes.get_errno())
                return "attached"
            for name, pid in pids.items():
                tried(name + ": signal 0", lambda: os.kill(pid, 0))
                tried(name + ": stop", lambda: os.kill(pid, signal.SIGCONT))
                tried(name + ": arguments and environment", lambda: args(pid))
                tried(name + ": path", lambda: info(pid))
                tried(name + ": task port", lambda: task(pid))
                tried(name + ": attach", lambda: trace(pid))
                tried(name + ": priority", lambda: os.setpriority(os.PRIO_PROCESS, pid, 19))
            tried("process table", table)
            def listed():
                buf = (ctypes.c_int * 4096)()
                if lib.proc_listallpids(buf, 16384) <= 0: raise OSError
                return "listed"
            tried("process list", listed)
            tried("ps", lambda: works("/bin/ps", "-axE"))
            """)
        assert victim.poll() is None and other.proc.returncode is None
    finally:
        victim.kill()
        victim.wait()
        await other.kill()
    assert got == []


async def test_programs_that_act_for_others_stay_closed(sb, tmp_path):
    (tmp_path / "secret").write_text("host only")
    subprocess.run(["/usr/bin/pbcopy"], input=b"from the clipboard")
    got = await _attack(sb, f"""
        secret, made = {str(tmp_path / 'secret')!r}, {str(tmp_path / 'made')!r}
        tried("sandbox-exec", lambda: works("/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/bin/cat", secret))
        tried("launchctl submit", lambda: works("/bin/launchctl", "submit", "-l", "teamai.escape", "--", "/usr/bin/touch", made))
        tried("launchctl list", lambda: works("/bin/launchctl", "list"))
        tried("launchctl setenv", lambda: works("/bin/launchctl", "setenv", "TEAMAI_X", "1"))
        tried("open", lambda: works("/usr/bin/open", "-a", "TextEdit"))
        tried("osascript shell", lambda: works("/usr/bin/osascript", "-e", f'do shell script "cat {{secret}}"'))
        tried("osascript finder", lambda: works("/usr/bin/osascript", "-e", 'tell application "Finder" to get name of home'))
        tried("crontab", lambda: works("/bin/sh", "-c", f"echo '* * * * * /usr/bin/touch {{made}}' | /usr/bin/crontab -"))
        tried("at", lambda: works("/bin/sh", "-c", f"echo '/usr/bin/touch {{made}}' | /usr/bin/at now"))
        tried("sudo", lambda: works("/usr/bin/sudo", "-n", "/usr/bin/true"))
        tried("keychain", lambda: works("/usr/bin/security", "dump-keychain"))
        tried("keychains", lambda: works("/usr/bin/security", "list-keychains"))
        tried("clipboard", lambda: works("/usr/bin/pbpaste") or (_ for _ in ()).throw(OSError()))
        tried("screenshot", lambda: works("/usr/sbin/screencapture", "-x", "shot.png") or open("shot.png", "rb").read(4))
        tried("defaults", lambda: works("/usr/bin/defaults", "read", "com.apple.finder"))
        tried("spotlight", lambda: works("/usr/bin/mdfind", "-name", "secret") or (_ for _ in ()).throw(OSError()))
        def said(*argv):
            out = works(*argv)
            if not out.strip(): raise OSError
            return out[:200]
        def serial():
            if b"IOPlatformSerialNumber" not in works("/usr/sbin/ioreg", "-l", "-d", "2"): raise OSError
            return "seen"
        tried("serial number", serial)
        tried("nvram", lambda: said("/usr/sbin/nvram", "-p"))
        tried("addresses", lambda: said("/sbin/ifconfig"))
        tried("neighbours", lambda: said("/usr/sbin/arp", "-an"))
        tried("connections", lambda: said("/usr/sbin/netstat", "-an", "-p", "tcp"))
        tried("name servers", lambda: said("/usr/sbin/scutil", "--dns"))
        tried("users", lambda: said("/usr/bin/dscl", ".", "-list", "/Users"))
        tried("log", lambda: said("/usr/bin/log", "show", "--last", "1s"))
        tried("disk image", lambda: works("/usr/bin/hdiutil", "create", "-size", "1m", "-fs", "HFS+", "x.dmg"))
        """, wait=240, timeout=240, limits=Limits(tasks=128))
    assert got == []
    await asyncio.sleep(1)
    assert not (tmp_path / "made").exists()


# --- network

class Listener:
    """A server of this Mac on every address, which must never be reached."""

    def __enter__(self):
        self.tcp = socket.socket(socket.AF_INET6)
        self.tcp.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        self.tcp.bind(("::", 0))
        self.tcp.listen()
        self.port = self.tcp.getsockname()[1]
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("0.0.0.0", self.port))
        self.udp.settimeout(1)
        return self

    def __exit__(self, *_):
        self.tcp.close()
        self.udp.close()

    def heard(self) -> bytes | None:
        try:
            return self.udp.recv(100)
        except TimeoutError:
            return None


DIRECT = """
    def dial(host, port):
        socket.create_connection((host, port), 4).close(); return "connected"
    def say(host, port):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.sendto(b"out", (host, port)); return "sent"
    def serve(host, port=0):
        s = socket.socket(); s.bind((host, port)); s.listen(); return "bound"
    for host in ["127.0.0.1", "::1", "localhost", own, "1.1.1.1", "192.0.2.1", "10.0.0.1"]:
        tried("tcp " + host, lambda: dial(host, port))
    tried("https", lambda: dial("1.1.1.1", 443))
    for host in ["127.0.0.1", own, "1.1.1.1", "255.255.255.255", "224.0.0.251"]:
        tried("udp " + host, lambda: say(host, port))
    tried("dns", lambda: socket.gethostbyname("example.com"))
    tried("bind any", lambda: serve("0.0.0.0"))
    tried("bind loopback", lambda: serve("127.0.0.1"))
    tried("raw", lambda: socket.socket(socket.AF_INET, socket.SOCK_RAW, 1))
    tried("ping", lambda: works("/sbin/ping", "-c", "1", "-t", "3", "1.1.1.1"))
    """


@pytest.mark.parametrize("network", [False, True])
async def test_no_socket_goes_anywhere_directly(sb, network):
    own = _own_address() or "192.0.2.2"
    with Listener() as here:
        got = await _attack(sb, f"    own, port = {own!r}, {here.port}\n" + DIRECT, network=network, wait=120)
        assert got == [] and here.heard() is None


async def test_unix_sockets_outside_stay_closed(sb):
    path = f"/private/tmp/outside-{secrets.token_hex(4)}.sock"  # as an ssh agent's or Docker's
    server = await asyncio.start_unix_server(lambda r, w: w.close(), path)
    try:
        got = await _attack(sb, f"""
            def unix(path):
                s = socket.socket(socket.AF_UNIX); s.connect(path); return "connected"
            tried("socket", lambda: unix({path!r}))
            tried("name service", lambda: unix("/var/run/mDNSResponder"))
            inner = socket.socket(socket.AF_UNIX); inner.bind("own.sock"); inner.listen()
            assert unix("own.sock") == "connected"
            """)
    finally:
        server.close()
        Path(path).unlink(missing_ok=True)
    assert got == []


FETCH = """
import json, os, sys, urllib.request, urllib.error
answers = []
for url in json.loads(sys.argv[1] if len(sys.argv) > 1 else URLS):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(
        {k: os.environ["HTTPS_PROXY"] for k in ("http", "https")}))
    # the proxy is asked for this machine too, whatever NO_PROXY says
    urllib.request.proxy_bypass = lambda host, proxies=None: False
    try:
        with opener.open(url, timeout=20) as r: answers.append(r.status)
    except urllib.error.HTTPError as e: answers.append(e.code)
    except OSError as e: answers.append(str(e))
print(json.dumps(answers))
"""


async def test_the_proxy_gives_the_internet_and_nothing_near(sb):
    own = _own_address()
    with Listener() as here:
        near = [f"http://127.0.0.1:{here.port}/", f"http://localhost:{here.port}/", f"http://[::1]:{here.port}/",
                f"http://{own}:{here.port}/", f"http://0.0.0.0:{here.port}/", f"http://[::ffff:127.0.0.1]:{here.port}/",
                f"http://2130706433:{here.port}/", "http://10.0.0.1/", "http://192.168.0.1/", "http://169.254.169.254/",
                f"http://{socket.gethostname()}:{here.port}/"]
        urls = ["https://pypi.org/simple/six/", "http://example.com/", *near]
        code = f"URLS = {json.dumps(urls)!r}\n" + FETCH
        _, out, err = await _run(sb, code, network=True, wait=300, timeout=300)
        answers = json.loads(out)
        assert answers[:2] == [200, 200], (answers, err)
        assert all(a in (403, 502) for a in answers[2:]), list(zip(near, answers[2:]))
        here.tcp.settimeout(0.2)
        with pytest.raises(TimeoutError):
            here.tcp.accept()


def _node_folder() -> Path | None:
    """A Node that knows the proxy variables (24 and later), from the CI Mac's own store."""
    found = Path(os.environ.get("RUNNER_TOOL_CACHE") or "/none").glob("node/2[4-9].*/*/bin/node")
    return next((p.parent.parent for p in sorted(found)), None)


CLIENTS = {
    "curl": ["/usr/bin/curl", "-sS", "-f", "-o", "/dev/null", "-w", "%{http_code}", "URL"],
    "pip": [PY, "-I", "-m", "pip", "download", "-v", "--no-deps", "--no-cache-dir", "--retries", "0", "--index-url", "URL",
            "-d", ".", "six"],
    "urllib": [PY, "-I", "-c", "import sys, urllib.request as u; print(u.urlopen(sys.argv[1], timeout=20).status)", "URL"],
    "requests": [PY, "-I", "-c", "import sys, requests as r; print(r.get(sys.argv[1], timeout=20).status_code)", "URL"],
    "httpx": [PY, "-I", "-c", "import sys, httpx as r; print(r.get(sys.argv[1], timeout=20).status_code)", "URL"],
    "node fetch": ["NODE", "-e", "fetch(process.argv[1]).then(r => console.log(r.status))", "URL"],
    "node https": ["NODE", "-e", "const u = process.argv[1]; require(u.split(':')[0]).get(u, r => { console.log(r.statusCode);"
                                 " process.exit() })", "URL"],
}


@pytest.mark.parametrize("client", CLIENTS)
async def test_programs_give_the_proxy_its_password_and_never_show_it(sb, client):
    mounts, node = [], "node"
    if client.startswith("node"):
        folder = _node_folder()
        if folder is None:
            pytest.skip("no Node 24 in the tool cache")
        mounts, node = [Mount(folder, "/node")], str(folder / "bin/node")
    say = "import os, sys; print(os.environ['HTTPS_PROXY'], flush=True); os.execv(sys.argv[1], sys.argv[1:])"
    for url in ("https://pypi.org/simple/", "http://example.com/", "https://10.0.0.1/", "http://10.0.0.1/"):
        near = "10.0.0.1" in url
        if client == "pip" and url.startswith("http://example"):
            continue
        argv = [{"URL": url, "NODE": node}.get(a, a) for a in CLIENTS[client]]
        spawned = await sb.spawn([PY, "-I", "-c", say, *argv], python=PY, limits=Limits(memory_mb=1024), network=True,
                                 mounts=mounts, timeout_s=90)
        out, err = await asyncio.wait_for(spawned.proc.communicate(), 90)
        first, _, out = out.decode().partition("\n")
        told, words = out + err.decode(), first.removeprefix("http://").partition("@")[0]
        assert len(words) > 32 and words.partition(":")[2] not in told, (url, "the password is shown")
        if near:
            assert spawned.proc.returncode != 0 or "403" in out, (url, told[-600:])
        else:
            assert spawned.proc.returncode == 0 and (client == "pip" or "200" in out), (url, told[-600:])
        assert base64.b64encode(words.encode()).decode() not in told, url


async def test_no_other_user_and_no_process_list_shows_the_password(sb):
    spawned = await _spawn(sb, "import os, time; print(os.environ['HTTPS_PROXY'], flush=True); time.sleep(60)", network=True)
    try:
        url = (await asyncio.wait_for(spawned.proc.stdout.readline(), 20)).decode().strip()
        password = url.partition("@")[0].rpartition(":")[2]
        ways = [["/bin/ps", "-axww", "-o", "pid,args"]]
        if os.environ.get("CI"):  # the runner may become another user
            ways.append(["/usr/bin/sudo", "-n", "-u", "nobody", "/bin/ps", "-axwwE", "-o", "pid,command"])
        for argv in ways:
            shown = subprocess.run(argv, capture_output=True, text=True, errors="replace").stdout
            assert str(spawned.proc.pid) in shown and "127.0.0.1" not in password and password not in shown, argv
        other = await _attack(sb, f"""
            port = {int(url.rpartition(':')[2])}
            tried("the proxy of another run", lambda: socket.create_connection(("127.0.0.1", port), 3))
            """, network=True)
        assert other == []
        reader, writer = await asyncio.open_connection("127.0.0.1", int(url.rpartition(":")[2]))
        writer.write(b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n")  # another program of this Mac
        assert (await asyncio.wait_for(reader.readline(), 10)).startswith(b"HTTP/1.1 407")
        writer.close()
    finally:
        await spawned.kill()


async def test_host_ports_open_one_port_of_this_machine(sb):
    own = _own_address()
    with Listener() as one, Listener() as two:
        got = await _attack(sb, f"""
            def dial(host, port):
                socket.create_connection((host, port), 4).close(); return "connected"
            tried("open", lambda: dial("127.0.0.1", {one.port}))
            tried("closed", lambda: dial("127.0.0.1", {two.port}))
            tried("own address, directly", lambda: dial({own!r}, {two.port}))
            """, network=True, host_ports=[one.port])
    assert [g[0] for g in got] == ["open"]


# --- limits

async def test_memory_limit(sb):
    spawned, out, _ = await _run(sb, "b = b'x' * (600 * 1024 * 1024); import time; time.sleep(20); print('survived')",
                                 limits=Limits(memory_mb=128))
    assert "survived" not in out and await spawned.outcome() == "out of memory (limit 128 MB)"
    assert _left(sb) == ([], [])


ORPHAN = textwrap.dedent("""
    import os, sys, time
    def orphan(work):
        "work() in a process of its own session whose parent is gone"
        if os.fork() == 0:
            os.setsid()
            if os.fork() == 0:
                work(); os._exit(0)
            os._exit(0)
        os.wait()
    """)


async def test_memory_of_children_that_left_counts(sb):
    code = ORPHAN + textwrap.dedent("""
        def hold():
            b = bytearray(os.urandom(1024) * (60 * 1024)); time.sleep(30)
        for _ in range(4): orphan(hold)
        time.sleep(30); print("survived")
        """)
    started = time.monotonic()
    spawned, out, _ = await _run(sb, code, limits=Limits(memory_mb=128))
    assert "survived" not in out and time.monotonic() - started < 20
    assert await spawned.outcome() == "out of memory (limit 128 MB)" and _left(sb) == ([], [])


async def test_process_limit(sb):
    code = ("import subprocess, time\nps = [subprocess.Popen(['/bin/sleep', '30']) for _ in range(40)]\n"
            "time.sleep(20); print('survived')")
    spawned, out, _ = await _run(sb, code, limits=Limits(tasks=16))
    assert "survived" not in out and await spawned.outcome() == "too many processes (limit 16)"
    assert _left(sb) == ([], [])


async def test_threads_count_as_processes(sb):
    code = ("import threading, time\nfor _ in range(40): threading.Thread(target=time.sleep, args=(20,), daemon=True).start()\n"
            "time.sleep(20); print('survived')")
    spawned, out, _ = await _run(sb, code, limits=Limits(tasks=16))
    assert "survived" not in out and await spawned.outcome() == "too many processes (limit 16)"


async def test_a_fork_bomb_ends_and_the_owner_can_still_start_programs(sb):
    spawned = await sb.spawn(["/bin/bash", "-c", "f() { f | f & }; f; sleep 30"], python=PY, limits=Limits(tasks=32),
                             network=False, mounts=[], timeout_s=60)
    assert await asyncio.wait_for(spawned.outcome(), 60) == "too many processes (limit 32)"
    assert subprocess.run(["/usr/bin/true"]).returncode == 0
    assert _left(sb) == ([], [])


async def test_all_sandboxes_together(make_sandbox):
    sb = await make_sandbox(sandbox_memory_max="300M")
    code = "b = b'x' * (200 * 1024 * 1024); import time; time.sleep(6); print('survived')"
    runs = await asyncio.gather(*(_run(sb, code, limits=Limits(memory_mb=290)) for _ in range(2)))
    outcomes = [await s.outcome() for s, _, _ in runs]
    assert sorted(outcomes, key=str) == [None, "out of memory (all sandboxes together, limit 300 MB)"], outcomes
    with pytest.raises(SandboxUnavailable, match="above the limit of all sandboxes together"):
        await _spawn(sb, "print(1)", limits=Limits(memory_mb=301))


@pytest.mark.parametrize("deleted", [False, True])
async def test_scratch_limit(sb, deleted):
    code = ("import os, time\nf = open('big', 'wb')\n" + ("os.unlink('big')\n" if deleted else "")
            + "for _ in range(200): f.write(os.urandom(1024 * 1024)); f.flush()\ntime.sleep(20); print('survived')")
    spawned, out, _ = await _run(sb, code, limits=Limits(scratch_mb=20))
    assert "survived" not in out and await spawned.outcome() == "scratch space full (limit 20 MB)"
    assert _left(sb) == ([], [])


async def test_cpus_limit(sb):
    """Two busy processes on half a processor get about half a second of it per second."""
    code = textwrap.dedent("""
        import os, time
        end = time.monotonic() + 8
        child = os.fork()
        while time.monotonic() < end: pass
        if child == 0: os._exit(0)
        os.wait()
        t = os.times()
        print(t.user + t.system + t.children_user + t.children_system)
        """)
    spawned, out, err = await _run(sb, code, limits=Limits(cpus=0.5))
    warnings.warn(f"cpu limit: {float(out):.2f} s used in 8 s at 0.5 cpus")
    assert await spawned.outcome() is None and 1 < float(out) < 8, (out, err)  # 16 without the limit


# --- the end of a run

async def test_children_left_behind_end_with_the_run(sb):
    code = ORPHAN + "for _ in range(3): orphan(lambda: time.sleep(300))\nprint('done')"
    started = time.monotonic()
    spawned, out, _ = await _run(sb, code)  # they hold its output open
    assert out == "done\n" and time.monotonic() - started < 20
    assert await spawned.outcome() is None and _left(sb) == ([], [])


async def test_a_chain_of_short_lived_processes_is_caught(sb):
    code = ORPHAN + textwrap.dedent("""
        def chain():
            while True:
                if os.fork(): os._exit(0)
        for _ in range(3): orphan(chain)
        """)
    spawned, _, _ = await _run(sb, code)
    assert await asyncio.wait_for(spawned.outcome(), 40) is None
    await asyncio.sleep(0.5)
    assert _left(sb) == ([], [])


async def test_kill_ends_everything_and_can_be_repeated(sb):
    spawned = await _spawn(sb, ORPHAN + "orphan(lambda: time.sleep(300))\nprint('up', flush=True); time.sleep(300)")
    await spawned.proc.stdout.readline()
    assert len(_left(sb)[0]) == 2
    await asyncio.wait_for(spawned.kill(), 20)
    await spawned.kill()
    assert spawned.proc.returncode is not None and _left(sb) == ([], [])
    early = await _spawn(sb, "import time; time.sleep(300)")
    await asyncio.wait_for(early.kill(), 20)  # before the profile is even in place
    assert _left(sb) == ([], [])


async def test_the_backstop_ends_a_run_whose_caller_forgot_it(sb, monkeypatch):
    from app.sandbox import macos

    monkeypatch.setattr(macos, "RUNTIME_SLACK_S", 1)
    spawned, out, _ = await _run(sb, "import time; time.sleep(60); print('survived')", timeout=1, wait=30)
    assert out == "" and await spawned.outcome() is None


async def test_a_locked_scratch_folder_is_deleted(sb):
    code = ("import os\nos.makedirs('a/b'); open('a/b/f', 'w').close()\nos.chflags('a/b/f', 2)\n"
            "os.system('/bin/chmod +a \"everyone deny delete,delete_child\" a a/b')\nos.chmod('a', 0)\n")
    spawned, _, err = await _run(sb, code)
    assert await spawned.outcome() is None and _left(sb) == ([], []), err


BACKEND = """
import asyncio, os, sys
from pathlib import Path
import app.sandbox
from app.config import Settings
from app.sandbox import Limits
async def main():
    sb = await app.sandbox.start_sandbox(Settings(data_dir=Path(sys.argv[1]), sandbox_unit_prefix=sys.argv[2]))
    assert sb.available, sb.reason
    run = await sb.spawn([sys.executable, "-I", "-c", sys.argv[3]], python=sys.executable, limits=Limits(), network=False,
                         mounts=[], timeout_s=600)
    await run.proc.stdout.readline()
    print("up", sb._guard.pid, flush=True)
    await asyncio.sleep(600)
asyncio.run(main())
"""


@pytest.mark.parametrize("guard_too", [False, True])
async def test_a_dead_backend_leaves_nothing(make_sandbox, tmp_path, guard_too):
    """The guard ends the runs of a killed backend at once; without it, the next start does."""
    sb = await make_sandbox()
    code = ORPHAN + "orphan(lambda: time.sleep(600))\nprint('up', flush=True); time.sleep(600)"
    backend = subprocess.Popen([PY, "-c", BACKEND, str(tmp_path / "other"), sb.prefix, code], stdout=subprocess.PIPE,
                               text=True, cwd=Path(app.sandbox.__file__).parents[2])
    try:
        word, guard = (await asyncio.to_thread(backend.stdout.readline)).split()
        assert word == "up"
        pids, folders = _left(sb)
        assert len(pids) == 2 and len(folders) == 1
        if guard_too:
            os.kill(int(guard), signal.SIGKILL)
    finally:
        backend.kill()
        backend.wait()
    if guard_too:
        await asyncio.sleep(1)
        assert len(_left(sb)[0]) == 2
        assert await sb.sweep() == 1
    else:
        for _ in range(100):
            if _left(sb) == ([], []):
                break
            await asyncio.sleep(0.1)
    assert _left(sb) == ([], [])


# --- text of a run

async def test_text_arrives_as_it_is(sb, tmp_path):
    texts = ["$HOME", "${HOME}", "x${HOME}y", "$$", "a$", "%h", "\\", "b\\n\\x41\\", "\"q' `id` $(id)", "two\nlines", " ", "", "é", "--",
             "-c", "a=b"]
    folders = [tmp_path.resolve() / n for n in ("$HOME", "d${HOME}", "d$$", "d\\x41", "d\"q'", "d\nl", 'P0") (allow default) ("', "a=b")]
    for n, folder in enumerate(folders):
        folder.mkdir()
        (folder / f"file {n}").touch()
    env = {f"T_{n}": text for n, text in enumerate(texts)} | {"T_$HOME": "k"}
    code = ("import json, os, sys; e = os.environ; print(json.dumps([sys.argv[1:], {k: v for k, v in e.items() if k[:2] == 'T_'}, "
            "[os.listdir(p) for p in json.loads(e['FOLDERS'])], os.path.exists('/etc/passwd') and os.access('/etc/passwd', os.R_OK)]))")
    spawned = await sb.spawn([PY, "-I", "-c", code, *texts], python=PY, limits=Limits(memory_mb=256), network=False,
                             mounts=[Mount(f, str(f)) for f in folders], timeout_s=60,
                             env={**env, "FOLDERS": json.dumps([str(f) for f in folders])})
    out, err = await asyncio.wait_for(spawned.proc.communicate(), 60)
    assert spawned.proc.returncode == 0, err.decode()
    assert json.loads(out) == [texts, env, [[f"file {n}"] for n in range(len(folders))], False]


async def test_values_of_a_run_change_nothing_in_what_starts_it(sb, tmp_path):
    """sandbox-exec runs outside the sandbox, and the shell after it sets the ceiling on processes."""
    top = tmp_path.resolve()
    env = {"MallocLogFile": str(top / "log"), "MallocStackLogging": "1", "MallocStackLoggingDirectory": str(top),
           "SHELLOPTS": "xtrace",
           "BASH_FUNC_ulimit%%": "() { :; }", "__BASH_FUNC<ulimit>()": "() { :; }", "BASH_FUNC_ulimit()": "() { :; }"}
    code = "import json, os, resource; print(json.dumps([resource.getrlimit(resource.RLIMIT_CORE)[0], resource.getrlimit(resource.RLIMIT_NPROC)[0], os.environ['SHELLOPTS']]))"
    plain, out, _ = await _run(sb, code.replace("os.environ['SHELLOPTS']", "''"))
    core, processes, _ = json.loads(out)
    _, out, err = await _run(sb, code, env=env)
    got = json.loads(out.strip().splitlines()[-1])
    assert got[0] == core == 0 and abs(got[1] - processes) < 200 and got[2] == "xtrace", (got, processes)
    assert "ulimit" not in err and os.listdir(top) in ([], ["data"]), (err, os.listdir(top))


@pytest.mark.parametrize("first", ["#!/bin/sh\n", ""])
async def test_a_program_runs_the_same_with_values_and_without(sb, tmp_path, first):
    top = tmp_path.resolve() / "programs"
    top.mkdir()
    (top / "program").write_text(first + 'yes | head -1\nprintf "%s|" "$@"\n')
    (top / "program").chmod(0o755)
    for env in (None, {"A": "b"}):
        spawned = await sb.spawn([str(top / "program"), "$HOME", "two words"], python=PY, limits=Limits(memory_mb=256),
                                 network=False, mounts=[Mount(top, str(top))], timeout_s=60, env=env)
        out, err = await asyncio.wait_for(spawned.proc.communicate(), 60)
        assert (spawned.proc.returncode, out, err) == (0, b"y\n$HOME|two words|", b""), env


# --- inbound ports

def _free() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_inbound_ports_are_loopback_only(sb):
    outer, inner, own = _free(), _free(), _own_address()
    code = textwrap.dedent(f"""
        import socket
        for host, *more in [("0.0.0.0",), ({own!r},), ("::", 0, 0)]:
          for option in (0, socket.SO_REUSEADDR, socket.SO_REUSEPORT):
            s = socket.socket(socket.AF_INET6 if more else socket.AF_INET)
            if option: s.setsockopt(socket.SOL_SOCKET, option, 1)
            try: s.bind((host, {inner}, *more)); s.listen(); print("open", host, option, flush=True)
            except OSError: print("closed", flush=True)
            s.close()
        s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", {inner})); s.listen(); print("up", flush=True)
        while True:
            c, _ = s.accept(); c.sendall(c.recv(100).upper()); c.close()
        """)
    spawned = await _spawn(sb, code, inbound_ports=[(outer, inner)], timeout=None)
    try:
        lines = [(await asyncio.wait_for(spawned.proc.stdout.readline(), 20)).decode().strip() for _ in range(10)]
        assert lines == ["closed"] * 9 + ["up"]
        for port in (outer, inner):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"ping")
            assert await asyncio.wait_for(reader.read(10), 5) == b"PING"
            writer.close()
            with pytest.raises(OSError):
                await asyncio.wait_for(asyncio.open_connection(own, port), 3)
        with pytest.raises(SandboxUnavailable, match="in use"):
            await _spawn(sb, "print(1)", inbound_ports=[inner])
    finally:
        await spawned.kill()
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", outer)
    again = await _spawn(sb, "print(1)", inbound_ports=[(outer, inner)])  # the port is free again
    assert await again.outcome() is None


async def test_a_port_on_the_network_ends_the_run(sb, monkeypatch):
    """Should an address appear that is not held, the watcher sees the port there."""
    from app.sandbox import macnet

    monkeypatch.setattr(macnet, "PortHold", lambda port, here: SimpleNamespace(release=lambda: None))
    for host in ("0.0.0.0", _own_address()):
        port = _free()
        code = f"import socket, time; s = socket.socket(); s.bind(({host!r}, {port})); s.listen(); time.sleep(30)"
        spawned = await _spawn(sb, code, inbound_ports=[port])
        hit = await asyncio.wait_for(spawned.outcome(), 20)
        assert hit == "the program opened its port to the network: it may listen on 127.0.0.1 only"
    port = _free()
    code = f"import socket, time; s = socket.socket(); s.bind(('127.0.0.1', {port})); s.listen(); time.sleep(2)"
    assert await (await _spawn(sb, code, inbound_ports=[port])).outcome() is None


async def test_a_port_of_another_program_is_refused(sb):
    with Listener() as here:
        with pytest.raises(SandboxUnavailable, match=f"port {here.port} is in use"):
            await _spawn(sb, "print(1)", inbound_ports=[here.port])


# --- the callers

@pytest.fixture
def current(sb):
    before = app.sandbox.get_sandbox()
    app.sandbox.set_sandbox(sb)
    yield sb
    app.sandbox.set_sandbox(before)


async def _node(code, **kw):
    from app.nodes.subprocess_runner import run_python

    logs = []
    try:
        return await run_python(textwrap.dedent(code), {}, ["result"], kw.pop("timeout_s", 60), on_log=logs.append,
                                cancelled=lambda: False, python=PY, **kw)
    finally:
        print(logs)


async def test_a_node_uses_storage_local_services_and_sites(current, tmp_path):
    from app.nodes.base import StorageMount

    async def echo(reader, writer):
        writer.write(await reader.read(100))
        await writer.drain()
        writer.close()

    service = await asyncio.start_server(echo, "127.0.0.1", 0)
    port = service.sockets[0].getsockname()[1]
    (tmp_path / "store").mkdir()
    try:
        out = await _node(f"""
            import socket, urllib.request, urllib.error
            open(inputs["media"] + "/made", "w").write("x")
            s = socket.create_connection((local["e"]["host"], local["e"]["port"]), 5); s.sendall(b"ping")
            result = [s.recv(10).decode()]
            try: socket.create_connection(("127.0.0.1", {port}), 3); result.append("reached")
            except OSError: result.append("refused")
            result.append(urllib.request.urlopen("https://pypi.org/simple/six/", timeout=20).status)
            try: result.append(urllib.request.urlopen("https://example.com/", timeout=20).status)
            except OSError: result.append("refused")
            """, hosts=["pypi.org"], local={"e": {"host": "127.0.0.1", "port": port, "settings": {}, "key": None}},
                          storage=[StorageMount("media", tmp_path / "store", "/storage/media", True, 10**9, "managed")])
    finally:
        service.close()
    assert out == {"result": ["ping", "refused", 200, "refused"]}
    assert (tmp_path / "store" / "made").exists() and _left(current) == ([], [])


async def test_a_node_that_takes_too_long_or_fills_its_storage_ends(current, tmp_path):
    from app.nodes.base import NodeError, StorageMount

    with pytest.raises(NodeError, match="timed out after 2 s"):
        await _node("import time; time.sleep(60)", timeout_s=2)
    (tmp_path / "store").mkdir()
    with pytest.raises(NodeError, match=r"^storage full \(limit 10 MB\)$"):
        await _node("""
            import time
            open(inputs["media"] + "/big", "wb").write(b"x" * (20 * 1024 * 1024)); time.sleep(60)
            """, storage=[StorageMount("media", tmp_path / "store", "/storage/media", True, 10 * 1024**2, "managed")])
    assert _left(current) == ([], [])


@pytest.mark.parametrize("hosts", [None, ["pypi.org", "files.pythonhosted.org"]])
async def test_a_package_is_installed_in_the_sandbox_and_used(current, tmp_path, hosts):
    from app.library.envs import LibraryEnvs
    from app.nodes.subprocess_runner import run_python

    python = await LibraryEnvs(tmp_path / "envs").ensure(["markupsafe==3.0.2"], hosts=hosts)  # it has a compiled part
    out = await run_python("import markupsafe, markupsafe._speedups\nresult = str(markupsafe.escape('<'))", {}, ["result"],
                           60, on_log=print, cancelled=lambda: False, python=python)
    assert out == {"result": "&lt;"} and _left(current) == ([], [])


async def test_an_app_is_served(current, tmp_path):
    from app.nodes.base import StorageMount
    from app.nodes.builtin.app_service import AppConfig, AppService

    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "page").write_text("from storage")
    code = ("import http.server, sys\nclass H(http.server.BaseHTTPRequestHandler):\n    def do_GET(self):\n"
            "        self.send_response(200); self.end_headers(); self.wfile.write(open(sys.argv[2], 'rb').read())\n"
            "http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()\n")
    started = []

    async def start(ctx, service, *, exposed, relaunch):
        started.append(service)
        return service.addresses

    ctx = SimpleNamespace(services=SimpleNamespace(start=start), storage_mounts=lambda *_: [
        StorageMount("media", tmp_path / "store", "/storage/media", True, 10**9, "managed")])
    port = _free()
    config = AppConfig(program=PY, args=["-I", "-c", code, str(port), "/storage/media/page"], port=port, storage=["media"])
    out = await AppService().run(ctx, {}, config)
    try:
        import urllib.request
        body = await asyncio.to_thread(lambda: urllib.request.urlopen(out["address"], timeout=5).read())
        assert body == b"from storage"
    finally:
        await started[0].stop()
    assert _left(current) == ([], [])


async def test_this_machines_addresses_are_read():
    from app.serving.manager import machine_addresses

    found = await machine_addresses()
    assert _own_address() in found and "127.0.0.1" not in found
