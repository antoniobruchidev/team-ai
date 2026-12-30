#!/usr/bin/python3 -I
"""teamai-deploy: the only thing TeamAI can run on a host, as the user `team-ai`.

Installed root-owned (the setup script puts it at /usr/local/lib/teamai/teamai-deploy) and named in
the root-owned /etc/ssh/teamai/authorized_keys as `restrict,command="..."`, so TeamAI's key runs
this and nothing else. The verb TeamAI asked for arrives in SSH_ORIGINAL_COMMAND (locally, through `sudo -u team-ai`,
in argv). It is split with shlex and checked strictly: a fixed set of verbs, each with a fixed
number of arguments of a fixed shape, and never a path from the caller. Anything else is refused.

It prints one JSON object on stdout and exits 0, or prints {"error": "<text>"} and exits 2
(`runs` and `run` wrap the package's own output as {"runs": [...]} and {"events": [...]}).
`folderget` is the one exception: on success its stdout is an uncompressed tar, not JSON; every
refusal still comes before the first tar byte, as {"error": ...} and exit 2.

`folderinfo` and `folderget` are the one place a path comes from the caller (on stdin, never in
the command line). The path is judged by where it really leads (`folder_refusal`), then opened
component by component without following a link, and read only through that open folder: a
link inside it is never followed, and a folder or file swapped after the walk is skipped.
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

import collections
import fcntl
import json
import os
import platform
import pwd
import re
import selectors
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath

HELPER_VERSION = 3  # 3: folderinfo and folderget send a listed folder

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
    "folderinfo": (),  # the folder and its cap arrive on stdin: {"path": str, "cap": int}
    "folderget": (),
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
        if any(c in v for c in "\n\r \t%$\\\"'"):  # the last ones mean something else to systemd
            raise Refused(f"a unit path must be one line with no spaces, quotes, backslashes, % or $: {v!r}")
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


# ---------------------------------------------------------------------------- folderinfo, folderget

FOLDER_REQUEST_CAP = 1024 * 1024
FOLDER_CAP_MAX = 64 * 1024 ** 3
FOLDER_TAR_SLACK = 16 * 1024 * 1024  # what TeamAI accepts over the cap for tar headers (FETCH_SLACK)
FOLDER_MAX_DEPTH = 128  # folders deeper are skipped: one open folder per level while walking
FOLDER_MAX_ENTRIES = 1_000_000
SYSTEM_DIRS = ("/proc", "/sys", "/dev", "/run", "/etc", "/root", "/boot", "/var/lib")
KEY_DIRS = (".ssh", ".gnupg")

_O_LIST = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_O_PASS = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC  # needs no read right; a Mac, which only imports this, has no O_PATH
_O_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC  # a swapped-in fifo never blocks

STREAMED = object()  # dispatch's answer when the verb has written its own stdout


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _homes() -> set[str]:
    """Every name this user's home goes by: Path.home(), home_dir() and the passwd entry. It holds
    every package's home and secrets."""
    homes: set[str] = set()
    for get in (Path.home, home_dir, lambda: pwd.getpwuid(os.getuid()).pw_dir):
        try:
            home = str(get())
        except (KeyError, RuntimeError, OSError):
            continue
        if os.path.isabs(home):
            homes |= {os.path.normpath(home), os.path.realpath(home)}
    return homes


def folder_refusal(path: str) -> str | None:
    """Why `path` may not be sent, judged by where it really leads; None when it may."""
    return judge_folder(path)[0]


def judge_folder(path: str) -> tuple[str | None, str]:
    """(why `path` may not be sent or None, the one realpath that was judged). `path` is resolved
    once: the caller opens exactly that string with open_folder, so a link swapped in after the
    judging makes the open fail instead of leading somewhere unjudged."""
    if not isinstance(path, str) or not os.path.isabs(path):
        return f"{path}: not absolute", ""
    real = os.path.realpath(path)
    return _refusal(path, real), real


def _refusal(path: str, real: str) -> str | None:
    if real == "/":
        return f"{path}: is /"
    for folder in SYSTEM_DIRS:
        for name in {folder, os.path.realpath(folder)}:
            if _under(real, name):
                return f"{path}: {folder} is a system folder"
            if _under(name, real):  # /var holds /var/lib: the walk would send it
                return f"{path}: it holds {folder}, a system folder"
    for home in _homes():
        if _under(real, home):
            return f"{path}: it is in the deploy user's home, which holds every package's secrets"
        if _under(home, real):
            return f"{path}: it holds the deploy user's home, which holds every package's secrets"
    parts = set(PurePosixPath(path).parts) | set(PurePosixPath(real).parts)
    for key in KEY_DIRS:
        if key in parts:
            return f"{path}: it has a {key} folder in its path"
    if not os.path.isdir(real):
        return f"{path}: not a directory"
    return None


def open_folder(path: str) -> int:
    """`path` (absolute, no link in it: a realpath) opened one name at a time from /, never
    following a link: given the very string judge_folder judged, the folder opened is the one
    judged, and a name swapped for a link since then fails the open (ELOOP, ENOTDIR)."""
    parts = [p for p in path.split("/") if p]
    if not path.startswith("/") or not parts or any(p in (".", "..") for p in parts):
        raise Refused(f"{path}: refused")
    fd = os.open("/", _O_PASS)
    try:
        for i, part in enumerate(parts):
            nfd = os.open(part, _O_LIST if i == len(parts) - 1 else _O_PASS, dir_fd=fd)
            os.close(fd)
            fd = nfd
    except OSError as exc:
        os.close(fd)
        raise Refused(f"{path}: cannot be opened ({exc.strerror})") from None
    return fd


# One walked folder or regular file: its names under the root and what the walk saw.
FolderEntry = collections.namedtuple("FolderEntry", "parts is_dir size mtime mode dev ino")


def _tarinfo(entry: FolderEntry) -> tarfile.TarInfo:
    info = tarfile.TarInfo("/".join(entry.parts))
    info.type = tarfile.DIRTYPE if entry.is_dir else tarfile.REGTYPE
    info.size = 0 if entry.is_dir else entry.size
    info.mode = entry.mode
    info.mtime = max(int(entry.mtime), 0)
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def _tar_bytes(entry: FolderEntry) -> int:
    header = len(_tarinfo(entry).tobuf(tarfile.GNU_FORMAT, "utf-8", "surrogateescape"))
    return header + -(-(0 if entry.is_dir else entry.size) // tarfile.BLOCKSIZE) * tarfile.BLOCKSIZE


def _open_file(dir_fd: int, name: str, dev: int, ino: int) -> int | None:
    """The regular file `name`, opened without following a link, or None when it cannot be read
    or is no longer the file (dev, ino) the walk saw."""
    try:
        fd = os.open(name, _O_FILE, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) == (dev, ino):
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


def folder_scan(root_fd: int, cap: int) -> tuple[list[FolderEntry], dict]:
    """The folders and readable regular files under the open folder `root_fd`, depth first in
    name order, and {"files", "bytes", "newest", "skipped"}. Links are never followed; links,
    sockets, devices, fifos, unreadable entries, folders past FOLDER_MAX_DEPTH and folders named
    in KEY_DIRS (with all they hold) are skipped and counted. "newest" is the latest mtime or
    ctime of the root and of every entry seen, folders and skipped ones included, so a rename or a
    same-size replace changes it. Refused as soon as the bytes pass `cap`, or the archive would
    pass cap + FOLDER_TAR_SLACK, or there are more than FOLDER_MAX_ENTRIES entries."""
    entries: list[FolderEntry] = []
    files = total = skipped = 0
    root_st = os.fstat(root_fd)
    newest = max(root_st.st_mtime, root_st.st_ctime)
    archive = 2 * tarfile.BLOCKSIZE + tarfile.RECORDSIZE  # the end blocks and the last record's padding
    room = cap + FOLDER_TAR_SLACK

    def add(entry: FolderEntry) -> None:
        nonlocal archive
        entries.append(entry)
        if len(entries) > FOLDER_MAX_ENTRIES:
            raise Refused(f"the folder has more than {FOLDER_MAX_ENTRIES} files and folders")
        archive += _tar_bytes(entry)
        if archive > room:
            raise Refused(f"the folder's archive would be over {room} bytes: too many files for "
                          f"the cap of {cap}")

    stack = [(root_fd, (), iter(sorted(os.listdir(root_fd))))]
    try:
        while stack:
            dir_fd, parent, names = stack[-1]
            name = next(names, None)
            if name is None:
                stack.pop()
                if dir_fd != root_fd:
                    os.close(dir_fd)
                continue
            parts = parent + (name,)
            try:
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except OSError:
                skipped += 1
                continue
            newest = max(newest, st.st_mtime, st.st_ctime)
            if stat.S_ISDIR(st.st_mode):
                if len(parts) > FOLDER_MAX_DEPTH or name in KEY_DIRS:
                    skipped += 1
                    continue
                try:
                    sub = os.open(name, _O_LIST, dir_fd=dir_fd)
                except OSError:
                    skipped += 1
                    continue
                try:
                    sst = os.fstat(sub)
                    if (sst.st_dev, sst.st_ino) != (st.st_dev, st.st_ino):
                        raise OSError("swapped")
                    children = iter(sorted(os.listdir(sub)))
                except OSError:
                    os.close(sub)
                    skipped += 1
                    continue
                stack.append((sub, parts, children))
                add(FolderEntry(parts, True, 0, st.st_mtime, 0o755, st.st_dev, st.st_ino))
            elif stat.S_ISREG(st.st_mode):
                fd = _open_file(dir_fd, name, st.st_dev, st.st_ino)
                if fd is None:
                    skipped += 1
                    continue
                os.close(fd)
                files += 1
                total += st.st_size
                if total > cap:
                    raise Refused(f"the folder is {total} bytes, over the cap of {cap}")
                add(FolderEntry(parts, False, st.st_size, st.st_mtime,
                                0o755 if st.st_mode & 0o100 else 0o644, st.st_dev, st.st_ino))
            else:  # a link, socket, device or fifo
                skipped += 1
    finally:
        for dir_fd, _parent, _names in stack:
            if dir_fd != root_fd:
                os.close(dir_fd)
    return entries, {"files": files, "bytes": total, "newest": newest, "skipped": skipped}


def folder_walk(root: Path, cap: int) -> tuple[list[Path], dict]:
    """folder_scan of `root` (a path with no link in it), as paths relative to it."""
    fd = open_folder(str(root))
    try:
        entries, info = folder_scan(fd, cap)
    finally:
        os.close(fd)
    return [Path(*e.parts) for e in entries], info


class _Exactly:
    """`size` bytes of an open file: cut if it grew since the walk, zeros if it shrank, so the
    tar header written before the data stays true."""

    def __init__(self, fd: int, size: int) -> None:
        self.fd, self.left = fd, size

    def read(self, n: int = -1) -> bytes:
        n = self.left if n is None or n < 0 else min(n, self.left)
        chunks, got = [], 0
        while got < n:
            chunk = os.read(self.fd, min(n - got, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            got += len(chunk)
        self.left -= n
        return b"".join(chunks) + bytes(n - got)


def write_folder_tar(root_fd: int, entries: list[FolderEntry], out) -> int:
    """An uncompressed tar of `entries` (from folder_scan of `root_fd`) on the binary stream
    `out`; how many were skipped because they changed kind or identity since the walk. Each is
    reached from `root_fd` one name at a time without following a link."""
    skipped = 0
    dirs: list[tuple[tuple[str, ...], int]] = [((), root_fd)]  # the open folders down to the current one
    tar = tarfile.open(fileobj=out, mode="w|", format=tarfile.GNU_FORMAT, encoding="utf-8",
                       errors="surrogateescape")
    try:
        for entry in entries:
            parent, name = entry.parts[:-1], entry.parts[-1]
            while len(dirs[-1][0]) > len(parent) or parent[: len(dirs[-1][0])] != dirs[-1][0]:
                os.close(dirs.pop()[1])
            if dirs[-1][0] != parent:  # its folder was skipped
                skipped += 1
                continue
            dir_fd = dirs[-1][1]
            if entry.is_dir:
                try:
                    fd = os.open(name, _O_PASS, dir_fd=dir_fd)
                except OSError:
                    skipped += 1
                    continue
                try:
                    st = os.fstat(fd)
                    same = (st.st_dev, st.st_ino) == (entry.dev, entry.ino)
                except OSError:
                    same = False
                if not same:
                    os.close(fd)
                    skipped += 1
                    continue
                dirs.append((entry.parts, fd))
                tar.addfile(_tarinfo(entry))
            else:
                fd = _open_file(dir_fd, name, entry.dev, entry.ino)
                if fd is None:
                    skipped += 1
                    continue
                try:
                    tar.addfile(_tarinfo(entry), _Exactly(fd, entry.size))
                finally:
                    os.close(fd)
        tar.close()  # only on success: a cut archive must not end as if it were whole
    finally:
        for _parts, fd in dirs[1:]:
            os.close(fd)
    return skipped


def _folder_request() -> tuple[str, int]:
    raw = read_stdin(FOLDER_REQUEST_CAP, "request")
    try:
        body = json.loads(raw)
    except ValueError:
        raise Refused("the request is not valid JSON") from None
    if not isinstance(body, dict) or set(body) != {"path", "cap"}:
        raise Refused('the request must be {"path": <folder>, "cap": <bytes>}')
    path, cap = body["path"], body["cap"]
    if not isinstance(path, str) or "\0" in path or len(path) > 4096:
        raise Refused("the path must be a folder's absolute path")
    if type(cap) is not int or not 1 <= cap <= FOLDER_CAP_MAX:
        raise Refused(f"the cap must be 1 to {FOLDER_CAP_MAX} bytes")
    return path, cap


def _open_listed() -> tuple[int, int]:
    path, cap = _folder_request()
    refusal, real = judge_folder(path)
    if refusal is not None:
        raise Refused(refusal)
    return open_folder(real), cap  # the judged string itself, never a second resolution


def do_folderinfo() -> dict:
    fd, cap = _open_listed()
    try:
        return folder_scan(fd, cap)[1]
    finally:
        os.close(fd)


def do_folderget() -> object:
    """Every refusal comes from folder_scan, before the first tar byte."""
    fd, cap = _open_listed()
    try:
        entries, _info = folder_scan(fd, cap)
        sys.stdout.flush()
        write_folder_tar(fd, entries, sys.stdout.buffer)
        sys.stdout.buffer.flush()
    finally:
        os.close(fd)
    return STREAMED


# ------------------------------------------------------------------------------------------- main

def dispatch(words: list[str]) -> dict | object:
    verb, args = words[0], words[1:]
    if verb == "info":
        return do_info()
    if verb == "folderinfo":
        return do_folderinfo()
    if verb == "folderget":
        return do_folderget()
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
    if result is STREAMED:  # folderget wrote its archive; a JSON line after it would corrupt it
        return 0
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
