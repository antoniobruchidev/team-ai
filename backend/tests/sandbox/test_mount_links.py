"""A folder on the way to a mount is swapped for a link by code that may write there: whoever starts next must get
the folder that was checked, or nothing. With the real sandbox; the swaps go on while the runs start."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

import app.sandbox
from app.config import Settings
from app.operator.agents.server_proc import free_port
from app.sandbox import Limits, Mount, SandboxUnavailable

pytestmark = [pytest.mark.real_sandbox, pytest.mark.skipif(sys.platform == "darwin", reason="bubblewrap; a Mac has its own: test_mac_sandbox.py")]

PY = sys.executable
SWAP = """
import os, sys, time
at, target = sys.argv[1:]
end = time.time() + 60
print("swapping", flush=True)
while time.time() < end:
    os.rename(at, at + ".real"); os.symlink(target, at); time.sleep(0.004)
    os.unlink(at); os.rename(at + ".real", at); time.sleep(0.004)
"""
LOOK = """
import json, os, sys
print(json.dumps(sorted(os.listdir(sys.argv[1]))))
"""


@pytest.fixture
async def sb(tmp_path):
    tag = secrets.token_hex(4)
    made = await app.sandbox.start_sandbox(Settings(
        data_dir=tmp_path / "data", sandbox_slice=f"teamai-sbxtest-{tag}.slice", sandbox_unit_prefix=f"teamai-sbxtest-{tag}-"))
    if not made.available:
        pytest.skip(f"sandbox unavailable: {made.reason}")
    yield made
    await made.sweep()
    subprocess.run(["systemctl", "--user", "stop", made.slice], capture_output=True)


async def _start(sb, code, *args, mounts, env=None):
    return await sb.spawn([PY, "-I", "-c", code, *map(str, args)], python=PY, limits=Limits(memory_mb=256), network=False,
                          mounts=mounts, timeout_s=90, **({"env": env} if env else {}))


async def _answer(run):
    out, err = await asyncio.wait_for(run.proc.communicate(), 60)
    await run.outcome()
    return run.proc.returncode, out.decode(), err.decode()


def _tree(tmp_path) -> tuple[Path, Path]:
    top, outside = tmp_path / "top", tmp_path / "outside"
    for root, name in ((top, "given"), (outside, "secret")):
        (root / "parent" / "store").mkdir(parents=True)
        (root / "parent" / "store" / name).write_text(name)
    return top, outside


@pytest.mark.parametrize("writable", [False, True])
@pytest.mark.parametrize("way", ["parent/store", "parent"])
async def test_a_mount_swapped_while_runs_start_is_never_what_the_link_leads_to(sb, tmp_path, way, writable):
    top, outside = _tree(tmp_path)
    swapper = await _start(sb, SWAP, f"/storage/top/{way}", outside / way, mounts=[Mount(top, "/storage/top", writable=True)])
    got = []
    try:
        assert await asyncio.wait_for(swapper.proc.stdout.readline(), 30) == b"swapping\n"
        for _ in range(40):
            try:
                run = await _start(sb, LOOK, "/storage/s", mounts=[Mount(top / "parent/store", "/storage/s", writable=writable)])
            except SandboxUnavailable:
                got.append("refused")
                continue
            code, out, _ = await _answer(run)
            got.append(" ".join(json.loads(out)) if code == 0 else "failed")
        assert swapper.proc.returncode is None
    finally:
        await swapper.kill()
    counts = {k: got.count(k) for k in sorted(set(got))}
    warnings.warn(f"{way} swapped: {counts}")
    assert "secret" not in counts, counts


async def test_the_same_mounts_used_again_do_not_follow_a_link_put_there_since(sb, tmp_path):
    """An App is started again with the mounts of its first start."""
    top, outside = _tree(tmp_path)
    mounts = [Mount(top, "/storage/top", writable=True), Mount(top / "parent/store", "/storage/s", writable=True)]
    run = await _start(sb, f"import os; os.rename('/storage/top/parent/store', '/storage/top/x');"
                           f" os.symlink({str(outside / 'parent/store')!r}, '/storage/top/parent/store')", mounts=mounts)
    assert (await _answer(run))[0] == 0
    with pytest.raises(SandboxUnavailable, match="link"):
        run = await _start(sb, LOOK, "/storage/s", mounts=mounts)
        warnings.warn(f"started again: {await _answer(run)}")


async def test_the_open_folder_is_mounted_wherever_its_name_leads_by_then(sb, tmp_path, monkeypatch):
    """The link comes after the last look of the backend."""
    from app.sandbox import systemd

    top, outside = _tree(tmp_path)
    store, real = top / "parent/store", systemd.build_command

    def late(*a, **kw):
        store.rename(top / "x")
        store.symlink_to(outside / "parent/store")
        return real(*a, **kw)

    monkeypatch.setattr(systemd, "build_command", late)
    code, out, err = await _answer(await _start(sb, LOOK, "/storage/s", mounts=[Mount(store, "/storage/s")]))
    assert (code, out) == (0, '["given"]\n'), err


async def test_a_run_behind_pasta_gets_its_folders_and_no_descriptor(sb, tmp_path):
    (tmp_path / "file").write_text("text")
    for ports in ([], [free_port()]):
        sb.network = True
        run = await sb.spawn([PY, "-I", "-c", "import os; print(open('/f').read(), os.listdir('/s'), sorted(os.listdir('/proc/self/fd')),"
                              " sorted(os.listdir('/proc/1/fd')))"],
                             python=PY, limits=Limits(), network=False, inbound_ports=ports, timeout_s=60,
                             mounts=[Mount(tmp_path / "file", "/f"), Mount(tmp_path, "/s")])
        code, out, err = await _answer(run)
        assert code == 0 and out.startswith("text ['file") or "'data'" in out, err
        assert "30" not in out.partition("]")[2], out


async def test_the_env_and_odd_names_arrive_as_before(sb, tmp_path):
    folder = tmp_path / "a=b c"
    folder.mkdir()
    prog = folder / "prog"
    prog.write_text("#!/bin/sh\nprintf '%s|' \"$ONE\" \"$PATH\" \"$@\"\n")
    prog.chmod(0o755)
    run = await sb.spawn([str(prog), "x y", "", "--"], python=PY, limits=Limits(), network=False, timeout_s=60,
                         mounts=[Mount(folder, str(folder)), Mount(prog, "/file")], env={"ONE": "1 = $2\n", "PATH": "/bin"})
    code, out, err = await _answer(run)
    assert (code, out) == (0, "1 = $2\n|/bin|x y||--|"), err


async def test_a_folder_behind_a_link_is_refused_and_no_descriptor_stays_open(sb, tmp_path):
    (tmp_path / "real" / "in").mkdir(parents=True)
    (tmp_path / "way").symlink_to(tmp_path / "real")
    before = len(os.listdir("/proc/self/fd"))
    for bad, words in ((tmp_path / "way", "link"), (tmp_path / "way" / "in", "link"), (tmp_path / "none", "No such")):
        with pytest.raises(SandboxUnavailable, match=words):
            await _start(sb, LOOK, "/s", mounts=[Mount(tmp_path / "real", "/r"), Mount(bad, "/s")])
    assert (await _answer(await _start(sb, LOOK, "/s", mounts=[Mount(tmp_path / "real", "/s")])))[0] == 0
    await asyncio.sleep(0)
    assert len(os.listdir("/proc/self/fd")) == before


async def test_an_environment_is_built_when_the_data_folder_is_behind_a_link(sb, tmp_path):
    """The owner may keep it on another disk."""
    from app.library.envs import LibraryEnvs

    (tmp_path / "disk").mkdir()
    (tmp_path / "envs").symlink_to(tmp_path / "disk")
    envs = LibraryEnvs(tmp_path / "envs")
    app.sandbox.set_sandbox(sb)
    try:
        code, out = await envs._sandboxed([PY, "-m", "venv", "--without-pip", str(tmp_path / "envs/k")], tmp_path / "envs/k", [])
    finally:
        app.sandbox.set_sandbox(app.sandbox.UnavailableSandbox("test over"))
    assert code == 0 and (tmp_path / "disk/k/bin/python").exists(), out


async def test_an_app_started_again_is_not_given_what_it_linked_to(sb, tmp_path, monkeypatch):
    """The App node itself: a read-write Storage folder, and its install folder inside that one. Its code puts a link
    to a folder no node may ever have in place of the install folder, then the App is started again."""
    from types import SimpleNamespace

    from app.nodes.base import NodeError, StorageMount
    from app.nodes.builtin import app_service
    from app.nodes.builtin.app_service import AppConfig, AppService

    sb.network = True  # inbound ports only: no name is looked up here
    home, project = tmp_path / "home", tmp_path / "project"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "key").write_text("secret key")
    (project / "app").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(app_service, "get_sandbox", lambda: sb)
    (project / "serve.py").write_text(
        "import http.server, os, sys\napp, target = sys.argv[1:]\n"
        "open('/storage/p/seen', 'a').write(repr(sorted(os.listdir(app))))\n"
        "if not os.path.lexists('/storage/p/old'):\n"
        "    os.rename('/storage/p/app', '/storage/p/old'); os.symlink(target, '/storage/p/app')\n"
        "http.server.HTTPServer(('0.0.0.0', 8000), http.server.SimpleHTTPRequestHandler).serve_forever()\n")

    class Services:
        async def start(self, ctx, service, *, exposed, relaunch=None):
            self.service, self.relaunch = service, relaunch
            return dict(service.addresses)

    services = Services()
    config = AppConfig(program=PY, args=["-I", "/storage/p/serve.py", str(project / "app"), str(home / ".ssh")], port=8000,
                       mounts=[str(project / "app")], storage=["p"])
    storage = [StorageMount("p", project, "/storage/p", True, 10 ** 9, "folder")]
    ctx = SimpleNamespace(services=services, storage_mounts=lambda *a: storage, approved=lambda texts: True)
    await AppService().run(ctx, {}, config)
    await services.service.stop()
    assert (project / "seen").read_text() == "[]" and (project / "app").is_symlink()
    try:
        await services.relaunch()
        await services.service.stop()
        refused = False
    except NodeError as e:
        refused = "link" in str(e)
    assert (project / "seen").read_text() == "[]"  # with the hole: "[]['key']"
    assert refused


async def test_a_run_cannot_replace_its_own_mount(sb, tmp_path):
    (tmp_path / "s").mkdir()
    code = ("import os\n"
            "for call in (lambda: os.rename('/storage/s', '/storage/t'), lambda: os.rmdir('/storage/s'),"
            " lambda: os.rename('/storage/s', '/tmp/t')):\n"
            "    try: call(); print('replaced')\n    except OSError as e: print(e.errno)\n")
    code, out, err = await _answer(await _start(sb, code, mounts=[Mount(tmp_path / "s", "/storage/s", writable=True)]))
    assert code == 0 and "replaced" not in out, (out, err)
    assert os.path.isdir(tmp_path / "s") and not os.path.islink(tmp_path / "s")
