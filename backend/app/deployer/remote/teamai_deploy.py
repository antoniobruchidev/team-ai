#!/usr/bin/python3 -I
"""teamai-deploy: the only thing TeamAI can run on a host, as the user `team-ai`.

Installed root-owned (the setup script puts it at /usr/local/lib/teamai/teamai-deploy) and named in
the root-owned /etc/ssh/teamai/authorized_keys as `restrict,command="..."`, so TeamAI's key runs
this and nothing else. The verb TeamAI asked for arrives in SSH_ORIGINAL_COMMAND (locally, through `sudo -u team-ai`,
in argv). It is split with shlex and checked strictly: a fixed set of verbs, each with a fixed
number of arguments of a fixed shape, and never a path from the caller. Anything else is refused.

It prints one JSON object on stdout and exits 0, or prints {"error": "<text>"} and exits 2
(`runs` and `run` wrap the package's own output as {"runs": [...]} and {"events": [...]}).
Standard library only: it runs on the host's own Python, and it must not import anything from
TeamAI.

Layout under $HOME:
    packages/<slug>/v<N>/teamai-package/   the unpacked archive of version N
    packages/<slug>/venv-v<N>/             its venv
    packages/<slug>/home/                  the package home (settings, secrets, data)
    packages/<slug>/current                the version the unit runs
    packages/<slug>/previous               the version the last switch left (for rollback)
    .config/systemd/user/teamai-pkg-<slug>.service

The shebang's -I (isolated mode) is load-bearing: without it Python would load the user site
(~/.local/lib/python3.X/site-packages, usercustomize.py, .pth files) and PYTHON* variables, which
anything running as team-ai could plant, and take over every later call of this command.

Test hooks (for the tests only):
    TEAMAI_DEPLOY_NO_PIP=1 makes `install` build the venv without pip and skip installing the
    engine's requirements; a package installed with it cannot start.
    TEAMAI_DEPLOY_TIMEOUT_S=<n> shortens the deadline of `runs`, `run` and `logs` (default 120 s).
"""

from __future__ import annotations

import fcntl
import json
import os
import platform
import pwd
import re
import selectors
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath

HELPER_VERSION = 2  # 2: info runs the sandbox and its network helper

ARCHIVE_CAP = 64 * 1024 * 1024
UNPACKED_CAP = 1024 * 1024 * 1024  # a small gzip can claim a huge tree; the disk is not the caller's
SETTINGS_CAP = 1024 * 1024
OUTPUT_CAP = 1024 * 1024
COMMAND_TIMEOUT_S = 120  # runs, run and logs
LOG_LINES = 100
TOP = "teamai-package"

SLUG = re.compile(r"[a-z][a-z0-9-]{0,63}", re.ASCII)
VERSION = re.compile(r"[1-9][0-9]{0,8}", re.ASCII)
RUN_ID = re.compile(r"[0-9a-f]{12}", re.ASCII)
PROVIDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", re.ASCII)

SETTINGS_KEYS = {"settings", "secrets", "hook_secrets", "destinations", "provider_keys"}


class Refused(Exception):
    """An answer of {"error": <text>}, exit 2."""


# ---------------------------------------------------------------------------------------- parsing

def _shape(pattern: re.Pattern, value: str) -> str:
    if pattern.fullmatch(value) is None:
        raise Refused("refused")
    return value


# verb -> the shape of each argument, in order
VERBS: dict[str, tuple[re.Pattern, ...]] = {
    "info": (),
    "install": (SLUG, VERSION),
    "settings": (SLUG,),
    "switch": (SLUG, VERSION),
    "rollback": (SLUG,),
    "start": (SLUG,),
    "stop": (SLUG,),
    "restart": (SLUG,),
    "status": (SLUG,),
    "prune": (SLUG, VERSION),
    "remove": (SLUG,),
    "size": (SLUG,),
    "runs": (SLUG,),
    "run": (SLUG, RUN_ID),
    "logs": (SLUG,),
}


def parse(argv: list[str], environ: dict[str, str]) -> list[str]:
    """The checked verb and arguments. SSH_ORIGINAL_COMMAND, when set, is the whole command."""
    if "SSH_ORIGINAL_COMMAND" in environ:
        try:
            words = shlex.split(environ["SSH_ORIGINAL_COMMAND"])
        except ValueError:
            raise Refused("refused") from None
    else:
        words = list(argv)
    if not words or words[0] not in VERBS:
        raise Refused("refused")
    shapes = VERBS[words[0]]
    if len(words) - 1 != len(shapes):
        raise Refused("refused")
    for shape, word in zip(shapes, words[1:]):
        _shape(shape, word)
    return words


# ---------------------------------------------------------------------------------------- helpers

def home_dir() -> Path:
    """$HOME when this user owns it, else the passwd entry's home."""
    env = os.environ.get("HOME")
    if env and os.path.isabs(env):
        try:
            if os.stat(env).st_uid == os.getuid():
                return Path(env)
        except OSError:
            pass
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def packages_dir() -> Path:
    return home_dir() / "packages"


def pkg_dir(slug: str) -> Path:
    return packages_dir() / slug


def unit_name(slug: str) -> str:
    return f"teamai-pkg-{slug}"


def unit_path(slug: str) -> Path:
    return home_dir() / ".config" / "systemd" / "user" / f"{unit_name(slug)}.service"


def installed(slug: str) -> Path:
    root = pkg_dir(slug)
    if not root.is_dir():
        raise Refused(f"no package {slug}")
    return root


def read_version(path: Path) -> int | None:
    try:
        text = path.read_text().strip()
    except FileNotFoundError:
        return None
    return int(text) if VERSION.fullmatch(text) else None


def write_file(path: Path, data: bytes, mode: int = 0o644) -> None:
    """Atomically, with `mode` from the start (a secret is never readable by others, even briefly)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def read_stdin(cap: int, what: str) -> bytes:
    data = sys.stdin.buffer.read(cap + 1)
    if len(data) > cap:
        raise Refused(f"the {what} is over {cap // (1024 * 1024)} MB")
    return data


def tree_bytes(path: Path) -> int:
    """The size of the files under `path`, never following a link."""
    total = 0
    for dirpath, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def user_env() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return env


def systemctl(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(["systemctl", "--user", *args], env=user_env(), capture_output=True,
                       text=True, timeout=120)
    if check and p.returncode != 0:
        why = (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1]
        raise Refused(f"systemctl {args[0]} failed: {why}")
    return p


class Lock:
    """One changing operation on a package at a time."""

    def __init__(self, slug: str) -> None:
        self.path = packages_dir() / ".locks" / slug

    def __enter__(self) -> "Lock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.fd)
            raise Refused("another operation on this package is running") from None
        return self

    def __exit__(self, *exc) -> None:
        os.close(self.fd)


# ------------------------------------------------------------------------------------------- info

def _distro() -> str | None:
    try:
        text = Path("/etc/os-release").read_text()
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("ID="):
            return line[3:].strip().strip('"').strip("'") or None
    return None


def _tailnet_ip() -> str | None:
    """The first IPv4 address in 100.64.0.0/10 (Tailscale's range) on any interface."""
    import ipaddress

    try:
        p = subprocess.run(["ip", "-o", "-4", "addr", "show"], capture_output=True, text=True,
                           timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    cgnat = ipaddress.ip_network("100.64.0.0/10")
    for match in re.finditer(r"\binet (\d+\.\d+\.\d+\.\d+)/", p.stdout):
        try:
            address = ipaddress.ip_address(match.group(1))
        except ValueError:
            continue
        if address in cgnat:
            return str(address)
    return None


def _ports_in_use() -> list[int]:
    """TCP ports something listens on, from /proc/net/tcp and tcp6."""
    ports: set[int] = set()
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(name).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) > 3 and fields[3] == "0A":  # LISTEN
                ports.add(int(fields[1].rsplit(":", 1)[1], 16))
    return sorted(ports)


# Installed is not working: a distro can refuse either its user namespace (Ubuntu 24.04's AppArmor).
SANDBOX_PROBES = (
    ("the sandbox (bwrap)", ["bwrap", "--ro-bind", "/", "/", "--unshare-net", "--unshare-pid",
                             "--die-with-parent", "true"]),
    ("the network helper (pasta)", ["pasta", "--quiet", "--foreground", "--config-net", "--", "true"]),
)
PROBE_TIMEOUT_S = 30


def _sandbox_problems() -> list[str]:
    """One line per installed sandbox piece that cannot run `true`: what failed and its last word."""
    problems = []
    for what, argv in SANDBOX_PROBES:
        if shutil.which(argv[0]) is None:
            continue  # reported as missing on its own
        try:
            p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE, timeout=PROBE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            problems.append(f"{what} timed out after {PROBE_TIMEOUT_S} s")
            continue
        except OSError as exc:
            problems.append(f"{what} failed: {exc}")
            continue
        if p.returncode != 0:
            lines = p.stderr.decode(errors="replace").strip().splitlines()
            problems.append(f"{what} failed: {(lines[-1] if lines else f'exit {p.returncode}')[:300]}")
    return problems


def do_info() -> dict:
    user = pwd.getpwuid(os.getuid()).pw_name
    home = home_dir()
    return {
        "helper": HELPER_VERSION,
        "distro": _distro(),
        "python": platform.python_version(),
        "bwrap": shutil.which("bwrap") is not None,
        "passt": shutil.which("passt") is not None,
        "linger": Path("/var/lib/systemd/linger", user).exists(),
        "disk_free_mb": shutil.disk_usage(home).free // (1024 * 1024),
        "tailnet_ip": _tailnet_ip(),
        "ports_in_use": _ports_in_use(),
        "sandbox_problems": _sandbox_problems(),
    }


# ---------------------------------------------------------------------------------------- install

def _check_members(tar: tarfile.TarFile) -> list[tarfile.TarInfo]:
    """Every member, or Refused naming the first that is a link, a device, absolute, climbs with
    `..`, or lies outside teamai-package/. Checked before anything is written."""
    members = tar.getmembers()
    for m in members:
        path = PurePosixPath(m.name)
        if (m.name.startswith("/") or path.is_absolute() or ".." in path.parts
                or not (m.isfile() or m.isdir())
                or path.parts[:1] != (TOP,)):
            raise Refused(f"the archive is refused: member {m.name!r} is not allowed")
    if sum(m.size for m in members) > UNPACKED_CAP:
        raise Refused("the archive is refused: it unpacks to more than 1 GB")
    if not any(PurePosixPath(m.name) == PurePosixPath(TOP, "teamai-package.service") and m.isfile()
               for m in members):
        raise Refused("the archive is refused: it has no teamai-package/teamai-package.service")
    return members


def do_install(slug: str, n: int) -> dict:
    data = read_stdin(ARCHIVE_CAP, "archive")
    import io

    try:
        tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
        members = _check_members(tar)
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise Refused(f"the archive is not a tar.gz: {exc}") from None
    root = pkg_dir(slug)
    root.mkdir(parents=True, exist_ok=True)
    with Lock(slug):
        if read_version(root / "current") == n:
            raise Refused(f"v{n} is the current version and cannot be installed over")
        target, venv = root / f"v{n}", root / f"venv-v{n}"
        staging = Path(tempfile.mkdtemp(dir=root, prefix=f".v{n}."))
        try:
            with tar:
                tar.extractall(staging, members=members, filter="data")
            for old in (target, venv):
                if old.exists():
                    shutil.rmtree(old)
            os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        try:
            _make_venv(venv, target / TOP / "engine" / "requirements.txt")
        except BaseException:
            shutil.rmtree(venv, ignore_errors=True)
            shutil.rmtree(target, ignore_errors=True)
            raise
    return {"installed": n}


def _make_venv(venv: Path, requirements: Path) -> None:
    no_pip = os.environ.get("TEAMAI_DEPLOY_NO_PIP") == "1"
    _step([sys.executable, "-m", "venv", *(["--without-pip"] if no_pip else []), str(venv)],
          "making the venv", 600)
    if no_pip:
        return
    if not requirements.is_file():
        raise Refused("the archive has no engine/requirements.txt")
    _step([str(venv / "bin" / "python"), "-m", "pip", "install", "--disable-pip-version-check",
           "--no-input", "-r", str(requirements)], "pip install", 1800)


def _step(argv: list[str], what: str, timeout: int) -> None:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Refused(f"{what} timed out after {timeout} s") from None
    if p.returncode != 0:
        tail = "\n".join((p.stderr or p.stdout).strip().splitlines()[-10:])
        raise Refused(f"{what} failed: {tail[-2000:]}")


# --------------------------------------------------------------------------------------- settings

def _str_map(value, what: str) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                              for k, v in value.items()):
        raise Refused(f"{what} must be an object of names to strings")
    return value


def _json_object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except ValueError:
        raise Refused(f"{path.name} on the host is not valid JSON") from None
    return value if isinstance(value, dict) else {}


def do_settings(slug: str) -> dict:
    root = installed(slug)
    raw = read_stdin(SETTINGS_CAP, "settings")
    try:
        body = json.loads(raw)
    except ValueError:
        raise Refused("the settings are not valid JSON") from None
    if not isinstance(body, dict) or not set(body) <= SETTINGS_KEYS:
        raise Refused("the settings must be an object of " + ", ".join(sorted(SETTINGS_KEYS)))
    if "settings" in body and not isinstance(body["settings"], dict):
        raise Refused("settings must be an object")
    secrets = _str_map(body.get("secrets", {}), "secrets")
    hooks = _str_map(body.get("hook_secrets", {}), "hook_secrets")
    keys = _str_map(body.get("provider_keys", {}), "provider_keys")
    for provider in keys:
        _shape(PROVIDER, provider)
    destinations = body.get("destinations")
    if destinations is not None and not (
            isinstance(destinations, dict)
            and all(isinstance(k, str) and isinstance(v, dict) for k, v in destinations.items())):
        raise Refused("destinations must be an object of names to {url, secret}")

    home = root / "home"
    secrets_dir = home / "secrets"
    keys_dir = secrets_dir / "provider-keys"
    written: list[str] = []
    with Lock(slug):
        (home / "data").mkdir(parents=True, exist_ok=True)
        for folder in (secrets_dir, keys_dir):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(folder, 0o700)
        if "settings" in body:  # the whole file: settings are never secret, TeamAI sends them all
            write_file(home / "settings.json", json.dumps(body["settings"], indent=2).encode())
            written.append("settings.json")
        for name, given in (("secrets.json", secrets), ("hook-secrets.json", hooks)):
            if given:  # merged: a name not sent keeps its current value
                merged = {**_json_object(secrets_dir / name), **given}
                write_file(secrets_dir / name, json.dumps(merged, indent=2).encode(), 0o600)
                written.append(f"secrets/{name}")
        if destinations is not None:  # the whole set: a destination not sent is gone
            write_file(secrets_dir / "destinations.json", json.dumps(destinations, indent=2).encode(),
                       0o600)
            written.append("secrets/destinations.json")
        for provider, key in keys.items():
            write_file(keys_dir / provider, key.encode(), 0o600)
            written.append(f"secrets/provider-keys/{provider}")
    return {"written": written}


# ----------------------------------------------------------------------------- switch and service

def _fill_unit(template: str, python: Path, archive: Path, home: Path) -> str:
    values = {"{python}": str(python), "{archive}": str(archive), "{home}": str(home)}
    for v in values.values():
        if any(c in v for c in "\n\r") or " " in v:
            raise Refused("a unit path must be one line with no spaces")
    for placeholder, value in values.items():
        template = template.replace(placeholder, value)
    return template


def _switch(slug: str, n: int) -> dict:
    root = installed(slug)
    archive, venv = root / f"v{n}" / TOP, root / f"venv-v{n}"
    template_path = archive / "teamai-package.service"
    if not template_path.is_file() or not (venv / "bin" / "python").exists():
        raise Refused(f"v{n} is not installed")
    unit = _fill_unit(template_path.read_text(), venv / "bin" / "python", archive, root / "home")
    old = read_version(root / "current")
    (root / "home" / "data").mkdir(parents=True, exist_ok=True)
    write_file(unit_path(slug), unit.encode())
    write_file(root / "current", f"{n}\n".encode())
    if old is not None and old != n:
        write_file(root / "previous", f"{old}\n".encode())
    systemctl("daemon-reload")
    systemctl("enable", unit_name(slug))
    systemctl("restart", unit_name(slug))
    return {"current": n, "previous": old if old != n else read_version(root / "previous")}


def do_switch(slug: str, n: int) -> dict:
    installed(slug)
    with Lock(slug):
        return _switch(slug, n)


def do_rollback(slug: str) -> dict:
    root = installed(slug)
    with Lock(slug):
        previous = read_version(root / "previous")
        if previous is None:
            raise Refused("there is no previous version to roll back to")
        return _switch(slug, previous)


def _active(slug: str) -> bool:
    return systemctl("is-active", unit_name(slug), check=False).returncode == 0


def do_service(verb: str, slug: str) -> dict:
    root = installed(slug)
    if verb != "status":
        with Lock(slug):
            systemctl(verb, unit_name(slug))
    return {"active": _active(slug), "current": read_version(root / "current")}


def do_prune(slug: str, n: int) -> dict:
    root = installed(slug)
    with Lock(slug):
        if read_version(root / "current") != n:
            raise Refused(f"v{n} is not the current version; prune keeps only the current one")
        removed: set[int] = set()
        for child in root.iterdir():
            m = re.fullmatch(r"(?:venv-)?v([1-9][0-9]{0,8})", child.name, re.ASCII)
            if m and int(m.group(1)) != n:
                shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
                removed.add(int(m.group(1)))
        if read_version(root / "previous") in removed:
            (root / "previous").unlink()
    return {"kept": n, "removed": sorted(removed)}


def do_remove(slug: str) -> dict:
    root = pkg_dir(slug)
    root.parent.mkdir(parents=True, exist_ok=True)
    with Lock(slug):
        unit = unit_path(slug)
        if unit.exists():
            systemctl("stop", unit_name(slug), check=False)
            systemctl("disable", unit_name(slug), check=False)
            unit.unlink()
            systemctl("daemon-reload", check=False)
        data_bytes = tree_bytes(root / "home" / "data") if root.is_dir() else 0
        if root.is_dir():
            shutil.rmtree(root)
    return {"removed": True, "data_bytes": data_bytes}


def do_size(slug: str) -> dict:
    root = installed(slug)
    return {"data_bytes": tree_bytes(root / "home" / "data")}


# -------------------------------------------------------------------------------- runs, run, logs

def _command_timeout() -> int:
    hook = os.environ.get("TEAMAI_DEPLOY_TIMEOUT_S", "")  # a test hook, see the module docstring
    return int(hook) if VERSION.fullmatch(hook) else COMMAND_TIMEOUT_S


def _capped(argv: list[str], cwd: Path | None, env: dict[str, str], what: str,
            cut: bool = True) -> tuple[int, bytes, str]:
    """Run `argv`; its stdout up to OUTPUT_CAP (cut at the last full line), its last stderr line.
    With `cut=False` an output over the cap is Refused("output too large") instead. The whole
    command, reading included, has a deadline: past it the child is killed and Refused
    ("<what> timed out after <n> s")."""
    timeout = _command_timeout()
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=err)
        chunks: list[bytes] = []
        size = 0
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(p.stdout, selectors.EVENT_READ)
                while size <= OUTPUT_CAP:
                    left = deadline - time.monotonic()
                    if left <= 0 or not sel.select(left):
                        raise Refused(f"{what} timed out after {timeout} s")
                    chunk = os.read(p.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
            out = b"".join(chunks)
            if size > OUTPUT_CAP:
                if not cut:
                    raise Refused("output too large")
                out = out[:OUTPUT_CAP]
                out = out[: out.rfind(b"\n") + 1]
                p.kill()
                p.wait()
                code = 0  # we stopped it: what it gave so far is the answer
            else:
                code = None
            try:
                if code is None:
                    code = p.wait(timeout=max(deadline - time.monotonic(), 0.1))
            except subprocess.TimeoutExpired:
                raise Refused(f"{what} timed out after {timeout} s") from None
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            p.stdout.close()
        err.seek(0)
        lines = err.read(65536).decode(errors="replace").strip().splitlines()
    return code, out, (lines[-1] if lines else f"exit {code}")


def do_package_command(slug: str, args: list[str]) -> dict:
    """`runs` -> {"runs": <the package's runs --json list>}; `run` -> {"events": [one object per
    JSON line]}. Over OUTPUT_CAP of package output is Refused("output too large")."""
    root = installed(slug)
    n = read_version(root / "current")
    if n is None:
        raise Refused(f"{slug} has not been switched to a version yet")
    python = root / f"venv-v{n}" / "bin" / "python"
    env = {"HOME": str(home_dir()), "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}
    code, out, last = _capped([str(python), "-m", "app.package", args[0], "--home",
                               str(root / "home"), *args[1:]], root / f"v{n}" / TOP / "engine", env,
                              args[0], cut=False)
    if code != 0:
        raise Refused(last[:2000])
    try:
        if args[0] == "runs":
            rows = json.loads(out)
            if not isinstance(rows, list):
                raise ValueError
            return {"runs": rows}
        return {"events": [json.loads(line) for line in out.splitlines() if line.strip()]}
    except ValueError:
        raise Refused(f"the package's {args[0]} answered something that is not JSON") from None


def do_logs(slug: str) -> dict:
    code, out, last = _capped(["journalctl", "--user", "-u", unit_name(slug), "-n", str(LOG_LINES),
                               "--no-pager", "-o", "short-iso"], None, user_env(), "journalctl")
    if code != 0:
        raise Refused(f"journalctl failed: {last}")
    return {"lines": out.decode(errors="replace").splitlines()[-LOG_LINES:]}


# ------------------------------------------------------------------------------------------- main

def dispatch(words: list[str]) -> dict:
    verb, args = words[0], words[1:]
    if verb == "info":
        return do_info()
    slug = args[0]
    if verb == "install":
        return do_install(slug, int(args[1]))
    if verb == "settings":
        return do_settings(slug)
    if verb == "switch":
        return do_switch(slug, int(args[1]))
    if verb == "rollback":
        return do_rollback(slug)
    if verb in ("start", "stop", "restart", "status"):
        return do_service(verb, slug)
    if verb == "prune":
        return do_prune(slug, int(args[1]))
    if verb == "remove":
        return do_remove(slug)
    if verb == "size":
        return do_size(slug)
    if verb == "runs":
        return do_package_command(slug, ["runs", "--json"])
    if verb == "run":
        return do_package_command(slug, ["run", args[1]])
    if verb == "logs":
        return do_logs(slug)
    raise Refused("refused")  # parse() already refused anything else


def main(argv: list[str] | None = None) -> int:
    try:
        result = dispatch(parse(sys.argv[1:] if argv is None else argv, dict(os.environ)))
    except Refused as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    except Exception as exc:  # an answer, never a traceback, for TeamAI to show
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
