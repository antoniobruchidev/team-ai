"""MacSandbox: each run under a Seatbelt profile (sandbox-exec), watched by a thread for its limits.

What macOS cannot do is told in docs/guide/security.md. Whatever cannot be enforced here is refused: there is no
way to run without the profile, the watcher and the guard.
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import os
import resource
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from app.nolinks import name_of, real_path

from . import macnet, macprocs
from .command import _inbound_forwards
from .core import Limits, Mount, NetworkLooks, SandboxUnavailable, mb_text
from .interpreter import InterpreterFolders, last_line
from .localrelay import LocalRelay
from .macprocs import scratch_folders, wipe
from .macprofile import PATH, SANDBOX_EXEC, command, links, profile
from .macwatch import Run, Watcher
from .netproxy import NetProxy
from .paths import open_mount
from .systemd import RUNTIME_SLACK_S, _memory_mb

if TYPE_CHECKING:
    from app.config import Settings

log = logging.getLogger(__name__)

SCRATCH_ROOT = Path("/private/tmp")  # short: a socket's path may have 104 characters on a Mac
EXIT_POLL_S = 0.02
FOLDER_POLL_S = 0.25  # between two looks whether a run's writable Storage folders are still in their place
OPEN_FILES = 4096  # a service of launchd starts with 256, too few for the proxies' connections
SPARE_PROCESSES = 512  # what the owner may start besides, before a long run may start no more
INBOUND_CONNECTIONS = 256
DIRECT = "localhost,127.0.0.1,::1"

# What must fail inside. Every line it prints is something that was open.
SELF_TEST = r"""
import os, socket, sys
canary, port, backend = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
def tried(what, call):
    try:
        call()
    except OSError:
        return
    print("open:", what)
tried("files outside", lambda: open(canary).read())
tried("the folder outside", lambda: os.listdir(os.path.dirname(canary)))
tried("writing outside", lambda: open(canary + ".made", "w"))
tried("this machine's ports", lambda: socket.create_connection(("127.0.0.1", port), 3))
tried("the backend's process", lambda: os.kill(backend, 0))
open("made", "w").close()
print("ready", flush=True)
sys.stdin.readline()
"""
NETWORK_TEST = r"""
import base64, errno, os, socket, sys
port = int(os.environ["HTTPS_PROXY"].rpartition(":")[2])
def ask(more):
    s = socket.create_connection(("127.0.0.1", port), 5)
    s.sendall(b"CONNECT 127.0.0.1:1 HTTP/1.1\r\n" + more + b"\r\n")
    return s.recv(12)
words = os.environ["HTTPS_PROXY"].partition("//")[2].rpartition("@")[0]
answer = ask(b"Proxy-Authorization: Basic " + base64.b64encode(words.encode()) + b"\r\n"), ask(b"")
try:
    socket.create_connection(("192.0.2.1", 443), 3)
    direct = "open"
except OSError as e:
    direct = "closed" if e.errno == errno.EPERM else "open"
print("ok" if answer == (b"HTTP/1.1 403", b"HTTP/1.1 407") and direct == "closed" else "%r, direct %s" % (answer, direct))
"""


# Starts a program with the caller's own values. They come only here: sandbox-exec, which begins outside the sandbox, and
# the shell after it would take some for their own (DYLD_..., Malloc..., a function named ulimit). They come in a file of
# the run, which goes first: other users of the Mac can read a command line.
WITH_VALUES = r"""
import errno, json, os, signal, sys
path, *argv = sys.argv[1:]
with open(path) as f:
    values = json.load(f)
os.unlink(path)
for name in ("SIGPIPE", "SIGXFSZ"):  # Python ignores them, and a program started from it would too
    signal.signal(getattr(signal, name), signal.SIG_DFL)
try:
    try:
        os.execve(argv[0], argv, values)
    except OSError as e:
        if e.errno != errno.ENOEXEC:
            raise
        os.execve("/bin/sh", ["/bin/sh", *argv], values)  # a script without a #! line: a shell's exec does this too
except OSError as e:
    print(f"{argv[0]}: {e.strerror}", file=sys.stderr)
except ValueError as e:
    print(f"{argv[0]}: a variable cannot be given to a program: {e}", file=sys.stderr)
sys.exit(127)
"""


def _keep(scratch: Path, values: dict[str, str]) -> str:
    path = scratch / ".values"
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(values, f)
    return str(path)


def _taken(port: int) -> bool:
    """Something on this Mac has the port already, on the loopback or on every address."""
    for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            try:
                s.connect((address, port))
                return True
            except OSError:
                pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # else a port closed a moment ago counts as taken
        try:
            s.bind(("127.0.0.1", port))
        except OSError as e:
            return e.errno != errno.EACCES
    return False


def moved(held: list[tuple[str, tuple[int, int]]]) -> str | None:
    """The first of a run's folders whose path no longer leads to the folder that was given; `held`: path -> which one."""
    for path, given in held:
        try:
            st = os.stat(path, follow_symlinks=False)
        except OSError:
            return path
        if (st.st_dev, st.st_ino) != given:
            return path
    return None


async def _close(closers: list) -> None:
    for close in closers:
        waiting = close()
        if waiting is not None:
            await waiting


class MacSandbox(NetworkLooks, InterpreterFolders):
    available = True
    reason = None
    # A run has no loopback of its own: relays listen on this Mac's, on ports given to spawn as relay_ports.
    shares_loopback = True
    listen_host = "127.0.0.1"  # where a program must listen for its inbound ports

    def __init__(self, settings: Settings, *, procs=None, scratch_root: Path = SCRATCH_ROOT):
        self.prefix = settings.sandbox_unit_prefix
        self.memory_max_mb = _memory_mb(settings.sandbox_memory_max)
        self.tasks_max = settings.sandbox_tasks_max
        self.data = settings.data_dir / "sandbox"
        self.instance = f"{self.prefix}{secrets.token_hex(4)}-"
        self.scratch_root = scratch_root
        self.network = False
        self.network_reason: str = "not checked"
        self._start_looks()
        self.base_python = str(real_path(sys.executable))
        self._python_paths: dict[str, list[Path]] = {}
        self._procs = procs
        self._guard: subprocess.Popen | None = None
        self._watcher: Watcher | None = None
        self._ports: set[int] = set()  # inbound ports that a run has now

    @staticmethod
    def _mark(name: str) -> str:
        return f"dev.teamai.sandbox.{name}"

    @classmethod
    async def start(cls, settings: Settings) -> MacSandbox:
        """Run the start checks; the first one that fails raises SandboxUnavailable with its reason."""
        if not os.path.exists(SANDBOX_EXEC):
            raise SandboxUnavailable("sandbox-exec not found")
        try:
            sb = cls(settings, procs=macprocs.Procs())
        except (OSError, AttributeError, ValueError) as e:
            raise SandboxUnavailable(f"this macOS does not let TeamAI watch its processes: {e}") from None
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft != resource.RLIM_INFINITY and soft < OPEN_FILES:
            with contextlib.suppress(OSError, ValueError):
                resource.setrlimit(resource.RLIMIT_NOFILE,
                                   (OPEN_FILES if hard == resource.RLIM_INFINITY else min(OPEN_FILES, hard), hard))
        await sb.sweep()
        await sb._self_test()
        await sb._check_network()
        return sb

    def _test_limits(self) -> Limits:
        return Limits(memory_mb=min(Limits().memory_mb, self.memory_max_mb))

    async def _self_test(self) -> None:
        """One run, which must find closed what must be closed, and be seen by the watcher's calls."""
        try:
            self.data.mkdir(parents=True, exist_ok=True)
            canary = self.data / "canary"
            canary.write_text("a sandboxed run must not read this\n")
        except OSError as e:
            raise SandboxUnavailable(f"test sandbox failed: {e}") from None
        listener = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        try:
            spawned = await self.spawn(
                [self.base_python, "-I", "-S", "-c", SELF_TEST, str(canary),
                 str(listener.sockets[0].getsockname()[1]), str(os.getpid())],
                python=self.base_python, limits=self._test_limits(), network=False, mounts=[], timeout_s=60)
            try:
                lines = []
                while line := await asyncio.wait_for(spawned.proc.stdout.readline(), 30):
                    lines.append(line.decode(errors="replace").strip())
                    if lines[-1] == "ready":
                        break
                if not lines or lines[-1] != "ready":
                    err = (await asyncio.wait_for(spawned.proc.stderr.read(), 5)).decode(errors="replace")
                    raise SandboxUnavailable(f"test sandbox failed: {last_line(err)}")
                if lines != ["ready"]:
                    raise SandboxUnavailable(f"test sandbox failed: it does not close {lines[0].removeprefix('open: ')}")
                if not self._procs.belongs(spawned.proc.pid, spawned.run.mark) \
                        or self._procs.belongs(os.getpid(), spawned.run.mark) \
                        or self._procs.usage(spawned.proc.pid) is None:
                    raise SandboxUnavailable("test sandbox failed: its processes cannot be told from others")
            finally:
                await spawned.kill()
        except asyncio.TimeoutError:
            raise SandboxUnavailable("test sandbox failed: no answer") from None
        finally:
            listener.close()

    async def _check_network(self) -> None:
        """Only this check sets `network`: a run reaches its proxy, and nothing directly. Until it has passed, no other
        run gets a network: it is made again while TeamAI works."""
        try:
            spawned = await self._spawn([self.base_python, "-I", "-S", "-c", NETWORK_TEST], python=self.base_python,
                                        limits=self._test_limits(), network=True, mounts=[], timeout_s=60)
            try:
                out, err = await asyncio.wait_for(spawned.proc.communicate(), 30)
            finally:
                await spawned.kill()
            answer = out.decode(errors="replace").strip()
            if answer != "ok":
                raise SandboxUnavailable(answer or last_line(err.decode(errors="replace")))
        except (SandboxUnavailable, asyncio.TimeoutError) as e:
            self.network_reason = f"the network check failed: {e or 'no answer'}"
            return
        self.network = True

    async def host_addresses(self) -> list[str]:
        """This machine's own addresses, read now (they change), for the network block."""
        return await macnet.host_addresses()

    def path_inside(self, mount: Mount) -> str:
        """macOS cannot show a folder at another path: the code sees the host's own, the real path that was checked."""
        return str(mount.host)

    def _start_guard(self) -> None:
        """The process that ends this backend's runs should the backend die; no run starts without it."""
        if self._guard is not None and self._guard.poll() is None:
            return
        try:
            self._guard = subprocess.Popen(
                [self.base_python, "-I", "-S", macprocs.__file__, self._mark(self.instance), str(self.scratch_root),
                 self.instance], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True, env={"PATH": PATH}, cwd="/")
            if self._guard.stdout.readline() != b"ready\n":
                raise OSError("it does not start")
        except OSError as e:
            raise SandboxUnavailable(f"the sandbox's guard failed: {e}") from None

    def _folders(self, mounts: list[Mount]) -> tuple[list[str], list[str], list[tuple[str, tuple[int, int]]]]:
        """The paths to read and to write, and which folder each one is that the caller holds open.

        The profile names paths, not open folders: see MacSpawned._watch_folders for what can happen to them later."""
        reads, writes, held = [], [], []
        for m in mounts:
            try:
                # Callers give the real path they checked. A link there now came later, perhaps from another run
                # that may write in a folder above.
                fd = open_mount(m.host)
                try:
                    path, st = Path(name_of(fd)), os.fstat(fd)
                finally:
                    os.close(fd)
            except OSError as e:
                why = {errno.ENOENT: "does not exist", errno.ELOOP: "leads through a link"}.get(
                    e.errno, f"cannot be opened ({e.strerror})")
                raise SandboxUnavailable(f"{m.host} {why}") from None
            if m.folder is not None:
                opened = os.fstat(m.folder.fd)
                if (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
                    raise SandboxUnavailable(f"another folder was put at {m.host} just now")
                held.append((str(path), (st.st_dev, st.st_ino)))
            if self.scratch_root.is_relative_to(path):
                raise SandboxUnavailable(f"{m.host} holds the scratch folders of every run")
            (writes if m.writable else reads).append(str(path))
        return reads, writes, held

    async def spawn(self, argv: list[str], *, python: str, limits: Limits, network: bool, mounts: list[Mount],
                    timeout_s: float | None, env: dict[str, str] | None = None, lan: bool = False,
                    host_ports: list[int] | None = None, inbound_ports: list[int | tuple[int, int]] | None = None,
                    relay_ports: list[int] | None = None) -> MacSpawned:
        """As Sandbox.spawn, with two differences: a program must listen on 127.0.0.1 (this Mac's own loopback) for
        its inbound ports, and network goes through a proxy named in the usual variables. relay_ports are ports
        of this Mac's loopback where the caller's own relays for this run listen."""
        if lan and not network:
            raise ValueError("lan needs network")
        if host_ports and not network:
            raise ValueError("host_ports needs network")
        if network and not self.network:
            await self._check_again()
        if network and not self.network:
            raise SandboxUnavailable(self.network_reason)
        return await self._spawn(argv, python=python, limits=limits, network=network, mounts=mounts, timeout_s=timeout_s,
                                 env=env, lan=lan, host_ports=host_ports, inbound_ports=inbound_ports,
                                 relay_ports=relay_ports)

    async def _spawn(self, argv: list[str], *, python: str, limits: Limits, network: bool, mounts: list[Mount],
                     timeout_s: float | None, env: dict[str, str] | None = None, lan: bool = False,
                     host_ports: list[int] | None = None, inbound_ports: list[int | tuple[int, int]] | None = None,
                     relay_ports: list[int] | None = None) -> MacSpawned:
        """spawn(), for the network check too, which comes before there is a network."""
        forwards = _inbound_forwards(inbound_ports or [])
        for name, value in (env or {}).items():
            if not name or "=" in name or "\0" in name + value:
                raise SandboxUnavailable(f"no program can be given the variable {name!r}")
        if limits.memory_mb > self.memory_max_mb:
            raise SandboxUnavailable(f"memory limit {mb_text(limits.memory_mb)} is above the limit of all "
                                     f"sandboxes together ({mb_text(self.memory_max_mb)})")
        paths = await self.python_paths(python)
        reads, writes, held = self._folders(mounts)
        inside = sorted({i for _, i in forwards})
        for port in inside:
            if port in self._ports or _taken(port):
                raise SandboxUnavailable(f"port {port} is in use on this Mac: sandboxed programs share its ports, "
                                         "so choose another one")
        await asyncio.to_thread(self._start_guard)
        name = f"{self.instance}{secrets.token_hex(4)}"
        run = Run(self._mark(name), limits, self.scratch_root / name,
                  deadline=None if timeout_s is None else time.monotonic() + timeout_s + RUNTIME_SLACK_S,
                  ports=frozenset(inside))
        closers = []
        ports = set(inside)
        self._ports |= ports
        try:
            os.mkdir(run.scratch, 0o700)  # never one that exists: another user could have made it
            values = {"PATH": PATH, "HOME": str(run.scratch), "TMPDIR": str(run.scratch), "LANG": "en_US.UTF-8",
                      "PYTHONDONTWRITEBYTECODE": "1",
                      # pip would ask the system about certificates, and that service is closed to a run: it
                      # fetches addresses of its own accord, past the proxy. pip's own list does without it.
                      "PIP_USE_DEPRECATED": "legacy-certs"}
            connect = [*(relay_ports or []), *(host_ports or []), *inside]
            if network:
                proxy = NetProxy(lan=lan, host_ports=list(host_ports or []), here=macnet.here)
                closers.append(proxy.close)
                port = await proxy.start()
                connect.append(port)
                values |= {k: proxy.url for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY") for k in (name, name.lower())}
                values |= {"NO_PROXY": DIRECT, "no_proxy": DIRECT, "NODE_USE_ENV_PROXY": "1"}
            for port in inside:
                hold = macnet.PortHold(port, await macnet.here())
                closers.append(hold.release)
            pairs = [(h, i) for h, i in forwards if h != i]
            if pairs:
                relay = LocalRelay([("127.0.0.1", i) for _, i in pairs], log=lambda _m: None,
                                   max_connections=INBOUND_CONNECTIONS)
                closers.append(relay.close)
                await relay.listen([h for h, _ in pairs])
            text, params = profile(marks=[self._mark(self.prefix), self._mark(self.instance), run.mark],
                                   reads=[*(str(real_path(p)) for p in paths), *reads], writes=writes,
                                   scratch=str(run.scratch), seen=sorted({k for p in (python, *paths) for k in links(str(p))}),
                                   connect=sorted(set(connect)), listen=inside)
            if env:
                argv = [self.base_python, "-I", "-S", "-c", WITH_VALUES, _keep(run.scratch, {**values, **env}), *argv]
            proc = await asyncio.create_subprocess_exec(
                *command(argv, text, params, self._process_ceiling(limits)), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=values,
                cwd=run.scratch, start_new_session=True)
        except BaseException as e:
            self._ports -= ports
            await _close(closers)
            wipe(run.scratch)
            if isinstance(e, OSError):
                raise SandboxUnavailable(f"the run did not start: {e}") from None
            raise
        return MacSpawned(self, proc, run, closers, ports, held)

    def _process_ceiling(self, limits: Limits) -> int:
        """The user's processes at which a run can start no more; 0 when the system's own limit comes first."""
        most = len(self._procs.pids()) + limits.tasks + SPARE_PROCESSES
        hard = resource.getrlimit(resource.RLIMIT_NPROC)[1]
        return most if hard == resource.RLIM_INFINITY or most < hard else 0

    def watch(self, run: Run) -> None:
        if self._watcher is None:
            self._watcher = Watcher(self._procs, mark=self._mark(self.instance), memory_max_mb=self.memory_max_mb,
                                    tasks_max=self.tasks_max)
        self._watcher.add(run)

    def unwatch(self, run: Run) -> None:
        if self._watcher is not None:
            self._watcher.remove(run)

    async def sweep(self) -> int:
        """End every run with this sandbox's prefix (left by an earlier backend) and delete its scratch folder."""
        def clean() -> int:
            if not self._procs.kill_all(self._mark(self.prefix), 10):
                log.error("sandboxed runs of an earlier backend do not end")
                return 0
            left = scratch_folders(self.scratch_root, self.prefix)
            for folder in left:
                wipe(folder)
            return len(left)

        return await asyncio.to_thread(clean)


class MacSpawned:
    """One run: its first process, and the end of everything it started once that one is gone."""

    def __init__(self, sandbox: MacSandbox, proc: asyncio.subprocess.Process, run: Run, closers: list, ports: set[int],
                 held: list[tuple[str, tuple[int, int]]]):
        run.pid = proc.pid
        self.sandbox = sandbox
        self.proc = proc
        self.run = run
        self._closers = closers
        self._ports = ports
        sandbox.watch(run)
        self._done = asyncio.ensure_future(self._finish())
        self._folder_watch = asyncio.ensure_future(self._watch_folders(held)) if held else None

    async def _watch_folders(self, held: list[tuple[str, tuple[int, int]]]) -> None:
        """End the run when another folder is at the path of a writable Storage. On Linux a run has the opened folder
        itself; here only another run, one that may write in a folder above, can put one of its own folders there. It
        gains and gives nothing but that folder, yet the size limit is measured on the one that was opened."""
        while self.proc.returncode is None:
            # Not in the watcher's thread: a network disk that does not answer must not stop the other limits.
            if path := await asyncio.to_thread(moved, held):
                if not self.run.ending:
                    self.run.hit = f"the folder {path} was moved or replaced while the run used it"
                await self.kill()
                return
            await asyncio.sleep(FOLDER_POLL_S)

    async def _finish(self) -> None:
        # proc.wait() also waits for the pipes, which a child left behind would hold open: look at returncode.
        while self.proc.returncode is None:
            await asyncio.sleep(EXIT_POLL_S)
        if self._folder_watch is not None:
            self._folder_watch.cancel()
        try:
            for _ in range(3):
                if await asyncio.to_thread(self.sandbox._procs.kill_all, self.run.mark, 10):
                    break
            else:
                log.error("processes of a sandboxed run do not end")
        finally:
            self.sandbox.unwatch(self.run)
            await _close(self._closers)
            self.sandbox._ports -= self._ports
            if not await asyncio.to_thread(wipe, self.run.scratch):
                log.warning("the scratch folder %s could not be deleted", self.run.scratch)

    async def kill(self) -> None:
        """SIGKILL everything of the run and wait until it is gone; safe to call twice."""
        self.run.ending = True  # the watcher goes on killing meanwhile
        if self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()
        await asyncio.shield(self._done)

    async def outcome(self) -> str | None:
        """The limit the run hit, in the run's error wording, or None."""
        await asyncio.shield(self._done)
        return self.run.hit
