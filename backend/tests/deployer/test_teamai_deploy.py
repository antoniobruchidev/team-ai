"""The deploy command, run as a host would run it: a child process with the verb in
SSH_ORIGINAL_COMMAND, a temp HOME, and fake systemctl/journalctl/ip first on PATH."""

from __future__ import annotations

import io
import json
import os
import time
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from app.deployer.remote.teamai_deploy import HELPER_VERSION

SCRIPT = Path(__file__).resolve().parents[2] / "app" / "deployer" / "remote" / "teamai_deploy.py"

UNIT = """[Unit]
Description=TeamAI package

[Service]
ExecStart={python} -m app.package serve --archive {archive} --home {home}
WorkingDirectory={archive}/engine
"""

# A stand-in for the engine's `python -m app.package runs|run`, so the passthrough is tested.
FAKE_PACKAGE_MAIN = """import json, sys
args = sys.argv[1:]
if args[0] == "runs":
    print(json.dumps([{"id": "abcdef012345", "home": args[args.index("--home") + 1]}]))
elif args[-1] == "000000000000":
    print("teamai-package: no run 000000000000", file=sys.stderr)
    sys.exit(1)
elif args[-1] == "eeeeeeeeeeee":
    import time
    sys.stdout.write("started" + chr(10))
    sys.stdout.flush()
    time.sleep(60)
elif args[-1] == "ffffffffffff":
    sys.stdout.write(("x" * 1023 + chr(10)) * 1100)
else:
    print(json.dumps({"type": "run_started", "run": args[-1]}))
    print(json.dumps({"type": "run_finished", "run": args[-1]}))
"""

FAKE_SYSTEMCTL = """#!/bin/sh
echo "systemctl $* XDG=$XDG_RUNTIME_DIR" >> "$FAKE_LOG"
if [ "$2" = "is-active" ]; then
  [ -n "$FAKE_ACTIVE" ] && { echo active; exit 0; }
  echo inactive; exit 3
fi
exit 0
"""

FAKE_JOURNALCTL = """#!/bin/sh
echo "journalctl $* XDG=$XDG_RUNTIME_DIR" >> "$FAKE_LOG"
echo "line one"
echo "line two"
"""

FAKE_IP = """#!/bin/sh
echo "1: lo    inet 127.0.0.1/8 scope host lo"
echo "2: eth0    inet 192.0.2.10/24 brd 192.0.2.255 scope global eth0"
echo "3: tailscale0    inet 100.64.0.7/32 scope global tailscale0"
"""

# bwrap and pasta: they log their arguments, and fail as Ubuntu 24.04 does when FAKE_FAIL names them.
FAKE_SANDBOX = """#!/bin/sh
name=$(basename "$0")
echo "$name $*" >> "$FAKE_LOG"
case " $FAKE_FAIL " in *" $name "*)
  echo "$name: setting up uid map: Permission denied" >&2
  echo "clone: Operation not permitted" >&2
  exit 1;;
esac
exit 0
"""


def _exe(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


@pytest.fixture
def host(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _exe(bin_dir / "systemctl", FAKE_SYSTEMCTL)
    _exe(bin_dir / "journalctl", FAKE_JOURNALCTL)
    _exe(bin_dir / "ip", FAKE_IP)
    _exe(bin_dir / "bwrap", FAKE_SANDBOX)
    _exe(bin_dir / "pasta", FAKE_SANDBOX)
    log = tmp_path / "calls.log"

    class Host:
        def __init__(self):
            self.home, self.log = home, log

        def run(self, command: str, stdin: bytes = b"", **env):
            full = {"HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin", "FAKE_LOG": str(log),
                    "SSH_ORIGINAL_COMMAND": command, "TEAMAI_DEPLOY_NO_PIP": "1", **env}
            full.pop("XDG_RUNTIME_DIR", None)
            p = subprocess.run([sys.executable, str(SCRIPT)], input=stdin, env=full,
                               capture_output=True, timeout=120)
            return p.returncode, p.stdout.decode(), p.stderr.decode()

        def ok(self, command: str, stdin: bytes = b"", **env):
            code, out, err = self.run(command, stdin, **env)
            assert code == 0, (out, err)
            return json.loads(out)

        def error(self, command: str, stdin: bytes = b"", **env) -> str:
            code, out, err = self.run(command, stdin, **env)
            assert code == 2, (out, err)
            return json.loads(out)["error"]

        def calls(self) -> list[str]:
            return log.read_text().splitlines() if log.exists() else []

        def pkg(self, slug: str) -> Path:
            return home / "packages" / slug

        def unit(self, slug: str) -> Path:
            return home / ".config" / "systemd" / "user" / f"teamai-pkg-{slug}.service"

    return Host()


def archive(extra: dict[str, bytes] | None = None, *, evil: tarfile.TarInfo | None = None) -> bytes:
    files = {"teamai-package/manifest.json": b"{}",
             "teamai-package/engine/requirements.txt": b"",
             "teamai-package/engine/app/__init__.py": b"",
             "teamai-package/engine/app/package/__init__.py": b"",
             "teamai-package/engine/app/package/__main__.py": FAKE_PACKAGE_MAIN.encode(),
             "teamai-package/teamai-package.service": UNIT.encode(), **(extra or {})}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        if evil is not None:
            tar.addfile(evil, io.BytesIO(b"x" * evil.size) if evil.isreg() else None)
    return buf.getvalue()


def _member(name: str, kind=tarfile.REGTYPE, linkname: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = linkname
    info.size = 1 if kind == tarfile.REGTYPE else 0
    return info


def test_unknown_verb_refused(host):
    assert host.error("rm -rf /") == "refused"
    assert host.error("") == "refused"
    assert host.error("info extra") == "refused"
    assert host.error("status 'unclosed") == "refused"
    assert host.calls() == []


@pytest.mark.parametrize("command", [
    "install ../x 1", "install A 1", "stop x;y", "stop 'x;y'", "install x 0", "install x 01",
    "install x -1", "install x 1.0", "status", "status x y", "run x abc", "run x ABCDEF012345",
    "run x abcdef0123456", "settings x/y", "install x 1 extra", "logs -x", "start 'x\n'", "start 'x '",
    "install " + "a" * 65 + " 1", "status ٠", "prune x ١",
])
def test_bad_slug_refused(host, command):
    assert host.error(command) == "refused"
    assert not (host.home / "packages").exists()


def test_argv_is_used_without_ssh_original_command(host, tmp_path):
    env = {"HOME": str(host.home), "PATH": "/usr/bin:/bin"}
    p = subprocess.run([sys.executable, str(SCRIPT), "rm", "-rf", "/"], env=env, capture_output=True)
    assert p.returncode == 2 and json.loads(p.stdout) == {"error": "refused"}


def test_install_unpacks_and_refuses_traversal(host):
    assert host.ok("install demo 1", archive()) == {"installed": 1}
    root = host.pkg("demo")
    assert (root / "v1" / "teamai-package" / "teamai-package.service").is_file()
    assert (root / "venv-v1" / "bin" / "python").exists()

    for evil in (_member("../evil"), _member("teamai-package/../../evil"), _member("/tmp/evil"),
                 _member("teamai-package/link", tarfile.SYMTYPE, "/etc/passwd"),
                 _member("teamai-package/hard", tarfile.LNKTYPE, "teamai-package/manifest.json"),
                 _member("teamai-package/fifo", tarfile.FIFOTYPE),
                 _member("elsewhere/file")):
        message = host.error("install demo 2", archive(evil=evil))
        assert "refused" in message and evil.name in message
        assert not (root / "v2").exists() and not (root / "venv-v2").exists()
    assert sorted(p.name for p in root.iterdir() if not p.name.startswith(".")) == ["v1", "venv-v1"]
    assert not (host.home.parent / "evil").exists()


def test_install_refuses_garbage_and_oversize(host):
    assert "not a tar.gz" in host.error("install demo 1", b"not an archive")
    assert "64 MB" in host.error("install demo 1", b"\0" * (64 * 1024 * 1024 + 1))
    assert not (host.pkg("demo") / "v1").exists()


def test_install_refuses_the_current_version(host):
    host.ok("install demo 1", archive())
    host.ok("switch demo 1")
    assert "current" in host.error("install demo 1", archive())


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_settings_writes_home_and_keeps_absent_keys(host):
    host.ok("install demo 1", archive())
    first = {"settings": {"listen": ["127.0.0.1:7450"], "teamai": {"url": "https://server.example",
                                                                  "instance": "i1"}},
             "secrets": {"TEAMAI_HEALTH": "h1", "API": "a1"},
             "hook_secrets": {"demo": "s1"},
             "destinations": {"out": {"url": "https://server.example/hooks/x", "secret": "d1"}},
             "provider_keys": {"anthropic": "k1"}}
    written = host.ok("settings demo", json.dumps(first).encode())["written"]
    assert set(written) == {"settings.json", "secrets/secrets.json", "secrets/hook-secrets.json",
                            "secrets/destinations.json", "secrets/provider-keys/anthropic"}
    home = host.pkg("demo") / "home"
    assert json.loads((home / "settings.json").read_text()) == first["settings"]
    assert json.loads((home / "secrets" / "secrets.json").read_text()) == first["secrets"]
    assert json.loads((home / "secrets" / "hook-secrets.json").read_text()) == {"demo": "s1"}
    assert (home / "secrets" / "provider-keys" / "anthropic").read_text() == "k1"
    assert _mode(home / "secrets") == 0o700
    assert _mode(home / "secrets" / "provider-keys") == 0o700
    for f in ("secrets.json", "hook-secrets.json", "destinations.json", "provider-keys/anthropic"):
        assert _mode(home / "secrets" / f) == 0o600, f

    second = {"secrets": {"API": "a2"}, "provider_keys": {"openai": "k2"}}
    written = host.ok("settings demo", json.dumps(second).encode())["written"]
    assert set(written) == {"secrets/secrets.json", "secrets/provider-keys/openai"}
    assert json.loads((home / "secrets" / "secrets.json").read_text()) == {"TEAMAI_HEALTH": "h1", "API": "a2"}
    assert (home / "secrets" / "provider-keys" / "anthropic").read_text() == "k1"
    assert (home / "secrets" / "provider-keys" / "openai").read_text() == "k2"
    assert json.loads((home / "settings.json").read_text()) == first["settings"]


@pytest.mark.parametrize("body", [
    b"not json", b"[]", b'{"unknown": {}}', b'{"settings": []}', b'{"secrets": {"A": 1}}',
    b'{"provider_keys": {"../x": "k"}}', b'{"provider_keys": {".hidden": "k"}}',
    b'{"destinations": {"out": "x"}}',
])
def test_settings_refuses_bad_input(host, body):
    host.ok("install demo 1", archive())
    assert host.error("settings demo", body)
    assert not (host.pkg("demo") / "home" / "secrets" / "provider-keys" / "x").exists()


def test_settings_needs_an_installed_package(host):
    assert "no package demo" in host.error("settings demo", b"{}")
    assert not host.pkg("demo").exists()


def test_switch_writes_unit_and_restarts(host):
    host.ok("install demo 1", archive())
    assert host.ok("switch demo 1") == {"current": 1, "previous": None}
    root = host.pkg("demo")
    assert (root / "current").read_text().strip() == "1"
    unit = host.unit("demo").read_text()
    assert f"ExecStart={root}/venv-v1/bin/python -m app.package serve --archive " \
           f"{root}/v1/teamai-package --home {root}/home" in unit
    assert f"WorkingDirectory={root}/v1/teamai-package/engine" in unit
    calls = host.calls()
    reload = next(i for i, c in enumerate(calls) if c.startswith("systemctl --user daemon-reload"))
    restart = next(i for i, c in enumerate(calls)
                   if c.startswith("systemctl --user restart teamai-pkg-demo"))
    assert reload < restart
    assert all(f"XDG=/run/user/{os.getuid()}" in c for c in calls)


def test_switch_refuses_a_version_not_installed(host):
    host.ok("install demo 1", archive())
    assert "v2 is not installed" in host.error("switch demo 2")
    assert not (host.pkg("demo") / "current").exists()


def test_rollback_returns_to_previous(host):
    host.ok("install demo 1", archive())
    host.ok("install demo 2", archive())
    assert "no previous" in host.error("rollback demo")
    host.ok("switch demo 1")
    assert host.ok("switch demo 2") == {"current": 2, "previous": 1}
    assert host.ok("rollback demo") == {"current": 1, "previous": 2}
    assert "/v1/teamai-package" in host.unit("demo").read_text()
    assert (host.pkg("demo") / "current").read_text().strip() == "1"


def test_start_stop_status(host):
    host.ok("install demo 1", archive())
    host.ok("switch demo 1")
    assert host.ok("status demo") == {"active": False, "current": 1}
    assert host.ok("status demo", FAKE_ACTIVE="1") == {"active": True, "current": 1}
    host.ok("stop demo")
    host.ok("start demo")
    calls = host.calls()
    assert any(c.startswith("systemctl --user stop teamai-pkg-demo") for c in calls)
    assert any(c.startswith("systemctl --user start teamai-pkg-demo") for c in calls)
    assert "no package other" in host.error("status other")


def test_prune_keeps_only_the_given_version(host):
    for n in (1, 2, 3):
        host.ok("install demo %d" % n, archive())
    host.ok("switch demo 2")
    assert "current" in host.error("prune demo 3")
    assert host.ok("prune demo 2") == {"kept": 2, "removed": [1, 3]}
    names = sorted(p.name for p in host.pkg("demo").iterdir() if not p.name.startswith("."))
    assert names == ["current", "home", "v2", "venv-v2"]


def test_remove_reports_size_and_deletes(host):
    host.ok("install demo 1", archive())
    host.ok("switch demo 1")
    data = host.pkg("demo") / "home" / "data"
    (data / "sub").mkdir(parents=True)
    (data / "runs.sqlite").write_bytes(b"x" * 100)
    (data / "sub" / "f").write_bytes(b"y" * 23)
    assert host.ok("size demo") == {"data_bytes": 123}
    assert host.ok("remove demo") == {"removed": True, "data_bytes": 123}
    assert not host.pkg("demo").exists()
    assert not host.unit("demo").exists()
    calls = host.calls()
    assert any(c.startswith("systemctl --user stop teamai-pkg-demo") for c in calls)
    assert any(c.startswith("systemctl --user disable teamai-pkg-demo") for c in calls)
    assert host.ok("remove demo") == {"removed": True, "data_bytes": 0}


def test_runs_and_run_answer_one_json_object(host):
    assert "no package demo" in host.error("runs demo")
    host.ok("install demo 1", archive())
    assert "not been switched" in host.error("runs demo")
    host.ok("switch demo 1")
    assert host.ok("runs demo") == {"runs": [{"id": "abcdef012345",
                                              "home": str(host.pkg("demo") / "home")}]}
    assert host.ok("run demo abcdef012345") == {"events": [
        {"type": "run_started", "run": "abcdef012345"}, {"type": "run_finished", "run": "abcdef012345"}]}
    assert host.error("run demo ffffffffffff") == "output too large"
    assert "no run 000000000000" in host.error("run demo 000000000000")


def test_logs(host):
    host.ok("install demo 1", archive())
    assert host.ok("logs demo") == {"lines": ["line one", "line two"]}
    call = [c for c in host.calls() if c.startswith("journalctl")][0]
    assert "--user -u teamai-pkg-demo" in call and "-n 100" in call


def test_info_shape(host):
    info = host.ok("info")
    assert set(info) == {"helper", "distro", "python", "bwrap", "passt", "linger", "disk_free_mb",
                         "tailnet_ip", "ports_in_use", "sandbox_problems"}
    assert info["helper"] == HELPER_VERSION == 3
    assert info["sandbox_problems"] == []
    assert info["python"] == ".".join(map(str, sys.version_info[:3]))
    assert isinstance(info["bwrap"], bool) and isinstance(info["passt"], bool)
    assert isinstance(info["linger"], bool)
    assert isinstance(info["disk_free_mb"], int) and info["disk_free_mb"] > 0
    assert info["tailnet_ip"] == "100.64.0.7"
    assert isinstance(info["ports_in_use"], list)
    assert all(isinstance(p, int) for p in info["ports_in_use"])


def test_the_script_imports_only_the_standard_library():
    text = SCRIPT.read_text()
    assert "from app" not in text and "import app" not in text
    p = subprocess.run([sys.executable, "-I", "-c",
                        "import ast,sys; t=ast.parse(open(sys.argv[1]).read());"
                        "print(' '.join(sorted({(a.name if isinstance(n, ast.Import) else n.module)"
                        ".split('.')[0] for n in ast.walk(t) if isinstance(n,(ast.Import,ast.ImportFrom))"
                        " for a in (n.names if isinstance(n, ast.Import) else [n])})))", str(SCRIPT)],
                       capture_output=True, text=True)
    modules = p.stdout.split()
    assert modules and all(m in sys.stdlib_module_names or m == "__future__" for m in modules), modules


def test_a_hung_package_command_times_out(host):
    import time

    host.ok("install demo 1", archive())
    host.ok("switch demo 1")
    start = time.monotonic()
    assert host.error("run demo eeeeeeeeeeee", TEAMAI_DEPLOY_TIMEOUT_S="1") == "run timed out after 1 s"
    assert time.monotonic() - start < 20


SYSTEM_PYTHON = Path("/usr/bin/python3")


@pytest.mark.skipif(not SYSTEM_PYTHON.exists(), reason="the shebang names /usr/bin/python3")
def test_the_shebang_ignores_the_user_site_and_python_env(host, tmp_path):
    marker = tmp_path / "planted"
    plant = f"open({str(marker)!r}, 'a').write('x')\n"
    user_site = Path(subprocess.run(
        [str(SYSTEM_PYTHON), "-c", "import site; print(site.getusersitepackages())"],
        env={"HOME": str(host.home)}, capture_output=True, text=True, check=True).stdout.strip())
    assert str(user_site).startswith(str(host.home))
    user_site.mkdir(parents=True)
    (user_site / "usercustomize.py").write_text(plant)
    (user_site / "planted.pth").write_text("import os; " + plant)
    env_dir = tmp_path / "pythonpath"
    env_dir.mkdir()
    (env_dir / "sitecustomize.py").write_text(plant)
    script = tmp_path / "teamai-deploy"
    shutil.copyfile(SCRIPT, script)
    script.chmod(0o755)
    env = {"HOME": str(host.home), "PATH": "/usr/bin:/bin", "SSH_ORIGINAL_COMMAND": "info",
           "PYTHONPATH": str(env_dir), "PYTHONSTARTUP": str(env_dir / "sitecustomize.py")}
    p = subprocess.run([str(script)], env=env, capture_output=True, timeout=60)
    assert p.returncode == 0, p
    assert json.loads(p.stdout)["helper"] == HELPER_VERSION
    assert not marker.exists()


def test_info_runs_the_sandbox_and_its_network_helper_once(host):
    # Present is not working: on Ubuntu 24.04 without an AppArmor profile both are installed and fail.
    host.ok("info")
    calls = host.calls()
    bwrap = [c for c in calls if c.startswith("bwrap ")]
    pasta = [c for c in calls if c.startswith("pasta ")]
    assert bwrap == ["bwrap --ro-bind / / --unshare-net --unshare-pid --die-with-parent true"]
    assert pasta == ["pasta --quiet --foreground --config-net -- true"]


@pytest.mark.parametrize("fail, want", [
    ("pasta", ["the network helper (pasta) failed: clone: Operation not permitted"]),
    ("bwrap", ["the sandbox (bwrap) failed: clone: Operation not permitted"]),
    ("bwrap pasta", ["the sandbox (bwrap) failed: clone: Operation not permitted",
                     "the network helper (pasta) failed: clone: Operation not permitted"]),
])
def test_info_names_a_sandbox_that_does_not_run(host, fail, want):
    assert host.ok("info", FAKE_FAIL=fail)["sandbox_problems"] == want


# ------------------------------------------------------------------------- folderinfo and folderget

from app.deployer.remote import teamai_deploy as D  # noqa: E402


def _call_main(monkeypatch, verb: list[str], body) -> tuple[int, bytes]:
    """main() in this process, as the host would run it: the body on stdin, the answer on stdout."""
    out = io.BytesIO()
    stdout = io.TextIOWrapper(out, encoding="utf-8", write_through=True)
    with monkeypatch.context() as m:  # only these: a test's own patches (Path.home) stay
        m.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(body).encode())))
        m.setattr(sys, "stdout", stdout)
        m.delenv("SSH_ORIGINAL_COMMAND", raising=False)
        code = D.main(verb)
        stdout.flush()
    return code, out.getvalue()


@pytest.fixture
def run_helper(monkeypatch):
    def run(verb: list[str], body) -> dict:
        code, out = _call_main(monkeypatch, verb, body)
        data = json.loads(out)
        assert (code == 0) == ("error" not in data), (code, data)
        return data
    return run


@pytest.fixture
def run_helper_raw(monkeypatch):
    def run(verb: list[str], body, with_code: bool = False):
        code, out = _call_main(monkeypatch, verb, body)
        return (code, out) if with_code else out
    return run


def tar_names(data: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        return [m.name for m in tar.getmembers()]


def test_folderinfo_counts_files(tmp_path, run_helper):
    (tmp_path / "a").mkdir(); (tmp_path / "a" / "x.yaml").write_text("12345")
    assert run_helper(["folderinfo"], {"path": str(tmp_path), "cap": 1000}) | {"newest": 0} == \
        {"files": 1, "bytes": 5, "newest": 0, "skipped": 0}


def test_folderinfo_newest_is_at_least_the_newest_file(tmp_path, run_helper):
    (tmp_path / "old").write_text("o"); os.utime(tmp_path / "old", (1000, 1000))
    (tmp_path / "new").write_text("n"); os.utime(tmp_path / "new", (2000, 2000))
    assert run_helper(["folderinfo"], {"path": str(tmp_path), "cap": 1000})["newest"] >= 2000


def _fingerprint(root, run_helper):
    return run_helper(["folderinfo"], {"path": str(root), "cap": 10000})


def _age_all(root, when=1000):
    """Every mtime back to `when`: only a ctime (which cannot be set) still says what changed."""
    for p in [root, *root.rglob("*")]:
        os.utime(p, (when, when), follow_symlinks=False)


@pytest.mark.parametrize("deep", [False, True])
def test_a_rename_changes_the_fingerprint(tmp_path, run_helper, deep):
    root = tmp_path / "root"; (root / "sub").mkdir(parents=True)
    where = root / "sub" if deep else root
    (where / "a.yaml").write_text("12345")
    _age_all(root)
    before = _fingerprint(root, run_helper)
    time.sleep(0.02)
    os.rename(where / "a.yaml", where / "b.yaml")
    _age_all(root)  # the folders' mtimes put back: the renamed file's ctime still moved
    after = _fingerprint(root, run_helper)
    assert after != before and after["newest"] > before["newest"]


def test_a_same_size_replace_with_the_old_mtime_changes_the_fingerprint(tmp_path, run_helper):
    root = tmp_path / "root"; root.mkdir()
    (root / "a.yaml").write_text("12345")
    _age_all(root)
    before = _fingerprint(root, run_helper)
    time.sleep(0.02)
    (root / "a.yaml").write_text("54321")  # same size
    _age_all(root)  # and the same mtime as before
    assert _fingerprint(root, run_helper) != before


def test_key_folders_inside_a_folder_are_skipped_and_counted(tmp_path, run_helper, run_helper_raw):
    root = tmp_path / "root"
    for key in (".ssh", ".gnupg"):
        (root / "deep" / key / "inner").mkdir(parents=True)
        (root / "deep" / key / "id_ed25519").write_text("PRIVATE")
        (root / "deep" / key / "inner" / "more").write_text("PRIVATE")
    (root / "ok").write_text("o")
    (root / ".sshx").write_text("x")  # a file of a similar name is sent
    assert _fingerprint(root, run_helper) | {"newest": 0} == {"files": 2, "bytes": 2, "newest": 0, "skipped": 2}
    out = run_helper_raw(["folderget"], {"path": str(root), "cap": 1000})
    assert tar_names(out) == [".sshx", "deep", "ok"]
    assert b"PRIVATE" not in out


def test_folderget_sends_the_files_with_plain_modes(tmp_path, run_helper_raw):
    (tmp_path / "a").mkdir(); (tmp_path / "a" / "x.yaml").write_text("12345")
    (tmp_path / "run.sh").write_text("#!/bin/sh\n"); (tmp_path / "run.sh").chmod(0o700)
    (tmp_path / "a" / "x.yaml").chmod(0o600)
    code, out = run_helper_raw(["folderget"], {"path": str(tmp_path), "cap": 1000}, with_code=True)
    assert code == 0
    with tarfile.open(fileobj=io.BytesIO(out), mode="r:") as tar:
        members = {m.name: m for m in tar.getmembers()}
        assert set(members) == {"a", "a/x.yaml", "run.sh"}
        assert tar.extractfile("a/x.yaml").read() == b"12345"
    assert members["a"].isdir() and members["a"].mode == 0o755
    assert members["a/x.yaml"].mode == 0o644 and members["run.sh"].mode == 0o755
    assert all(m.uname == "" and m.gname == "" and m.uid == 0 and m.gid == 0 for m in members.values())


def test_a_link_leaving_the_folder_is_not_sent(tmp_path, run_helper_raw):       # Review Focus 4
    outside = tmp_path / "outside"; outside.mkdir(); (outside / "secret").write_text("s")
    root = tmp_path / "root"; root.mkdir(); (root / "ok").write_text("o")
    (root / "leak").symlink_to(outside); (root / "leak2").symlink_to(outside / "secret")
    names = tar_names(run_helper_raw(["folderget"], {"path": str(root), "cap": 1000}))
    assert names == ["ok"]


def test_links_are_skipped_and_counted(tmp_path, run_helper):
    (tmp_path / "ok").write_text("o")
    (tmp_path / "to-dir").symlink_to("/etc"); (tmp_path / "to-file").symlink_to("/etc/hostname")
    assert run_helper(["folderinfo"], {"path": str(tmp_path), "cap": 1000})["skipped"] == 2


@pytest.mark.parametrize("path", ["/", "/etc", "/etc/ssl", "/proc/1", "/var/lib/docker", "relative"])
def test_refused_paths(path, run_helper):
    assert "error" in run_helper(["folderinfo"], {"path": path, "cap": 1000})


@pytest.mark.parametrize("path, reason", [
    ("relative", "not absolute"), ("/", "is /"), ("/proc", "/proc"), ("/proc/self", "/proc"),
    ("/sys", "/sys"), ("/dev", "/dev"), ("/run", "/run"), ("/etc", "/etc"), ("/root", "/root"),
    ("/boot", "/boot"), ("/var/lib", "/var/lib"), ("/var/lib/dpkg", "/var/lib"), ("/var", "/var/lib"),
])
def test_folder_refusal_names_the_reason(path, reason):
    text = D.folder_refusal(path)
    assert text is not None and text.startswith(f"{path}: ") and reason in text


def test_not_a_directory_is_refused(tmp_path):
    (tmp_path / "f").write_text("x")
    assert D.folder_refusal(str(tmp_path / "f")) == f"{tmp_path / 'f'}: not a directory"
    assert D.folder_refusal(str(tmp_path / "missing")) == f"{tmp_path / 'missing'}: not a directory"
    assert D.folder_refusal(str(tmp_path)) is None


def test_the_helpers_own_home_is_refused(tmp_path, monkeypatch, run_helper):
    (tmp_path / "packages").mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for p in (tmp_path, tmp_path / "packages", tmp_path.parent):
        assert "error" in run_helper(["folderinfo"], {"path": str(p), "cap": 1000})


@pytest.mark.parametrize("part", [".ssh", ".gnupg"])
def test_a_key_folder_is_refused(tmp_path, run_helper, part):
    (tmp_path / part / "sub").mkdir(parents=True)
    for p in (tmp_path / part, tmp_path / part / "sub"):
        assert f"{part}" in run_helper(["folderinfo"], {"path": str(p), "cap": 1000})["error"]


def test_over_the_cap_is_refused_whole(tmp_path, run_helper_raw):
    (tmp_path / "big").write_bytes(b"x" * 2000)
    code, out = run_helper_raw(["folderget"], {"path": str(tmp_path), "cap": 1000}, with_code=True)
    assert code == 2 and b"over the cap" in out and not out.startswith(b"big")
    assert json.loads(out) == {"error": "the folder is 2000 bytes, over the cap of 1000"}


def test_many_small_files_whose_archive_is_too_big_are_refused(tmp_path, monkeypatch, run_helper):
    monkeypatch.setattr(D, "FOLDER_TAR_SLACK", 4096)
    for i in range(20):
        (tmp_path / f"f{i}").write_text("x")
    assert "archive" in run_helper(["folderinfo"], {"path": str(tmp_path), "cap": 1000})["error"]


@pytest.mark.parametrize("body", [
    {"path": "/srv"}, {"cap": 5}, {"path": 5, "cap": 5}, {"path": "/srv", "cap": 0},
    {"path": "/srv", "cap": 64 * 1024 ** 3 + 1}, {"path": "/srv", "cap": True}, {"path": "/srv", "cap": 1.5},
    {"path": "/srv", "cap": 5, "more": 1}, [1], "x", {"path": "/s\x00rv", "cap": 5},
])
def test_a_bad_request_is_refused(run_helper, body):
    assert "error" in run_helper(["folderinfo"], body)


def test_folder_verbs_take_no_arguments(run_helper):
    assert run_helper(["folderinfo", "x"], {"path": "/srv", "cap": 5}) == {"error": "refused"}
    assert run_helper(["folderget", "x"], {"path": "/srv", "cap": 5}) == {"error": "refused"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 file")
def test_a_fifo_and_an_unreadable_file_are_skipped_and_counted(tmp_path, run_helper, run_helper_raw):
    (tmp_path / "ok").write_text("o")
    os.mkfifo(tmp_path / "pipe")
    (tmp_path / "locked").write_text("l"); (tmp_path / "locked").chmod(0)
    info = run_helper(["folderinfo"], {"path": str(tmp_path), "cap": 1000})
    assert info | {"newest": 0} == {"files": 1, "bytes": 1, "newest": 0, "skipped": 2}
    assert tar_names(run_helper_raw(["folderget"], {"path": str(tmp_path), "cap": 1000})) == ["ok"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 folder")
def test_an_unreadable_folder_is_skipped_and_counted(tmp_path, run_helper):
    (tmp_path / "shut").mkdir(); (tmp_path / "shut" / "x").write_text("x"); (tmp_path / "shut").chmod(0)
    try:
        assert run_helper(["folderinfo"], {"path": str(tmp_path), "cap": 1000})["skipped"] == 1
    finally:
        (tmp_path / "shut").chmod(0o755)


def test_a_socket_is_skipped_and_counted(tmp_path, run_helper):
    import socket

    with socket.socket(socket.AF_UNIX) as s:
        s.bind(str(tmp_path / "sock"))
        assert run_helper(["folderinfo"], {"path": str(tmp_path), "cap": 1000})["skipped"] == 1


def test_a_path_through_a_link_is_judged_by_where_it_leads(tmp_path, run_helper):
    (tmp_path / "conf").symlink_to("/etc")
    assert "/etc" in run_helper(["folderinfo"], {"path": str(tmp_path / "conf"), "cap": 1000})["error"]
    real = tmp_path / "real"; real.mkdir(); (real / "f").write_text("x")
    (tmp_path / "alias").symlink_to(real)
    assert run_helper(["folderinfo"], {"path": str(tmp_path / "alias"), "cap": 1000})["files"] == 1


def test_a_folder_too_deep_is_cut_and_counted(tmp_path, monkeypatch, run_helper):
    monkeypatch.setattr(D, "FOLDER_MAX_DEPTH", 3)
    deep = tmp_path / "1" / "2" / "3" / "4"
    deep.mkdir(parents=True); (deep / "f").write_text("x"); (tmp_path / "1" / "g").write_text("y")
    assert run_helper(["folderinfo"], {"path": str(tmp_path), "cap": 1000}) | {"newest": 0} == \
        {"files": 1, "bytes": 1, "newest": 0, "skipped": 1}


def _swap_dir_for_link(d: Path, target: Path) -> None:
    shutil.rmtree(d)
    d.symlink_to(target)


def test_a_folder_swapped_for_a_link_after_the_walk_is_not_followed(tmp_path):
    secrets = tmp_path / "secrets"; secrets.mkdir(); (secrets / "key").write_text("SECRET")
    root = tmp_path / "root"; (root / "sub").mkdir(parents=True)
    (root / "sub" / "key").write_text("bait"); (root / "ok").write_text("o")
    fd = D.open_folder(str(root))
    try:
        entries, info = D.folder_scan(fd, 1000)
        assert [e.parts for e in entries] == [("ok",), ("sub",), ("sub", "key")]
        _swap_dir_for_link(root / "sub", secrets)
        out = io.BytesIO()
        assert D.write_folder_tar(fd, entries, out) == 2  # the folder and the file under it
    finally:
        os.close(fd)
    assert tar_names(out.getvalue()) == ["ok"]
    assert b"SECRET" not in out.getvalue()


def test_a_file_replaced_after_the_walk_is_skipped_and_one_that_grew_is_cut(tmp_path):
    (tmp_path / "swap").write_text("aaaa"); (tmp_path / "grow").write_text("bb")
    (tmp_path / "gone").write_text("cc")
    fd = D.open_folder(str(tmp_path))
    try:
        entries, _ = D.folder_scan(fd, 1000)
        (tmp_path / "swap").unlink(); (tmp_path / "swap").symlink_to("/etc/hostname")
        (tmp_path / "grow").write_text("bb" + "x" * 5000)
        (tmp_path / "other").write_text("other inode"); os.replace(tmp_path / "other", tmp_path / "gone")
        out = io.BytesIO()
        assert D.write_folder_tar(fd, entries, out) == 2
    finally:
        os.close(fd)
    with tarfile.open(fileobj=io.BytesIO(out.getvalue()), mode="r:") as tar:
        assert tar.getnames() == ["grow"]
        assert tar.extractfile("grow").read() == b"bb"


def test_a_file_that_shrank_after_the_walk_keeps_the_archive_whole(tmp_path):
    (tmp_path / "f").write_text("12345678")
    fd = D.open_folder(str(tmp_path))
    try:
        entries, _ = D.folder_scan(fd, 1000)
        with open(tmp_path / "f", "r+") as fh:
            fh.truncate(3)
        out = io.BytesIO()
        D.write_folder_tar(fd, entries, out)
    finally:
        os.close(fd)
    with tarfile.open(fileobj=io.BytesIO(out.getvalue()), mode="r:") as tar:
        assert tar.extractfile("f").read() == b"123\0\0\0\0\0"


def test_folder_walk_lists_relative_paths(tmp_path):
    (tmp_path / "a").mkdir(); (tmp_path / "a" / "x").write_text("12"); (tmp_path / "b").write_text("3")
    paths, info = D.folder_walk(tmp_path, 1000)
    assert paths == [Path("a"), Path("a/x"), Path("b")]
    assert info | {"newest": 0} == {"files": 2, "bytes": 3, "newest": 0, "skipped": 0}
    with pytest.raises(D.Refused, match="^the folder is 3 bytes, over the cap of 2$"):
        D.folder_walk(tmp_path, 2)


def test_folderget_through_the_script_writes_only_the_archive(host, tmp_path):
    root = tmp_path / "share"; root.mkdir(); (root / "doc.txt").write_text("hello")
    env = {"HOME": str(host.home), "PATH": "/usr/bin:/bin", "SSH_ORIGINAL_COMMAND": "folderget"}
    p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps({"path": str(root), "cap": 100}).encode(),
                       env=env, capture_output=True, timeout=60)
    assert p.returncode == 0, p.stderr
    with tarfile.open(fileobj=io.BytesIO(p.stdout), mode="r:") as tar:
        assert tar.getnames() == ["doc.txt"] and tar.extractfile("doc.txt").read() == b"hello"
    p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps({"path": "/etc", "cap": 100}).encode(),
                       env=env, capture_output=True, timeout=60)
    assert p.returncode == 2 and json.loads(p.stdout)["error"].startswith("/etc: ")


@pytest.mark.parametrize("verb", ["folderinfo", "folderget"])
def test_the_folder_opened_is_the_one_judged_resolved_once(tmp_path, monkeypatch, run_helper_raw, verb):
    # A link swapped in after the judging must not be followed: were the path resolved a second
    # time to open it, the second answer (here /etc) would be opened and sent unjudged.
    listed = tmp_path / "listed"; listed.mkdir(); (listed / "ok").write_text("o")
    real_realpath = os.path.realpath
    calls = []

    def swapping_realpath(p, *a, **kw):
        if str(p) == str(listed):
            calls.append(p)
            return str(listed) if len(calls) == 1 else "/etc"
        return real_realpath(p, *a, **kw)

    monkeypatch.setattr(D.os.path, "realpath", swapping_realpath)
    code, out = run_helper_raw([verb], {"path": str(listed), "cap": 100000}, with_code=True)
    monkeypatch.undo()
    assert code == 0, out
    if verb == "folderinfo":
        assert json.loads(out) | {"newest": 0} == {"files": 1, "bytes": 1, "newest": 0, "skipped": 0}
    else:
        assert tar_names(out) == ["ok"]
    assert len(calls) == 1


def test_judge_folder_returns_the_realpath_it_judged(tmp_path):
    real = tmp_path / "real"; real.mkdir(); (tmp_path / "alias").symlink_to(real)
    assert D.judge_folder(str(tmp_path / "alias")) == (None, str(real))
    assert D.judge_folder("relative") == ("relative: not absolute", "")
    assert D.judge_folder("/etc")[0] == "/etc: /etc is a system folder"


@pytest.mark.parametrize("home", ["/h ome", "/h%h", "/$HOME", "/h\\x", "/h'", "/h\nExecStart=x"])
def test_a_unit_has_no_path_that_systemd_would_change(home):
    with pytest.raises(D.Refused, match="unit path"):
        D._fill_unit("ExecStart={python} --home {home}", Path("/p"), Path("/a"), Path(home))
    assert D._fill_unit("ExecStart={python} --home {home}", Path("/p"), Path("/a"), Path("/h")) == "ExecStart=/p --home /h"
