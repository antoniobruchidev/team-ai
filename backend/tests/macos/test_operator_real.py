"""The Operator's processes with the real sudo, the real user and the real programs, on a throwaway Mac that
scripts/macos/test-operator.sh has set up. Run as the owner, who may do nothing but what the sudo rule says."""

import asyncio
import os
import pwd
import signal
import subprocess
import sys
import time

import pytest

from app.config import Settings
from app.operator import files, macproc
from app.operator.agents import server_proc
from app.operator.agents.base import LaunchContext
from app.operator.agents.codex import SIGN_IN, CodexAgent
from app.operator.launcher import Launcher, SpawnSpec

pytestmark = pytest.mark.skipif(sys.platform != "darwin" or os.environ.get("TEAMAI_MAC_OPERATOR") != "1",
                                reason="needs a throwaway Mac with the Operator's user")
OP = "harness-operator"


@pytest.fixture
def settings():
    return Settings(operator_os_user=OP, operator_dir="/private/var/lib/harness/operator",
                    operator_python=f"{files.OPERATOR_HOME}/mcp-venv/bin/python",
                    operator_repos="/private/var/lib/harness/repos", codex_start_timeout_s=60)


def ps(pid: int) -> list[str]:
    return subprocess.run(["/bin/ps", "-o", "ppid=,ruid=,uid=,ucomm=", "-p", str(pid)], capture_output=True,
                          text=True).stdout.split()


def of_the_operator() -> list[str]:
    """What runs as the Operator's user, without what macOS itself starts for each user."""
    uid = str(pwd.getpwnam(OP).pw_uid)
    lines = subprocess.run(["/bin/ps", "-ww", "-U", uid, "-o", "command="], capture_output=True, text=True).stdout.splitlines()
    print("runs as the Operator:", lines)
    return [line for line in lines if not line.startswith(("/usr/sbin/", "/usr/libexec/", "/System/", "(", "<"))]


async def app_server(settings) -> asyncio.subprocess.Process:
    codex = f"{files.OPERATOR_HOME}/.local/bin/codex"
    return await asyncio.create_subprocess_exec(
        *settings.operator_sudo, "-u", OP, "--", codex, "app-server", "--listen",
        f"ws://127.0.0.1:{server_proc.free_port()}", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, cwd="/", start_new_session=True)


async def below(pid: int) -> list[int]:
    for _ in range(200):
        if found := server_proc.user_pids(pid, OP):
            return found
        await asyncio.sleep(0.05)
    raise AssertionError(f"no process of {OP} below {pid}: {ps(pid)}")


@pytest.mark.parametrize("which", ["launchd", "this one", "its parent"])
def test_the_kernels_record_agrees_with_ps(which):
    pid = {"launchd": 1, "this one": os.getpid(), "its parent": os.getppid()}[which]
    proc = macproc.info(pid)
    assert [str(proc.ppid), str(proc.ruid), str(proc.euid)] == ps(pid)[:3]
    assert proc.name[:15] == " ".join(ps(pid)[3:])[:15]
    assert 0 < proc.start <= time.time() * 1e6


def test_a_child_is_found_and_a_dead_one_has_no_start():
    child = subprocess.Popen(["/bin/sleep", "60"])
    try:
        assert child.pid in server_proc.children(os.getpid())
        start = server_proc.start_time(child.pid)
        assert abs(start / 1e6 - time.time()) < 30 and start == server_proc.start_time(child.pid)
        child.kill()
        for _ in range(100):  # a zombie until it is waited for
            if server_proc.start_time(child.pid) is None:
                break
            time.sleep(0.05)
        assert server_proc.start_time(child.pid) is None
    finally:
        child.kill()
        child.wait()
    assert macproc.info(child.pid) is None


async def test_a_server_is_known_as_ours_and_stopped_through_the_sudo_rule(settings):
    server = await app_server(settings)
    gone = []
    try:
        [pid] = await below(server.pid)
        start = server_proc.start_time(server.pid)
        assert server_proc._comm(server.pid) == "sudo" and server_proc._pid_uids(server.pid) == (os.getuid(), 0)
        assert server_proc.is_our_server(server.pid, start, OP)
        assert not server_proc.is_our_server(server.pid, start + 1, OP)
        assert not server_proc.is_our_server(pid, server_proc.start_time(pid), OP)
        with pytest.raises(PermissionError):
            os.kill(pid, signal.SIGTERM)

        async def on_gone():
            gone.append(True)

        await server_proc.stop_server(settings, server, OP, on_gone, "Codex")
        assert server.returncode is not None and gone and macproc.info(pid) is None
    finally:
        if server.returncode is None:
            await server_proc.stop_server(settings, server, OP, None, "Codex")


async def test_a_server_that_a_dead_backend_left_is_stopped(settings):
    server = await app_server(settings)
    [pid] = await below(server.pid)
    start = server_proc.start_time(server.pid)
    assert await server_proc.kill_leftover_server(settings, server.pid, start + 1, "Codex")  # another process now
    assert macproc.info(pid) is not None  # so nothing was signalled
    waiting = asyncio.create_task(server.wait())
    assert await server_proc.kill_leftover_server(settings, server.pid, start, "Codex")
    await asyncio.wait_for(waiting, 5)
    assert macproc.info(pid) is None


async def test_the_codex_operator_starts_up_to_the_sign_in_and_leaves_nothing(settings):
    """Everything of a Start but the account: the server through sudo, its token, the connection, the refusal."""
    work = settings.operator_dir / "mac-test"
    files.ensure_memory(work)
    ctx = LaunchContext(slug="mac-test", mode="edit", model="", token="t", resume=None, os_user=OP, work=work, perm=0o640)
    with pytest.raises(RuntimeError) as refused:
        await CodexAgent(settings).launch(ctx)
    assert str(refused.value) == SIGN_IN
    left = of_the_operator()
    # Codex looks its plugin list up with git at each start; the stop signals the server
    # only (on every system), and a lookup under way ends by itself.
    assert [line for line in left if "openai/plugins.git" not in line] == []
    for _ in range(60):
        if not left:
            break
        await asyncio.sleep(0.5)
        left = of_the_operator()
    assert left == []


async def test_a_claude_session_runs_in_the_pane_and_ends_with_it(settings):
    pane = Launcher().spawn(SpawnSpec(slug="mac-test", cwd="/", env={**server_proc.agent_env("HARNESS_"), "TERM": "xterm-256color"},
                                      argv=files.command(settings), umask=0o007))
    pane.resize(100, 30)
    out = b""
    try:
        pids = await below(pane.pid)
        async with asyncio.timeout(60):
            while len(out) < 200:
                chunk = await pane.read()
                assert chunk, out
                out += chunk

        async def kill():
            for pid in pids:
                await files.sudo_kill(settings, OP, pid)

        started = time.monotonic()
        await pane.terminate(10, kill=kill, hang_up=True)
        print(f"ended after {time.monotonic() - started:.1f} s")
        assert not pane.alive() and all(macproc.info(pid) is None for pid in pids)
    finally:
        for pid in server_proc.user_pids(pane.pid, OP):
            await files.sudo_kill(settings, OP, pid)


def test_the_owner_may_run_nothing_else_as_the_operator_or_as_root():
    for argv in (["-u", OP, "/bin/sh", "-c", "true"], ["-u", OP, "/usr/bin/id"], ["/usr/bin/id"],
                 ["-u", OP, "--preserve-env=NOT_IN_THE_RULE", "/bin/kill", "-l"], ["-u", OP, "NOT_IN_THE_RULE=1", "/bin/kill", "-l"]):
        r = subprocess.run(["sudo", "-n", *argv], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           env={**os.environ, "NOT_IN_THE_RULE": "1"})
        assert r.returncode != 0, argv
    assert subprocess.run(["sudo", "-n", "-H", "-u", OP, "--", settings_kill(), "-l"], capture_output=True).returncode == 0


def settings_kill() -> str:
    return Settings().operator_kill
