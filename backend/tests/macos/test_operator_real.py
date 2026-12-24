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
from app.operator.agents import codex_config, server_proc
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
    return [line for line in lines if not line.startswith(("/usr/sbin/", "/usr/libexec/", "/System/", "(", "<", "trustevaluationagent"))]


async def app_server(settings) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        *files.start_as(settings, OP, "codex", None), "app-server", "--listen",
        f"ws://127.0.0.1:{server_proc.free_port()}", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, cwd="/", start_new_session=True)


async def below(pid: int) -> list[int]:
    last = None
    for _ in range(100):  # twice the same: the launcher first asks something as the Operator, for a moment
        found = server_proc.user_pids(pid, OP)
        if found and found == last:
            return found
        last = found
        await asyncio.sleep(0.2)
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
    for _ in range(180):
        if not left:
            break
        await asyncio.sleep(1)
        left = of_the_operator()
    assert left == []


async def test_a_codex_that_was_not_checked_on_a_mac_does_not_start(settings, tmp_path, monkeypatch):
    other = tmp_path / "codex-checked.txt"
    other.write_text("0.169.0 1\n")
    monkeypatch.setattr(codex_config, "CHECKED_ON_MAC", other)
    work = settings.operator_dir / "mac-test"
    files.ensure_memory(work)
    ctx = LaunchContext(slug="mac-test", mode="edit", model="", token="t", resume=None, os_user=OP, work=work, perm=0o640)
    with pytest.raises(RuntimeError, match=r"was not checked on a Mac.* install @openai/codex@0\.169\.0 "):
        await CodexAgent(settings).launch(ctx)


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


TOOL = f"{files.OPERATOR_HOME}/.local/bin/opencode"  # a place in the Operator's home that this Mac does not use yet


@pytest.fixture
def tool(settings):
    """Puts a program of ours where the launcher starts OpenCode: the test script's helper writes it as the Operator."""
    def put(text: str) -> list[str]:
        subprocess.run(["/opt/teamai/put-tool"], input="#!/usr/bin/perl\n$| = 1;\n" + text, text=True, check=True)
        return files.start_as(settings, OP, "opencode", None)
    return put


def test_arguments_folder_output_and_exit_status_pass_the_launcher(tool, tmp_path):
    argv = tool('use Cwd; print getcwd(), "\\n"; print "<$_>\\n" for @ARGV; print STDIN->getline; umask(umask); '
                'printf "%o\\n", umask; print STDERR "error\\n"; exit 7;')
    odd = ["", "a b", "--", "-u", "root", "$(id)", "*", "é", "a\nb"]
    r = subprocess.run([*argv, *odd], input="typed\n", capture_output=True, text=True, cwd="/usr/share", umask=0o007)
    assert r.returncode == 7 and "error" in r.stderr, r
    assert r.stdout == "/usr/share\n" + "".join(f"<{a}>\n" for a in odd) + "typed\n27\n"


def test_from_a_closed_folder_it_starts_in_the_operators_home(tool, tmp_path):
    """A terminal starts in the person's home. A sign-in there said that it cannot read the current directory."""
    argv = tool('use Cwd; print getcwd();')
    tmp_path.chmod(0o700)
    assert subprocess.run(argv, capture_output=True, text=True, cwd=tmp_path, stdin=subprocess.DEVNULL).stdout == files.OPERATOR_HOME


def test_only_the_named_variables_reach_the_program(settings, tool):
    tool('print "$_=$ENV{$_}\\n" for sort keys %ENV;')
    planted = {"OPENCODE_PASSWORD": "kept", "HARNESS_OPERATOR_TOKEN": "not this program's", "BASH_ENV": "/tmp/x", "ENV": "/tmp/x",
               "SHELLOPTS": "xtrace", "PS4": "x", "BASH_FUNC_exec%%": "() { id; }", "DYLD_INSERT_LIBRARIES": "/tmp/x", "PERL5OPT": "-w",
               "SSH_AUTH_SOCK": "/tmp/agent", "IFS": "x", "LD_PRELOAD": "/tmp/x"}
    for preserve in (["OPENCODE_PASSWORD", "HARNESS_OPERATOR_TOKEN"], None):
        r = subprocess.run(files.start_as(settings, OP, "opencode", None, preserve), capture_output=True, text=True,
                           env={**os.environ, **planted}, stdin=subprocess.DEVNULL)
        assert r.returncode == 0, r.stderr
        got = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
        print(got)
        assert not {k for k in planted if k in got} - {"OPENCODE_PASSWORD"}
        assert got["HOME"] == files.OPERATOR_HOME and got["USER"] == OP


async def test_the_terminal_has_its_size_its_keys_and_its_end(settings, tool):
    argv = tool("""$SIG{WINCH} = sub { print "size ", `stty size </dev/tty`; }; $SIG{HUP} = sub { exit 0 };
$SIG{INT} = sub { print "interrupted\\n"; }; print "ready ", -t STDIN ? "tty" : "none", " ", `tty`;
while (1) { my $l = <STDIN>; print "got $l" if defined $l; select(undef, undef, undef, 0.05); }""")
    pane = Launcher().spawn(SpawnSpec(slug="mac-test", cwd="/", env={**os.environ, "TERM": "xterm"}, argv=argv, umask=0o007))
    seen = b""

    async def until(text: bytes):
        nonlocal seen
        async with asyncio.timeout(20):
            while text not in seen:
                chunk = await pane.read()
                assert chunk, seen
                seen += chunk

    try:
        await until(b"ready tty /dev/tty")
        pids = server_proc.user_pids(pane.pid, OP)
        assert len(pids) == 1
        pane.resize(91, 37)
        await until(b"size 37 91")
        pane.write(b"typed\n")
        await until(b"got typed")
        pane.write(b"\x03")
        await until(b"interrupted")
        await pane.terminate(10, hang_up=True)
        assert not pane.alive() and macproc.info(pids[0]) is None
    finally:
        for pid in server_proc.user_pids(pane.pid, OP):
            await files.sudo_kill(settings, OP, pid)


async def test_a_program_that_ignores_the_hang_up_is_killed(settings, tool):
    argv = tool('$SIG{HUP} = $SIG{TERM} = $SIG{INT} = "IGNORE"; print "ready\\n"; sleep 1 while 1;')
    pane = Launcher().spawn(SpawnSpec(slug="mac-test", cwd="/", env={**os.environ, "TERM": "xterm"}, argv=argv, umask=0o007))
    async with asyncio.timeout(20):
        while b"ready" not in await pane.read():
            pass
    pids = server_proc.user_pids(pane.pid, OP)

    async def kill():
        for pid in pids:
            await files.sudo_kill(settings, OP, pid)

    await pane.terminate(1, kill=kill, hang_up=True)
    assert len(pids) == 1 and not pane.alive() and macproc.info(pids[0]) is None


def test_the_owner_may_run_nothing_else_as_the_operator_or_as_root():
    for argv in (["-u", OP, "/bin/sh", "-c", "true"], ["-u", OP, "/usr/bin/id"], ["/usr/bin/id"],
                 ["-u", OP, f"{files.OPERATOR_HOME}/.local/bin/claude", "--version"], ["-u", OP, "/usr/bin/git-upload-pack", "/"],
                 ["--preserve-env=NOT_IN_THE_RULE", files.RUN_AS_OPERATOR, "claude", "--version"],
                 ["NOT_IN_THE_RULE=1", files.RUN_AS_OPERATOR, "claude", "--version"], ["-u", OP, files.RUN_AS_OPERATOR, "claude", "--version"],
                 [files.RUN_AS_OPERATOR, "sh", "-c", "true"], [files.RUN_AS_OPERATOR, "--inside", "claude", "--version"],
                 ["-u", OP, "--preserve-env=NOT_IN_THE_RULE", "/bin/kill", "-l"], ["-u", OP, "NOT_IN_THE_RULE=1", "/bin/kill", "-l"]):
        r = subprocess.run(["sudo", "-n", *argv], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           env={**os.environ, "NOT_IN_THE_RULE": "1"})
        assert r.returncode != 0, argv
    assert subprocess.run(["sudo", "-n", "-H", "-u", OP, "--", settings_kill(), "-l"], capture_output=True).returncode == 0


@pytest.mark.parametrize("name", ["claude", "codex", "opencode"])
def test_a_setting_that_names_its_program_is_refused_here(settings, name):
    own = settings.model_copy(update={f"operator_{name}": f"{files.OPERATOR_HOME}/.local/bin/{name}"})
    with pytest.raises(RuntimeError, match=f"remove HARNESS_OPERATOR_{name.upper()} from"):
        files.start_as(own, OP, name, getattr(own, f"operator_{name}"))


def settings_kill() -> str:
    return Settings().operator_kill
