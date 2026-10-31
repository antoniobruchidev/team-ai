from __future__ import annotations

from pathlib import Path

import pytest

import app.sandbox
from app.config import Settings
from app.sandbox import Limits, Mount, SandboxUnavailable, get_sandbox, systemd
from app.sandbox.command import build_command
from sandbox_fake import PassthroughSandbox

PY = [Path("/opt/venv"), Path("/opt/python/3.13")]


def _cmd(**kw):
    args = dict(unit="teamai-sbx-abc", slice_="teamai-sandbox.slice", python_paths=PY, limits=Limits(),
                network=False, mounts=[], env={})
    args.update(kw)
    return build_command(["python", "-c", "pass"], **args)


def _has_seq(cmd, *seq):
    return any(cmd[i:i + len(seq)] == list(seq) for i in range(len(cmd)))


def test_command_has_limits():
    cmd = _cmd()
    assert cmd[:7] == ["systemd-run", "--user", "--pipe", "--wait", "--quiet",
                       "--unit=teamai-sbx-abc", "--slice=teamai-sandbox.slice"]
    assert "--collect" not in cmd
    for prop in ("MemoryMax=1024M", "MemorySwapMax=0", "CPUQuota=100%", "TasksMax=64", "OOMPolicy=kill"):
        assert _has_seq(cmd, "-p", prop), prop
    assert cmd[-3:] == ["python", "-c", "pass"]


def test_command_no_network():
    cmd = _cmd(network=False)
    assert "--unshare-net" in cmd
    assert "pasta" not in cmd


def test_command_network():
    cmd = _cmd(network=True)
    assert "--unshare-net" not in cmd
    assert cmd.index("pasta") < cmd.index("bwrap")
    head = cmd[cmd.index("pasta"):cmd.index("bwrap")]
    assert "--config-net" in head and "--no-map-gw" in head
    for flag in ("-t", "-u", "-T", "-U"):
        assert _has_seq(head, flag, "none"), flag


def test_command_view():
    rw = Mount(Path("/data/storage/a"), "/storage/a", writable=True)
    ro = Mount(Path("/data/storage/b"), "/storage/b")
    cmd = _cmd(mounts=[rw, ro])
    for flag in ("--die-with-parent", "--unshare-pid", "--new-session", "--clearenv"):
        assert flag in cmd, flag
    assert _has_seq(cmd, "--size", "536870912", "--tmpfs", "/tmp")
    for p in PY:
        assert _has_seq(cmd, "--ro-bind", str(p), str(p))
    assert _has_seq(cmd, "--bind", "/data/storage/a", "/storage/a")
    assert _has_seq(cmd, "--ro-bind", "/data/storage/b", "/storage/b")
    assert _has_seq(cmd, "--ro-bind", "/usr", "/usr")
    assert _has_seq(cmd, "--chdir", "/tmp")
    home = str(Path.home())
    sources = [cmd[i + 1] for i, a in enumerate(cmd) if a in ("--bind", "--ro-bind", "--ro-bind-try", "--bind-try")]
    assert home not in sources
    assert not any(s.startswith(home + "/") for s in sources)
    assert "/etc" not in sources


def test_command_env():
    cmd = _cmd(env={"FOO": "bar"})
    pairs = {cmd[i + 1]: cmd[i + 2] for i, a in enumerate(cmd) if a == "--setenv"}
    assert set(pairs) == {"PATH", "HOME", "LANG", "PYTHONDONTWRITEBYTECODE", "FOO"}
    assert pairs["HOME"] == "/tmp" and pairs["LANG"] == "C.UTF-8"
    assert pairs["PYTHONDONTWRITEBYTECODE"] == "1" and pairs["FOO"] == "bar"


async def test_unavailable_sandbox_refuses():
    with pytest.raises(SandboxUnavailable, match="not started"):
        await get_sandbox().spawn(["true"], python="python", limits=Limits(), network=False, mounts=[], timeout_s=1)


@pytest.mark.real_sandbox
async def test_start_names_the_missing_tool(monkeypatch, tmp_path):
    monkeypatch.setattr(systemd.shutil, "which", lambda name: None)
    sb = await app.sandbox.start_sandbox(Settings(data_dir=tmp_path))
    assert (sb.available, sb.reason) == (False, "bubblewrap not installed")


async def test_spawn_refuses_network_and_memory_it_cannot_give(tmp_path):
    sb = systemd.SystemdSandbox(Settings(data_dir=tmp_path, sandbox_memory_max="2G"))
    with pytest.raises(SandboxUnavailable, match=r"^no network helper \(install passt\)$"):
        await sb.spawn(["true"], python="python", limits=Limits(), network=True, mounts=[], timeout_s=1)
    with pytest.raises(SandboxUnavailable) as e:
        await sb.spawn(["true"], python="python", limits=Limits(memory_mb=4096), network=False, mounts=[],
                       timeout_s=1)
    assert str(e.value) == "memory limit 4 GB is above the limit of all sandboxes together (2 GB)"


def test_path_inside():
    m = Mount(Path("/data/x"), "/storage/in")
    assert systemd.SystemdSandbox(Settings()).path_inside(m) == "/storage/in"
    assert PassthroughSandbox().path_inside(m) == "/data/x"
