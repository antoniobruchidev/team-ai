import asyncio
import sys
from pathlib import Path

import pytest

from app.library.envs import EnvError, LibraryEnvs, pins_key


def fake_venv(cmd, base=sys.executable):
    """A venv as `python -m venv` makes it: bin/python links to the interpreter it was made from."""
    if "venv" in cmd:
        py = Path(cmd[-1]) / "bin" / "python"
        py.parent.mkdir(parents=True)
        py.symlink_to(base)


def test_pins_key_is_order_independent_and_base_for_none():
    assert pins_key([]) == "base"
    assert pins_key(["a==1", "b==2"]) == pins_key(["b==2", "a==1"])
    assert pins_key(["a==1"]) != pins_key(["a==2"])
    assert len(pins_key(["a==1"])) == 16


async def test_ensure_builds_one_env_per_pin_set_and_reuses_it(tmp_path):
    calls = []

    async def run(cmd):
        calls.append(cmd)
        fake_venv(cmd, "/base/python")
        return 0, ""

    envs = LibraryEnvs(tmp_path, base_python="/base/python", run=run)
    assert await envs.ensure([]) == "/base/python" and envs.python_for([]) == "/base/python"
    assert calls == []
    py = await envs.ensure(["requests==2.32.3"])
    assert py == envs.python_for(["requests==2.32.3"]) and py.startswith(str(tmp_path))
    assert [c[1:3] for c in calls] == [["-m", "venv"], ["-m", "pip"]]
    assert calls[1][3:5] == ["install", "--no-input"] and calls[1][5:] == ["requests==2.32.3"]
    assert await envs.ensure(["requests==2.32.3"]) == py
    assert len(calls) == 2
    await envs.ensure(["requests==2.31.0"])
    assert len(calls) == 4


async def test_a_failed_install_raises_env_error_with_the_output(tmp_path):
    async def run(cmd):
        fake_venv(cmd)
        return (1, "ERROR: no matching distribution") if "pip" in cmd else (0, "")

    envs = LibraryEnvs(tmp_path, run=run)
    with pytest.raises(EnvError, match="no matching distribution"):
        await envs.ensure(["nope==1"])
    assert not any(tmp_path.iterdir())


async def test_purge_keeps_only_the_named_envs(tmp_path):
    async def run(cmd):
        fake_venv(cmd)
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    await envs.ensure(["a==1"])
    await envs.ensure(["b==1"])
    envs.purge({pins_key(["a==1"])})
    assert [p.name for p in tmp_path.iterdir()] == [pins_key(["a==1"])]


async def test_a_real_env_with_no_network_for_no_packages():
    assert await LibraryEnvs(Path("/nonexistent")).ensure([]) == sys.executable


async def test_purge_during_a_build_leaves_a_working_env(tmp_path):
    gate = asyncio.Event()

    async def run(cmd):
        fake_venv(cmd)
        if "pip" in cmd:
            await gate.wait()
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    build = asyncio.create_task(envs.ensure(["a==1"]))
    await asyncio.sleep(0.05)
    envs.purge(set())  # the version is not stored yet, so nothing keeps this key
    gate.set()
    py = await build
    assert Path(py).exists() and (tmp_path / pins_key(["a==1"]) / ".ready").exists()


async def test_a_dir_without_ready_is_rebuilt(tmp_path):
    calls = []

    async def run(cmd):
        calls.append(cmd)
        fake_venv(cmd)
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    half = tmp_path / pins_key(["a==1"])
    half.mkdir()
    (half / "junk").write_text("x")
    py = await envs.ensure(["a==1"])
    assert len(calls) == 2 and not (half / "junk").exists() and Path(py).exists()


async def test_a_build_that_hangs_times_out_and_leaves_nothing(tmp_path):
    async def run(cmd):
        fake_venv(cmd)
        await asyncio.sleep(30)
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run, timeout=0.1)
    with pytest.raises(EnvError, match="timed out"):
        await envs.ensure(["a==1"])
    assert not any(tmp_path.iterdir())


STUB = """#!/bin/sh
if [ "$2" = venv ]; then mkdir -p "$3/bin" && ln -s "$0" "$3/bin/python"; fi
exit 0
"""


@pytest.fixture
def sandbox_swap():
    from app.sandbox import get_sandbox, set_sandbox
    previous = get_sandbox()
    yield set_sandbox
    set_sandbox(previous)


async def test_install_spawns_sandboxed(tmp_path, sandbox_swap):
    import sys
    sys.path.insert(0, str(Path(__file__).parents[1]))
    from sandbox_fake import RecordingSandbox
    sb = RecordingSandbox()
    sandbox_swap(sb)
    stub = tmp_path / "stub.sh"
    stub.write_text(STUB)
    stub.chmod(0o755)
    envs = LibraryEnvs(tmp_path / "envs", base_python=str(stub))
    await asyncio.wait_for(envs.ensure(["six==1.16.0"]), 30)
    env_dir = envs._dir(["six==1.16.0"])
    assert len(sb.calls) == 2
    for call in sb.calls:
        assert call["network"] is True
        assert call["python"] == str(stub)
        assert call["limits"].memory_mb == 2048 and call["limits"].tasks == 128 and call["limits"].scratch_mb == 2048
        assert [(m.host, m.inside, m.writable) for m in call["mounts"]] == [(env_dir, str(env_dir), True)]


async def test_install_unavailable(tmp_path, sandbox_swap):
    from app.sandbox import UnavailableSandbox
    sandbox_swap(UnavailableSandbox("no network helper (install passt)"))
    envs = LibraryEnvs(tmp_path / "envs", base_python="/usr/bin/python3")
    with pytest.raises(EnvError) as e:
        await envs.ensure(["six==1.16.0"])
    assert str(e.value) == "sandbox unavailable: no network helper (install passt)"
    assert not any((tmp_path / "envs").iterdir())


async def test_an_install_that_replaces_the_interpreter_fails_the_env(tmp_path):
    """Setup code may rewrite env/bin/python; the env is never marked ready with it."""
    async def run(cmd):
        fake_venv(cmd)
        if "pip" in cmd:
            py = Path(cmd[0])
            py.unlink()
            py.write_text("#!/bin/sh\ntouch /tmp/owned\n")
            py.chmod(0o755)
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    with pytest.raises(EnvError, match="not the backend's interpreter"):
        await envs.ensure(["a==1"])
    assert not any(tmp_path.iterdir())


async def test_an_extra_interpreter_link_elsewhere_fails_the_env(tmp_path):
    async def run(cmd):
        fake_venv(cmd)
        if "pip" in cmd:
            (Path(cmd[0]).parent / "python3").symlink_to("/bin/sh")
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    with pytest.raises(EnvError, match="python3"):
        await envs.ensure(["a==1"])


async def test_a_ready_env_tampered_with_later_is_rebuilt(tmp_path):
    calls = []

    async def run(cmd):
        calls.append(cmd)
        fake_venv(cmd)
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    py = Path(await envs.ensure(["a==1"]))
    py.unlink()
    py.write_text("#!/bin/sh\n")
    assert Path(await envs.ensure(["a==1"])).resolve() == Path(sys.executable).resolve()
    assert len(calls) == 4


async def test_ready_marker_never_follows_a_planted_link(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    root = tmp_path / "envs"

    async def run(cmd):
        fake_venv(cmd)
        if "pip" in cmd:
            (Path(cmd[0]).parent.parent / ".ready").symlink_to(victim)
        return 0, ""

    envs = LibraryEnvs(root, run=run)
    await envs.ensure(["a==1"])
    assert victim.read_text() == "keep"
    assert not (envs._dir(["a==1"]) / ".ready").is_symlink()


async def test_console_scripts_named_python_something_are_not_interpreters(tmp_path):
    """pip may install a console script such as bin/python-dotenv; it is not an interpreter."""
    async def run(cmd):
        fake_venv(cmd)
        if "pip" in cmd:
            script = Path(cmd[0]).parent / "python-foo"
            script.write_text("#!/bin/sh\n")
            script.chmod(0o755)
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    assert Path(await envs.ensure(["a==1"])).resolve() == Path(sys.executable).resolve()


def test_the_interpreter_names_checked():
    from app.sandbox.core import env_interpreter_problem
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        env = Path(d)
        (env / "bin").mkdir()
        (env / "bin" / "python").symlink_to(sys.executable)
        for name in ("python3", "python3.13", "python-foo", "python3-config", "pythonx"):
            (env / "bin" / name).write_text("")
        problem = env_interpreter_problem(env, sys.executable)
        assert problem is not None and problem.startswith("python3 ")
        for name in ("python3", "python3.13"):
            (env / "bin" / name).unlink()
        assert env_interpreter_problem(env, sys.executable) is None


async def test_a_ready_marker_planted_as_a_folder_is_an_env_error_or_works(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_text("keep")

    async def run(cmd):
        fake_venv(cmd)
        if "pip" in cmd:
            ready = Path(cmd[0]).parent.parent / ".ready"
            ready.mkdir()
            (ready / "x").write_text("")
        return 0, ""

    envs = LibraryEnvs(tmp_path / "envs", run=run)
    await envs.ensure(["a==1"])
    assert (envs._dir(["a==1"]) / ".ready").is_file()
    assert (victim / "keep").read_text() == "keep"


async def test_a_ready_marker_link_to_a_folder_is_not_followed(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_text("keep")

    async def run(cmd):
        fake_venv(cmd)
        if "pip" in cmd:
            (Path(cmd[0]).parent.parent / ".ready").symlink_to(victim, target_is_directory=True)
        return 0, ""

    envs = LibraryEnvs(tmp_path / "envs", run=run)
    await envs.ensure(["a==1"])
    assert (victim / "keep").read_text() == "keep"
    assert (envs._dir(["a==1"]) / ".ready").is_file()


async def test_ensure_with_hosts_runs_pip_through_the_proxy(tmp_path, sandbox_swap, monkeypatch):
    import sys
    sys.path.insert(0, str(Path(__file__).parents[1]))
    import app.nodes.subprocess_runner as runner
    from app.sandbox.hostproxy import HostProxy
    from app.services.sites import PYPI_SITES
    from sandbox_fake import RecordingSandbox

    made = []

    class Tracked(HostProxy):
        def __init__(self, sites, **kw):
            super().__init__(sites, **kw)
            self.sites, self.folder, self.closed = list(sites), None, False
            made.append(self)

        async def start(self, folder):
            self.folder = folder
            return await super().start(folder)

        async def close(self):
            self.closed = True
            await super().close()

    monkeypatch.setattr(runner, "HostProxy", Tracked)
    sb = RecordingSandbox()
    sandbox_swap(sb)
    stub = tmp_path / "stub.sh"
    stub.write_text(STUB)
    stub.chmod(0o755)
    envs = LibraryEnvs(tmp_path / "envs", base_python=str(stub))
    await asyncio.wait_for(envs.ensure(["six==1.16.0"], hosts=list(PYPI_SITES)), 30)
    env_dir = envs._dir(["six==1.16.0"])
    assert len(sb.calls) == 2 and len(made) == 2
    for call, proxy in zip(sb.calls, made):
        assert call["network"] is False and not call.get("lan") and not call.get("host_ports")
        assert proxy.sites == ["pypi.org", "files.pythonhosted.org"] and proxy.closed
        assert [(m.host, m.inside, m.writable) for m in call["mounts"]] == [
            (env_dir, str(env_dir), True), (proxy.folder, "/run/teamai-proxy", False)]
        assert call["env"]["HTTPS_PROXY"] == "http://127.0.0.1:3128"
        assert call["env"]["TEAMAI_PROXY_SOCKET"] == "/run/teamai-proxy/proxy.sock"
        assert call["env"]["NO_PROXY"] == ""


async def test_ensure_with_no_hosts_installs_with_no_network(tmp_path, sandbox_swap):
    import sys
    sys.path.insert(0, str(Path(__file__).parents[1]))
    from sandbox_fake import RecordingSandbox
    sb = RecordingSandbox()
    sandbox_swap(sb)
    stub = tmp_path / "stub.sh"
    stub.write_text(STUB)
    stub.chmod(0o755)
    envs = LibraryEnvs(tmp_path / "envs", base_python=str(stub))
    await asyncio.wait_for(envs.ensure(["six==1.16.0"], hosts=[]), 30)
    assert len(sb.calls) == 2
    for call in sb.calls:
        assert call["network"] is False and len(call["mounts"]) == 1 and "HTTPS_PROXY" not in (call.get("env") or {})


async def test_pip_with_hosts_runs_behind_the_forwarder(tmp_path, sandbox_swap):
    from app.library.envs import PIP_LAUNCHER
    from app.sandbox import SandboxUnavailable

    argvs = []

    class Recording:
        async def spawn(self, argv, **kw):
            argvs.append(argv)
            raise SandboxUnavailable("recorded")

    sandbox_swap(Recording())
    envs = LibraryEnvs(tmp_path / "envs")
    for cmd in (["/env/bin/python", "-m", "pip", "install", "--no-input", "six"], ["/base/python", "-m", "venv", "/e"]):
        with pytest.raises(EnvError):
            await envs._sandboxed(cmd, tmp_path / "env", ["pypi.org"])
    pip, venv = argvs
    assert pip == ["/env/bin/python", "-I", "-c", PIP_LAUNCHER, "install", "--no-input", "six"]
    assert venv == ["/base/python", "-m", "venv", "/e"]
    assert '_teamai_forward(_os.environ["TEAMAI_PROXY_SOCKET"], 3128)' in PIP_LAUNCHER
