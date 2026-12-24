"""SystemdSandbox: each run is a transient systemd user service in one shared slice, wrapping bwrap."""
from __future__ import annotations

import asyncio
import ctypes
import errno
import fcntl
import ipaddress
import json
import logging
import os
import math
import re
import secrets
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from app.nolinks import FOLDER, Folder, PathChanged, open_unlinked, real_path

from .command import DNS_FORWARD, MAX_MOUNTS, build_command, lay_out
from .core import Limits, Mount, SandboxUnavailable, env_interpreter_problem, mb_text
from .paths import open_mount

if TYPE_CHECKING:
    from app.config import Settings

log = logging.getLogger(__name__)

CGROUP = Path("/sys/fs/cgroup")
POLL_S = 0.25
UNSET = 2**64 - 1  # how systemctl show prints a counter it does not have
START_POLL_S = 0.01  # until the run's cgroup exists
IN_MODIFY = 0x2
IN_NONBLOCK = 0o4000
IN_CLOEXEC = 0o2000000
# A unit's own timeout is the caller's job; this only catches a run whose backend went away.
RUNTIME_SLACK_S = 60
OLD_BWRAP = ("this bubblewrap cannot be given folders safely: install your system's updates for it "
             "(it needs --bind-fd: version 0.10, or a security update of an older one)")
NO_PASTA = "no network helper (install passt)"
NO_BUS = ("your account has no D-Bus: install the package dbus-user-session, run `systemctl --user daemon-reload` "
          "and `systemctl --user start dbus.socket`, then `systemctl --user restart teamai`")
# The first with a name server that is not on the loopback. The second has the servers behind systemd-resolved.
RESOLV_CONFS = [Path("/etc/resolv.conf"), Path("/run/systemd/resolve/resolv.conf")]
PASTA_FINDS_NO_DNS = "Couldn't get any nameserver address"
NAME = "pypi.org"  # any name on the internet; library installs need this one
LOOK_UP = ["env", "RES_OPTIONS=timeout:3 attempts:1", "getent", "ahosts", NAME]
NAMES_FAIL = "no-names"
NO_ROUTE = "no-ipv4-route"
# What the network check runs in the sandbox.
LOOK_UP_IN_SANDBOX = ["sh", "-c", f'"$@" >/dev/null 2>&1 || {{ echo {NAMES_FAIL}; '
                      f"grep -Eq '^[^*[:space:]]+[[:space:]]+00000000[[:space:]]' /proc/net/route || echo {NO_ROUTE}; }}",
                      "sh", *LOOK_UP]
CHECK_AGAIN_S = 60  # a network that failed its check is looked at again when a run or the canvas asks, at most this often
HAND_OVER_PREFIX = "teamai-mounts-"
HAND_OVER = re.compile(HAND_OVER_PREFIX + r"[a-z0-9_]{8}")  # as tempfile names them
NEW_S = 60  # a hand-over folder younger than this may not be locked yet


async def _run(*cmd: str, timeout: float = 30) -> tuple[int, str, str]:
    """Run a helper command; a missing binary or a hang reads as a failure. It ends with a cancel of the caller too."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as e:
        return 127, "", str(e)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException as e:
        # Kills it and closes our ends of its pipes. wait() waits for those too, and what it started may hold them.
        proc._transport.close()
        await proc.wait()
        if not isinstance(e, asyncio.TimeoutError):
            raise
        return -1, "", f"{cmd[0]} timed out"
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def _last_line(text: str) -> str:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else "no output"


def _sweep_hand_overs() -> None:
    """Remove the folders that a backend which was killed left in the user's runtime folder. A backend at work, this
    one or another, holds the lock on each of its own; between making a folder and locking it there is a moment, so a
    new folder is left alone."""
    try:
        runtime = Folder(f"/run/user/{os.getuid()}")
    except OSError:
        return
    with runtime:
        for name in runtime.names():
            if not HAND_OVER.fullmatch(name):
                continue
            try:
                with runtime.sub(name) as folder:
                    fd = open_unlinked(".", FOLDER, within=folder.fd)
                try:
                    st = os.fstat(fd)
                    if st.st_uid != os.getuid() or time.time() - st.st_mtime < NEW_S:
                        continue
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    runtime.drop_tree(name)
                finally:
                    os.close(fd)
            except OSError:  # locked, so in use; or gone meanwhile
                pass


class _HandOver:
    """The folders of a run's mounts, opened here and handed to the run's FETCH_SCRIPT, once, by a socket in the user's
    runtime folder (no node may be given a folder there).

    Callers give the real path they checked: a link there now was put later, perhaps by a run that may write in a
    folder above."""

    def __init__(self, mounts: list[Mount]):
        self.held: list[int] = []
        self.folder: str | None = None
        self.lock = -1  # on the folder, for as long as it is in use: see _sweep_hand_overs
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_NONBLOCK)
        try:
            for m in mounts:
                try:
                    self.held.append(os.dup(m.folder.fd) if m.folder else open_mount(m.host))
                except OSError as e:
                    why = "there is a link on the way to it" if e.errno == errno.ELOOP else e.strerror
                    raise SandboxUnavailable(f"{m.host} cannot be given to the run: {why}") from None
            try:
                self.folder = tempfile.mkdtemp(prefix=HAND_OVER_PREFIX, dir=f"/run/user/{os.getuid()}")
                self.lock = os.open(self.folder, FOLDER)
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.path = f"{self.folder}/s"
                self.socket.bind(self.path)
                self.socket.listen(1)
            except OSError as e:
                raise SandboxUnavailable(f"the run's folders cannot be handed over: {e.strerror}") from None
        except BaseException:
            self._clean()
            raise
        self._task = asyncio.ensure_future(self._serve())
        self._task.add_done_callback(self._ended)

    async def _serve(self) -> None:
        conn, _ = await asyncio.get_running_loop().sock_accept(self.socket)
        with conn:
            socket.send_fds(conn, [b"."], self.held)

    def _ended(self, task: asyncio.Task) -> None:
        self._clean()
        if not task.cancelled() and task.exception() is not None:
            log.warning("a sandboxed run did not get its folders: %s", task.exception())

    def _clean(self) -> None:
        self.socket.close()
        while self.held:
            os.close(self.held.pop())
        if self.folder is not None:
            shutil.rmtree(self.folder, ignore_errors=True)
        if self.lock >= 0:
            os.close(self.lock)
            self.lock = -1

    def close(self) -> None:
        self._task.cancel()


def _memory_mb(value: str) -> int:
    """'12G' -> 12288, '256M' -> 256 (the setting is validated as digits and M or G)."""
    return int(value[:-1]) * (1024 if value.endswith("G") else 1)


def _counts(path: Path) -> dict[str, int]:
    try:
        return {k: int(v) for k, v in (ln.split() for ln in path.read_text().splitlines())}
    except (OSError, ValueError):
        return {}


def _sbin(name: str) -> str | None:
    """A system tool that may sit outside a user's PATH."""
    return shutil.which(name) or next((p for p in (f"/usr/sbin/{name}", f"/sbin/{name}") if Path(p).exists()), None)


def nameserver() -> str | None:
    """This machine's IPv4 name server, read now (it changes with the network)."""
    for file in RESOLV_CONFS:
        try:
            lines = file.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for words in (line.split("#", 1)[0].split() for line in lines):
            try:
                if len(words) == 2 and words[0] == "nameserver":
                    address = ipaddress.IPv4Address(words[1])
                    if not address.is_loopback and not address.is_unspecified:
                        return str(address)
            except ValueError:
                pass
    return None


def host_addresses(text: str) -> list[str]:
    """The non-loopback addresses in `ip -j addr` output, IPv4 and IPv6; ValueError if it is not that."""
    found = []
    for iface in json.loads(text):
        for info in iface.get("addr_info", []):
            addr = ipaddress.ip_address(info["local"])
            if not addr.is_loopback and str(addr) not in found:
                found.append(str(addr))
    return found


class _Inotify:
    """Calls back when any of the files is modified (cgroup event files signal each count change)."""

    _libc = None

    def __init__(self, paths: list[Path], callback):
        if _Inotify._libc is None:
            _Inotify._libc = ctypes.CDLL(None, use_errno=True)
        self.fd = _Inotify._libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1 failed")
        for p in paths:
            _Inotify._libc.inotify_add_watch(self.fd, os.fsencode(p), IN_MODIFY)
        self.callback = callback
        asyncio.get_running_loop().add_reader(self.fd, self._ready)

    def _ready(self) -> None:
        try:
            os.read(self.fd, 4096)
        except BlockingIOError:
            return
        self.callback()

    def close(self) -> None:
        asyncio.get_running_loop().remove_reader(self.fd)
        os.close(self.fd)


class SystemdSandbox:
    available = True
    reason = None

    def __init__(self, settings: Settings):
        self.slice = settings.sandbox_slice
        self.prefix = settings.sandbox_unit_prefix
        self.memory_max = settings.sandbox_memory_max
        self.memory_max_mb = _memory_mb(settings.sandbox_memory_max)
        self.tasks_max = settings.sandbox_tasks_max
        self.resolv_conf = settings.data_dir / "sandbox" / "resolv.conf"
        self.slice_cgroup: Path | None = None
        self.ip = _sbin("ip")
        self.nft = _sbin("nft")
        self.network = False
        self.network_reason: str = NO_PASTA
        self.pasta_finds_dns = True
        self._network_checked = time.monotonic()
        self._network_lock = asyncio.Lock()
        self._again: asyncio.Task | None = None  # see look_again
        self._binds_open_folders = False  # looked at when the first run with mounts starts
        self._python_paths: dict[str, list[Path]] = {}
        # The only interpreter ever run on the host: the backend's own (library envs are made from it).
        self.base_python = os.path.realpath(sys.executable)

    @classmethod
    async def start(cls, settings: Settings) -> SystemdSandbox:
        """Run the start checks; the first one that fails raises SandboxUnavailable with its reason."""
        sb = cls(settings)
        if shutil.which("bwrap") is None:
            raise SandboxUnavailable("bubblewrap not installed")
        if shutil.which("systemd-run") is None:
            raise SandboxUnavailable("systemd-run not found")
        rc, _, err = await _run(
            "systemd-run", "--user", "--pipe", "--wait", "--quiet", "--collect",
            f"--unit={sb._unit_name()}", f"--slice={sb.slice}",
            "bwrap", "--ro-bind", "/", "/", "--unshare-net", "--unshare-pid", "--die-with-parent", "true")
        if rc != 0:
            bus = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "bus"
            raise SandboxUnavailable(f"test sandbox failed: {_last_line(err)}" if bus.exists() else NO_BUS)
        rc, _, err = await _run(
            "systemctl", "--user", "set-property", "--runtime", sb.slice,
            f"MemoryMax={sb.memory_max}", "MemorySwapMax=0", f"TasksMax={sb.tasks_max}")
        if rc != 0:
            raise SandboxUnavailable(f"cannot set the limits of {sb.slice}: {_last_line(err)}")
        rc, out, _ = await _run("systemctl", "--user", "show", "-p", "ControlGroup", "--value", sb.slice)
        if rc == 0 and out.strip():
            sb.slice_cgroup = CGROUP / out.strip().lstrip("/")
        await sb._check_network()
        await sb.sweep()
        await asyncio.to_thread(_sweep_hand_overs)
        return sb

    async def _check_network(self) -> None:
        """Only this check sets `network`: pasta present, and a run through it succeeds and finds a name, unless
        this machine cannot look names up either (then it is offline, which says nothing about the sandbox)."""
        if shutil.which("pasta") is None:
            return
        if self.ip is None:
            self.network_reason = "network helper failed: no ip command to block this machine's addresses"
            return
        if self.nft is None:
            self.network_reason = "network helper failed: no nft command to block the home network"
            return
        try:
            self.resolv_conf.parent.mkdir(parents=True, exist_ok=True)
            self.resolv_conf.write_text(f"nameserver {DNS_FORWARD}\n")
        except OSError as e:
            self.network_reason = f"network helper failed: {e}"
            return
        try:
            blocked = await self.host_addresses()
        except SandboxUnavailable as e:
            self.network_reason = f"network helper failed: {e}"
            return
        rc, out, err = await self._look_up(blocked)
        if rc == 0 and PASTA_FINDS_NO_DNS in err:
            self.pasta_finds_dns = False
            if NAMES_FAIL in out and nameserver():
                rc, out, err = await self._look_up(blocked)
        if rc == 0 and NAMES_FAIL in out and (await _run(*LOOK_UP))[0] == 0:
            rc, out, err = await self._look_up(blocked)  # the network may have come up only now
            if rc == 0 and NAMES_FAIL in out:
                self.network_reason = "names cannot be looked up in the sandbox, although this computer can look them up"
                if NO_ROUTE in out:
                    self.network_reason += (": the sandbox got no IPv4 default route. The network helper (pasta) copies "
                                            "this computer's: look for a line with \"default\" in the output of `ip -4 route`")
                return
        if rc != 0:
            self.network_reason = f"network helper failed: {_last_line(err)}"
            return
        self.network = True

    async def _check_again(self) -> None:
        """The network of this computer may have changed since the last check."""
        async with self._network_lock:
            if not self.network and self._due():
                await self._check_network()
                self._network_checked = time.monotonic()

    def _due(self) -> bool:
        return time.monotonic() - self._network_checked > CHECK_AGAIN_S

    def look_again(self) -> None:
        """Start a check that is due, in the background; the next one who asks for `network` sees what it found."""
        if not self.network and self._due() and (self._again is None or self._again.done()):
            self._again = asyncio.ensure_future(self._check_again())

    async def close(self) -> None:
        if self._again is not None:
            self._again.cancel()
            await asyncio.gather(self._again, return_exceptions=True)

    async def _look_up(self, blocked: list[str]) -> tuple[int, str, str]:
        """Looks up a name in the sandbox. The code is of the sandbox; the output says when the name was not found."""
        unit = self._unit_name()
        cmd = build_command(LOOK_UP_IN_SANDBOX, unit=unit,
                            slice_=self.slice, python_paths=[], limits=Limits(), network=True, mounts=[], env={},
                            resolv_conf=self.resolv_conf, blocked=blocked, ip=self.ip, nft=self.nft,
                            nameserver=self._nameserver(), runtime_max_s=RUNTIME_SLACK_S)
        try:
            rc, out, err = await _run(*cmd)
        except BaseException:  # the end of systemd-run is not the end of its unit
            await asyncio.shield(self._stop_units([f"{unit}.service"]))
            raise
        if rc != 0:
            await self._stop_units([f"{unit}.service"])
        return rc, out, err

    def _nameserver(self) -> str | None:
        return None if self.pasta_finds_dns else nameserver()

    async def host_addresses(self) -> list[str]:
        """This machine's own addresses, read now (they change), for the network block."""
        rc, out, err = await _run(self.ip or "ip", "-j", "addr")
        try:
            if rc != 0:
                raise ValueError(_last_line(err))
            return host_addresses(out)
        except (ValueError, KeyError, TypeError) as e:
            raise SandboxUnavailable(f"cannot read this machine's addresses: {e}") from None

    def _unit_name(self) -> str:
        return f"{self.prefix}{secrets.token_hex(6)}"

    async def python_paths(self, python: str) -> list[Path]:
        """The folders an interpreter needs, bound read-only at their own paths.

        `python` is never run here: an environment's folder is written by sandboxed installs, so its
        bin/python could be any script. It must resolve to the backend's own interpreter (checked on
        every call); that trusted interpreter is the one inspected (once), and a virtualenv's folder
        is found by its pyvenv.cfg, read as a file only."""
        try:
            real = str(real_path(python))
        except PathChanged:
            real = ""
        if real != self.base_python:
            raise SandboxUnavailable(f"{python} is not the backend's interpreter")
        venv = next((f for f in (Path(python).parent, Path(python).parent.parent) if (f / "pyvenv.cfg").is_file()),
                    None)
        if venv is not None and (why := env_interpreter_problem(venv, self.base_python)):
            raise SandboxUnavailable(why)
        if python not in self._python_paths:
            # -S: no site, so no .pth file runs here, unsandboxed.
            rc, out, err = await _run(self.base_python, "-I", "-S", "-c",
                                      "import sys,json;print(json.dumps([sys.prefix, sys.base_prefix]))")
            if rc != 0:
                raise SandboxUnavailable(f"cannot inspect {self.base_python}: {_last_line(err)}")
            found = [Path(p) for p in json.loads(out)] + [Path(self.base_python).parent]
            if venv is not None:  # PEP 405 puts pyvenv.cfg next to bin/
                found.append(venv.absolute())
            paths: list[Path] = []
            for p in sorted(set(found), key=lambda p: len(p.parts)):
                if not any(p.is_relative_to(q) for q in paths):
                    paths.append(p)
            self._python_paths[python] = paths
        return self._python_paths[python]

    def path_inside(self, mount: Mount) -> str:
        return mount.inside

    async def spawn(self, argv: list[str], *, python: str, limits: Limits, network: bool, mounts: list[Mount],
                    timeout_s: float | None, env: dict[str, str] | None = None, lan: bool = False,
                    host_ports: list[int] | None = None, inbound_ports: list[int | tuple[int, int]] | None = None) -> SystemdSpawned:
        if lan and not network:
            raise ValueError("lan needs network")
        if host_ports and not network:
            raise ValueError("host_ports needs network")
        if (network or inbound_ports) and not self.network:
            await self._check_again()
        if (network or inbound_ports) and not self.network:
            raise SandboxUnavailable(self.network_reason)
        if limits.memory_mb > self.memory_max_mb:
            raise SandboxUnavailable(f"memory limit {mb_text(limits.memory_mb)} is above the limit of all "
                                     f"sandboxes together ({mb_text(self.memory_max_mb)})")
        blocked = await self.host_addresses() if network else []
        runtime_max = None if timeout_s is None else math.ceil(timeout_s) + RUNTIME_SLACK_S
        paths = await self.python_paths(python)
        try:
            mounts = lay_out(mounts, paths)
        except ValueError as e:
            raise SandboxUnavailable(str(e)) from None
        if len(mounts) > MAX_MOUNTS:
            raise SandboxUnavailable(f"a run can have {MAX_MOUNTS} folders at most")
        if mounts and not self._binds_open_folders:
            await self._look_at_bwrap()  # it may have been updated since
            if not self._binds_open_folders:
                raise SandboxUnavailable(OLD_BWRAP)
        nameserver = self._nameserver() if network else None
        slice_oom = await self._slice_oom()
        unit = self._unit_name()
        hand_over = _HandOver(mounts) if mounts else None
        try:
            cmd = build_command(argv, unit=unit, slice_=self.slice, python_paths=paths, limits=limits, network=network,
                                mounts=mounts, env=env or {}, resolv_conf=self.resolv_conf,
                                runtime_max_s=runtime_max, blocked=blocked, ip=self.ip,
                                lan=lan, nft=self.nft, host_ports=host_ports, inbound_ports=inbound_ports,
                                nameserver=nameserver, fetch=(self.base_python, hand_over.path) if hand_over else None)
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except BaseException:
            if hand_over:
                hand_over.close()
            raise
        spawned = SystemdSpawned(self, unit, proc, limits, slice_oom)
        if hand_over:
            spawned._exited.add_done_callback(lambda _: hand_over.close())
        return spawned

    async def _look_at_bwrap(self) -> None:
        rc, out, err = await _run("bwrap", "--help")
        self._binds_open_folders = rc == 0 and "--ro-bind-fd " in out + err

    async def _slice_oom(self) -> int | None:
        """How often the slice's own memory limit has triggered the OOM killer so far."""
        rc, out, _ = await _run("systemctl", "--user", "show", "-p", "ControlGroup", "--value", self.slice)
        cg = out.strip()
        if rc != 0 or not cg:
            return None
        return _counts(CGROUP / cg.lstrip("/") / "memory.events.local").get("oom")

    async def _stop_units(self, units: list[str]) -> None:
        if not units:
            return
        await _run("systemctl", "--user", "kill", "--signal=SIGKILL", *units)
        await _run("systemctl", "--user", "stop", *units)
        await _run("systemctl", "--user", "reset-failed", *units)

    async def sweep(self) -> int:
        """Stop and forget every unit with this sandbox's prefix (left by an earlier backend)."""
        rc, out, _ = await _run("systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", "--full",
                                f"{self.prefix}*")
        units = [ln.split()[0] for ln in out.splitlines() if ln.strip()] if rc == 0 else []
        units = [u for u in units if u.startswith(self.prefix)]
        await self._stop_units(units)
        return len(units)


class SystemdSpawned:
    """One run: its systemd-run client process, plus a watch on its cgroup's limit counters."""

    def __init__(self, sandbox: SystemdSandbox, unit: str, proc: asyncio.subprocess.Process, limits: Limits,
                 slice_oom: int | None):
        self.sandbox = sandbox
        self.unit = unit
        self.proc = proc
        self.limits = limits
        self._slice_oom = slice_oom
        self._oom_kills = 0
        self._own_oom = 0
        self._pids_max = 0
        self._stopping: asyncio.Future | None = None
        self._exited = asyncio.ensure_future(proc.wait())
        self._watch = asyncio.ensure_future(self._watch_cgroup())

    async def _watch_cgroup(self) -> None:
        """Read the counters on every change the kernel signals, and every POLL_S besides.

        The cgroup vanishes with the run, so a fork refused just before exit must be read at once.
        """
        cg = self.sandbox.slice_cgroup / f"{self.unit}.service" if self.sandbox.slice_cgroup else None
        watch: _Inotify | bool | None = None
        try:
            while not self._exited.done():
                if cg is None:
                    rc, out, _ = await _run("systemctl", "--user", "show", "-p", "ControlGroup", "--value",
                                            f"{self.unit}.service")
                    if rc == 0 and out.strip():
                        cg = CGROUP / out.strip().lstrip("/")
                if cg is not None and watch is None and cg.exists():
                    try:
                        watch = _Inotify([cg / "pids.events", cg / "memory.events"], lambda: self._read(cg))
                    except OSError:
                        watch = False  # polling alone, then
                if cg is not None:
                    self._read(cg)
                await asyncio.wait({self._exited}, timeout=START_POLL_S if watch is None else POLL_S)
        finally:
            if isinstance(watch, _Inotify):
                watch.close()

    def _read(self, cg: Path) -> None:
        mem = _counts(cg / "memory.events")
        pids = _counts(cg / "pids.events")
        self._oom_kills = max(self._oom_kills, mem.get("oom_kill", 0))
        # The unit's own memory.events counts `oom` only when its own MemoryMax was hit; a kill by the
        # slice's limit counts `oom_kill` here too (on the victim), but `oom` only in the slice.
        self._own_oom = max(self._own_oom, mem.get("oom", 0))
        self._pids_max = max(self._pids_max, pids.get("max", 0))
        if self._oom_kills > 0 and self._stopping is None:
            # OOMPolicy=continue (so no unit ends 'oom-kill' and the desktop stays quiet): the kernel killed one
            # process; the rest of the run goes too, as with OOMPolicy=kill.
            self._stopping = asyncio.ensure_future(self.sandbox._stop_units([f"{self.unit}.service"]))

    async def kill(self) -> None:
        """SIGKILL everything in the unit, then stop it; repeats until the client exits (the unit may be starting)."""
        for _ in range(10):
            await self.sandbox._stop_units([f"{self.unit}.service"])
            try:
                await asyncio.wait_for(asyncio.shield(self._exited), 1)
                break
            except asyncio.TimeoutError:
                continue
        else:
            self.proc.kill()
        await self._watch
        await _run("systemctl", "--user", "reset-failed", f"{self.unit}.service")

    async def outcome(self) -> str | None:
        """The limit the run hit, in the run's error wording, or None."""
        await self._exited
        await self._watch
        if self._stopping is not None:
            await self._stopping
        # The cgroup can vanish before its counters are read; systemd keeps the unit's own kill count.
        rc, out, _ = await _run("systemctl", "--user", "show", "-p", "Result", "-p", "OOMKills", f"{self.unit}.service")
        props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line) if rc == 0 else {}
        await _run("systemctl", "--user", "reset-failed", f"{self.unit}.service")
        oom_kills = int(props["OOMKills"]) if props.get("OOMKills", "").isdigit() else 0
        if oom_kills == UNSET:  # systemd's "not counted" (no kill seen, an unknown unit, or an older systemd)
            oom_kills = 0
        if props.get("Result") == "oom-kill" or oom_kills > 0 or self._oom_kills > 0:
            if await self._slice_full():
                return f"out of memory (all sandboxes together, limit {mb_text(self.sandbox.memory_max_mb)})"
            return f"out of memory (limit {mb_text(self.limits.memory_mb)})"
        if self._pids_max > 0:
            return f"too many processes (limit {self.limits.tasks})"
        return None

    async def _slice_full(self) -> bool:
        """The kill came from the shared slice's limit, not the node's own.

        The unit's own `oom` count, when seen, says its own limit was hit. The unit's cgroup can vanish
        before it is read, so otherwise the slice's local `oom` count (it outlives every run; the
        hierarchical memory.events would also count the unit's own OOM) decides: it rose since spawn.
        """
        if self._own_oom > 0:
            return False
        now = await self.sandbox._slice_oom()
        return self._slice_oom is not None and now is not None and now > self._slice_oom
