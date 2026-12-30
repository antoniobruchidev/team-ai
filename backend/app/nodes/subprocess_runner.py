from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sys
import tempfile
import threading
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from app.nodes.base import NodeError, StorageMount, opened
from app.nolinks import Folder
from app.sandbox import Limits, Mount, SandboxUnavailable, get_sandbox, mb_text, shares_loopback
from app.sandbox.hostproxy import PROXY_PORT, SOCKET_INSIDE, HostProxy
from app.sandbox.localrelay import LocalRelay
from app.services.local import LOCAL_PORT_BASE
from app.store.secrets import mask

# The first part of BOOTSTRAP: a hosts-only run has no network but loopback, and reaches the host proxy's unix
# socket through 127.0.0.1:PROXY_PORT. It never writes anything (stdout carries the runner's protocol); a connection
# that fails is just closed. Its threads are daemons, so they never keep the run alive.
FORWARDER = r'''
import os as _os, socket as _socket, threading as _threading

def _teamai_pipe(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    try:
        dst.shutdown(_socket.SHUT_WR)
    except OSError:
        pass

def _teamai_tunnel(client, path):
    upstream = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    try:
        upstream.connect(path)
    except OSError:
        upstream.close()
        client.close()
        return
    back = _threading.Thread(target=_teamai_pipe, args=(upstream, client), daemon=True)
    back.start()
    _teamai_pipe(client, upstream)
    back.join()
    client.close()
    upstream.close()

def _teamai_forward(path, port):
    """Listen on 127.0.0.1:port (bound before this returns) and pipe each connection to the unix socket at path.
    The port listened on, or None when it cannot be bound."""
    server = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    try:
        server.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", port))
        server.listen(64)
    except OSError:
        server.close()
        return None

    def accept():
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            _threading.Thread(target=_teamai_tunnel, args=(client, path), daemon=True).start()

    _threading.Thread(target=accept, daemon=True).start()
    return server.getsockname()[1]
'''

BOOTSTRAP = FORWARDER + r'''
if _os.environ.get("TEAMAI_PROXY_SOCKET"):
    _teamai_forward(_os.environ["TEAMAI_PROXY_SOCKET"], ''' + str(PROXY_PORT) + r''')
for _teamai_entry in filter(None, _os.environ.get("TEAMAI_LOCAL", "").split(",")):
    _teamai_port, _, _teamai_path = _teamai_entry.partition("=")
    _teamai_forward(_teamai_path, int(_teamai_port))

import io, json, linecache, sys, threading, traceback

class _LogWriter:
    def __init__(self, real):
        self._real = real
        self._buf = ""

    def write(self, s):
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._real.write("LOG " + line + "\n")
            self._real.flush()
        return len(s)

    def flush(self):
        pass

    def finish(self):
        if self._buf:
            self._real.write("LOG " + self._buf + "\n")
            self._real.flush()
            self._buf = ""

payload = json.loads(sys.stdin.readline())  # the first line; replies to POD requests follow it
replies = sys.stdin
sys.stdin = io.StringIO("")  # the node's code never reads TeamAI's replies
outputs = payload["outputs"]
ns = {"inputs": payload["inputs"], "goal": payload.get("goal"), "__name__": "__harness__"}
ns.update(payload.get("extra") or {})
if payload.get("secrets") is not None:
    ns["secrets"] = payload["secrets"]
real = sys.stdout
writer = _LogWriter(real)

def spend(service, quantity):
    """Report use of a paid service this node declares; the run prices it."""
    real.write("SPEND " + json.dumps({"service": service, "quantity": quantity}, default=str) + "\n")
    real.flush()

if payload.get("spend"):
    ns["spend"] = spend

_pod_lock = threading.Lock()
_pod_seq = [0]

def _pod_call(request):
    with _pod_lock:
        _pod_seq[0] += 1
        n = _pod_seq[0]
        real.write("POD " + json.dumps({**request, "n": n}, default=str) + "\n")
        real.flush()
        while True:
            line = replies.readline()
            if not line:
                raise RuntimeError("TeamAI closed the pod channel")
            if not line.startswith("REPLY "):
                continue
            reply = json.loads(line[6:])
            if reply.get("n") == n:
                break
    if not reply.get("ok"):
        raise RuntimeError(reply.get("error") or "pod request failed")
    return reply.get("value")

def start_pod(service, spec):
    """Start the service's RunPod pod and wait until it runs: {"pod_id", "ports", "proxy_url"}.
    TeamAI stops it when this node ends, whatever way it ends."""
    return _pod_call({"op": "start", "service": service, "spec": spec})

def list_pod_templates(service):
    """The RunPod templates the service's key can read, as a list of dicts (id, name, image, ports,
    disk_gb, category, serverless, env_names); start_pod(service, {"template_id": id}) launches one."""
    return _pod_call({"op": "templates", "service": service})

def stop_pod(pod_id):
    """Stop a pod this node started; True once RunPod confirms it is gone."""
    return _pod_call({"op": "stop", "pod_id": pod_id})

if payload.get("pods"):
    ns["start_pod"] = start_pod
    ns["stop_pod"] = stop_pod
    ns["list_pod_templates"] = list_pod_templates
sys.stdout = writer
try:
    # its own file name, with its source in linecache: under '<string>' a traceback would print this runner's line
    linecache.cache["<node code>"] = (len(payload["code"]), None, payload["code"].splitlines(True), "<node code>")
    exec(compile(payload["code"], "<node code>", "exec"), ns)
except BaseException:
    writer.finish()
    sys.stdout = real
    traceback.print_exc()
    sys.exit(1)
writer.finish()
sys.stdout = real
for name in outputs:
    if name not in ns:
        sys.stderr.write("ERROR missing output: " + name + "\n")
        sys.exit(3)
real.write("RESULT " + json.dumps({n: ns.get(n) for n in outputs}, default=str) + "\n")
real.flush()
'''


MAX_LINE = 64 * 1024 * 1024  # one unfinished stdout line may not outgrow this in the backend
STDERR_KEEP = 1024 * 1024  # the tail of stderr is all an error message needs


async def read_tail(stream: asyncio.StreamReader, keep: int = STDERR_KEEP) -> bytes:
    """Drain a stream, holding at most the last `keep` bytes."""
    tail = b""
    while chunk := await stream.read(64 * 1024):
        tail = (tail + chunk)[-keep:]
    return tail


STORAGE_FIRST_CHECK_S = 0.2  # the first time the files under a writable Storage mount are added up
STORAGE_CHECK_S = 1.0  # and how often after that


def cap_text(cap_bytes: int) -> str:
    """A Storage cap as the limit messages print it: '10 MB', '10 GB'."""
    return mb_text(cap_bytes // (1024 * 1024))


async def folder_growth(folder: Folder, sm: StorageMount, base: int, stop: threading.Event | None = None) -> str | None:
    """Why a writable Storage, open as `folder`, is over its cap, or None. `base`: its size at the start."""
    if await asyncio.to_thread(folder.size, stop) - base > sm.cap_bytes:
        return f"storage full (limit {cap_text(sm.cap_bytes)})"
    return None


async def start_size(folder: Folder, sm: StorageMount, stop: threading.Event | None = None) -> int:
    """What growth is counted from: a folder counts only what a run adds to it; a managed one counts everything in it."""
    return await asyncio.to_thread(folder.size, stop) if sm.kind == "folder" else 0


async def _drain(stream: asyncio.StreamReader | None) -> None:
    while stream is not None and await stream.read(64 * 1024):
        pass


PROXY_DIR = os.path.dirname(SOCKET_INSIDE)  # the proxy's folder is mounted here, read-only
PROXY_URL = f"http://127.0.0.1:{PROXY_PORT}"
PROXY_ENV = {"TEAMAI_PROXY_SOCKET": SOCKET_INSIDE, "HTTPS_PROXY": PROXY_URL, "https_proxy": PROXY_URL,
             "HTTP_PROXY": PROXY_URL, "http_proxy": PROXY_URL, "NO_PROXY": ""}


def check_hosts_only(hosts: list[str] | None, network: bool, lan: bool, host_ports: list[int] | None) -> None:
    """A run given hosts has no network of its own: asking for one too is a ValueError."""
    if hosts is not None and (network or lan or host_ports):
        raise ValueError("a run with hosts reaches the internet only through the proxy: "
                         "network, lan and host_ports must be off")


async def _no_addresses() -> list[str]:
    return []


async def _finish(aw: Awaitable[None]) -> None:
    """Await to the end even when cancelled meanwhile; the cancel is raised once it is done."""
    task = asyncio.ensure_future(aw)
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            interrupted = True
    task.result()
    if interrupted:
        raise asyncio.CancelledError


class Wires(NamedTuple):
    """What a run needs to reach the backend's relays: mounts and env, and on a sandbox that shares this machine's
    loopback the ports they listen on."""
    mounts: list[Mount]
    env: dict[str, str]
    ports: list[int]


@contextlib.asynccontextmanager
async def hosts_proxy(hosts: list[str] | None, sandbox: Any, *, log: Callable[[str], None],
                      blocked: Callable[[], Awaitable[list[str]]] | None = None,
                      on_reach: Callable[[list[dict]], None] | None = None):
    """The Wires of a run. With hosts, a HostProxy for them listens in a fresh folder that is
    mounted read-only at PROXY_DIR, and env points the code at the forwarder; with [] or None there is none.
    On a sandbox that shares this machine's loopback it listens there, and env names its port directly.
    on_reach gets proxy.reached() ([] without a proxy) once, before the proxy closes, whatever way the run ends."""
    proxy: HostProxy | None = None
    folder: Path | None = None
    try:
        if hosts:
            if blocked is None:
                found = getattr(sandbox, "host_addresses", None)
                blocked = found if callable(found) else _no_addresses
            proxy = HostProxy(list(hosts), blocked=blocked, log=lambda m: log("proxy: " + m))
            if shares_loopback(sandbox):
                port = await proxy.listen()
                url = f"http://127.0.0.1:{port}"
                yield Wires([], {k: url if v == PROXY_URL else v for k, v in PROXY_ENV.items()
                                 if k != "TEAMAI_PROXY_SOCKET"}, [port])
            else:
                folder = Path(tempfile.mkdtemp(prefix="teamai-proxy-", dir=os.path.realpath(tempfile.gettempdir())))
                await proxy.start(folder)
                yield Wires([Mount(folder, PROXY_DIR, writable=False)], dict(PROXY_ENV), [])
        else:
            yield Wires([], {}, [])
    finally:
        try:
            if on_reach is not None:
                on_reach(proxy.reached() if proxy is not None else [])
        finally:
            try:
                if proxy is not None:
                    await _finish(proxy.close())
            finally:
                if folder is not None:
                    shutil.rmtree(folder, ignore_errors=True)


LOCAL_DIR = "/run/teamai-local"  # the local relay's folder is mounted here, read-only
LOCAL_HOST = "127.0.0.1"  # where the code reaches each local service, on LOCAL_PORT_BASE + its index


# Local services sit on loopback inside the sandbox, where only the forwarders listen: calls to them go direct,
# never to the sites proxy (which would refuse them), in urllib, requests and httpx alike.
LOOPBACK_DIRECT = {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}


@contextlib.asynccontextmanager
async def local_relay(local: dict[str, dict] | None, log: Callable[[str], None], sandbox: Any = None):
    """The Wires of a run. With local services, a LocalRelay to each one's host:port (in sorted id
    order) listens in a fresh folder mounted read-only at LOCAL_DIR, and TEAMAI_LOCAL tells the code's forwarder
    which inside port leads to which socket; with {} or None there is none. On a sandbox that shares this
    machine's loopback the relay listens there, and ports has one for each service in that order."""
    relay: LocalRelay | None = None
    folder: Path | None = None
    try:
        if local:
            ids = sorted(local)
            relay = LocalRelay([(local[i]["host"], int(local[i]["port"])) for i in ids], log=log)
            if shares_loopback(sandbox):
                yield Wires([], dict(LOOPBACK_DIRECT), await relay.listen())
            else:
                folder = Path(tempfile.mkdtemp(prefix="teamai-local-", dir=os.path.realpath(tempfile.gettempdir())))
                socks = await relay.start(folder)
                env = ",".join(f"{LOCAL_PORT_BASE + n}={LOCAL_DIR}/{sock.name}" for n, sock in enumerate(socks))
                yield Wires([Mount(folder, LOCAL_DIR, writable=False)], {"TEAMAI_LOCAL": env, **LOOPBACK_DIRECT}, [])
        else:
            yield Wires([], {}, [])
    finally:
        try:
            if relay is not None:
                await _finish(relay.close())
        finally:
            if folder is not None:
                shutil.rmtree(folder, ignore_errors=True)


def local_namespace(local: dict[str, dict] | None, ports: Sequence[int] = ()) -> dict[str, dict]:
    """What the code sees as local: each service at its inside address (ports: where each one's relay listens on a
    shared loopback), with its settings and key."""
    return {i: {"host": LOCAL_HOST, "port": ports[n] if ports else LOCAL_PORT_BASE + n, "settings": local[i].get("settings") or {},
                "key": local[i].get("key")} for n, i in enumerate(sorted(local or {}))}


async def run_python(
    code: str,
    inputs: dict,
    outputs: list[str],
    timeout_s: float,
    on_log: Callable[[str], None],
    cancelled: Callable[[], bool],
    *,
    goal: dict | None = None,
    python: str = sys.executable,
    extra: dict | None = None,
    secrets: dict[str, str] | None = None,
    limits: Limits = Limits(),
    network: bool = False,
    lan: bool = False,
    host_ports: list[int] | None = None,
    mounts: list[Mount] = [],
    storage: Sequence[StorageMount] = (),
    on_spend: Callable[[str, Any], None] | None = None,
    on_warn: Callable[[str], None] | None = None,
    on_pod: Callable[[dict], Awaitable[Any]] | None = None,
    hosts: list[str] | None = None,
    blocked: Callable[[], Awaitable[list[str]]] | None = None,
    on_reach: Callable[[list[dict]], None] | None = None,
    local: dict[str, dict] | None = None,
) -> dict:
    """hosts: a hosts-only run (even []). It has no network of its own (network, lan and host_ports must be
    off), only loopback; its code reaches those sites' port 443 through a HostProxy, at 127.0.0.1:PROXY_PORT and
    in HTTPS_PROXY. [] means no proxy either: no network at all. None is an ordinary run.
    blocked: the addresses the proxy never tunnels to; the sandbox's host_addresses when not given.
    on_reach: called once with the proxy's reached() ([] without one), before it closes, also when the run fails.
    local: id -> {"host", "port", "settings", "key"} (key the value, or None). The code gets local, each one at
    127.0.0.1:LOCAL_PORT_BASE + its index in sorted id order, reached through a LocalRelay to exactly that
    host:port; every key is masked in what the run reports. It goes with network, hosts or neither.
    The rest is as _run_python says."""
    check_hosts_only(hosts, network, lan, host_ports)
    sandbox = get_sandbox()
    masked = [s["key"] for s in (local or {}).values() if s.get("key") is not None]
    async with hosts_proxy(hosts, sandbox, log=on_warn or on_log, blocked=blocked,
                           on_reach=on_reach) as proxied, \
            local_relay(local, on_warn or on_log, sandbox) as relayed:
        if local:
            extra = {**(extra or {}), "local": local_namespace(local, relayed.ports)}
        with opened(sm for sm in storage if sm.writable) as folders:
            return await _run_python(
                code, inputs, outputs, timeout_s, on_log, cancelled, goal=goal, python=python, extra=extra,
                secrets=secrets, limits=limits, network=network if hosts is None else False, lan=lan,
                host_ports=host_ports, mounts=[*mounts, *proxied.mounts, *relayed.mounts], storage=storage,
                on_spend=on_spend, on_warn=on_warn, on_pod=on_pod, env={**proxied.env, **relayed.env}, sandbox=sandbox,
                masked=masked, relay_ports=[*proxied.ports, *relayed.ports], folders=folders)


async def _run_python(
    code: str,
    inputs: dict,
    outputs: list[str],
    timeout_s: float,
    on_log: Callable[[str], None],
    cancelled: Callable[[], bool],
    *,
    goal: dict | None = None,
    python: str = sys.executable,
    extra: dict | None = None,
    secrets: dict[str, str] | None = None,
    limits: Limits = Limits(),
    network: bool = False,
    lan: bool = False,
    host_ports: list[int] | None = None,
    mounts: list[Mount] = [],
    storage: Sequence[StorageMount] = (),
    on_spend: Callable[[str, Any], None] | None = None,
    on_warn: Callable[[str], None] | None = None,
    on_pod: Callable[[dict], Awaitable[Any]] | None = None,
    env: dict[str, str] | None = None,
    sandbox: Any = None,
    masked: Sequence[str] = (),
    relay_ports: Sequence[int] = (),
    folders: dict[str, Folder],
) -> dict:
    """folders: the writable Storage folders, open, by port.
    storage: wired Storage folders; each port's input becomes the path the code sees, and
    while the code runs a writable one that outgrows its cap kills it.
    on_spend: the code gets spend(service, quantity); each call reaches on_spend as it is made,
    with the service masked and the quantity unchecked. Without it the code has no spend.
    on_warn: where a malformed SPEND or POD line is reported; on_log when not given.
    on_pod: the code gets start_pod(service, spec) and stop_pod(pod_id); each call reaches on_pod
    as {"op": "start", "service", "spec"} or {"op": "stop", "pod_id"}, one at a time in the order
    made. What it returns is the call's value; an exception it raises fails the call in the child
    with its message. Without it the code has no start_pod / stop_pod.
    masked: more values hidden like the secrets' in everything the run reports."""
    hidden = [*(secrets or {}).values(), *masked]

    def scrub(value):
        if isinstance(value, str):
            return mask(value, hidden)
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, dict):
            return {scrub(k): scrub(v) for k, v in value.items()}
        return value

    if sandbox is None:
        sandbox = get_sandbox()
    mounts = list(mounts)
    if storage:
        inputs = dict(inputs)
        for sm in storage:
            mount = Mount(sm.host.for_mount(), sm.inside, sm.writable, folders.get(sm.port))
            mounts.append(mount)
            inputs[sm.port] = sandbox.path_inside(mount)
    watched = [sm for sm in storage if sm.writable]
    stop_scans = threading.Event()  # a scan running in its thread ends at its next folder
    try:
        base = {sm.port: await start_size(folders[sm.port], sm, stop_scans) for sm in watched}
        spawned = await sandbox.spawn(
            [python, "-I", "-c", BOOTSTRAP], python=python, limits=limits, network=network, lan=lan,
            mounts=mounts, timeout_s=timeout_s, **({"host_ports": host_ports} if host_ports else {}),
            **({"env": env} if env else {}), **({"relay_ports": list(relay_ports)} if relay_ports else {}))
    except BaseException as e:
        stop_scans.set()  # cancelled mid-scan: the scan's thread stops too
        if isinstance(e, SandboxUnavailable):
            raise NodeError(f"sandbox unavailable: {e}") from None
        raise
    proc = spawned.proc
    limit_hit: str | None = None
    result: dict | None = None
    pod_requests: asyncio.Queue[dict] = asyncio.Queue()  # answered one at a time, in order
    warn = on_warn or on_log

    async def read_stdout() -> None:
        assert proc.stdout is not None
        pending = bytearray()
        while chunk := await proc.stdout.read(1024 * 1024):  # a RESULT line can be megabytes long
            start = 0
            while (nl := chunk.find(b"\n", start)) >= 0:
                pending += chunk[start:nl]
                handle(bytes(pending))
                pending.clear()
                start = nl + 1
            pending += chunk[start:]
            if len(pending) > MAX_LINE:
                raise ValueError(f"output line longer than {MAX_LINE // (1024 * 1024)} MB")
        if pending:
            handle(bytes(pending))

    def handle(raw: bytes) -> None:
        nonlocal result
        line = raw.decode(errors="replace").rstrip("\n")
        if line.startswith("LOG "):
            on_log(mask(line[4:], hidden))
        elif line.startswith("RESULT "):
            result = scrub(json.loads(line[7:]))
        elif line.startswith("SPEND ") and on_spend is not None:
            try:
                report = json.loads(line[6:])
            except ValueError:
                report = None
            if not isinstance(report, dict) or not isinstance(report.get("service"), str):
                (on_warn or on_log)("spend refused: malformed SPEND line")
                return
            on_spend(mask(report["service"], hidden), report.get("quantity"))  # never a cost
        elif line.startswith("POD "):
            if on_pod is None:
                warn("pod refused: this node starts no pods")
                return
            try:
                request = json.loads(line[4:])
            except ValueError:
                request = None
            if (not isinstance(request, dict) or isinstance(request.get("n"), bool)
                    or not isinstance(request.get("n"), int)):
                warn("pod refused: malformed POD line")
                return
            pod_requests.put_nowait(request)

    async def answer(request: dict) -> dict:
        assert on_pod is not None
        try:
            value = await on_pod(request)
        except Exception as exc:  # noqa: BLE001 - the child gets the message, and raises it
            return {"n": request["n"], "ok": False, "error": mask(str(exc), hidden)}
        return {"n": request["n"], "ok": True, "value": value}

    async def feed_stdin() -> None:
        """The payload as the first line, then one REPLY line per POD request, in request order.
        Only this task writes to stdin; it is cancelled once the child is done."""
        assert proc.stdin is not None
        try:
            payload = json.dumps(
                {"code": code, "inputs": inputs, "outputs": outputs, "goal": goal, "extra": extra,
                 "secrets": secrets, "spend": on_spend is not None, "pods": on_pod is not None}, default=str
            )
            proc.stdin.write(payload.encode() + b"\n")
            await proc.stdin.drain()
            while True:
                reply = await answer(await pod_requests.get())
                proc.stdin.write(("REPLY " + json.dumps(reply, default=str) + "\n").encode())
                await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the child has exited: nobody waits for the reply
        finally:
            proc.stdin.close()

    async def watch_cancel() -> None:
        while not cancelled():
            await asyncio.sleep(0.1)

    async def over_cap(stop: threading.Event) -> str | None:
        for sm in watched:
            if full := await folder_growth(folders[sm.port], sm, base[sm.port], stop):
                return full
        return None

    async def watch_storage() -> str:
        await asyncio.sleep(STORAGE_FIRST_CHECK_S)
        while not (full := await over_cap(stop_scans)):
            await asyncio.sleep(STORAGE_CHECK_S)
        return full

    stdout_task = asyncio.create_task(read_stdout())
    stderr_task = asyncio.create_task(read_tail(proc.stderr))  # type: ignore[union-attr]
    stdin_task = asyncio.create_task(feed_stdin())
    cancel_task = asyncio.create_task(watch_cancel())
    watchers = {cancel_task}
    storage_task = asyncio.create_task(watch_storage()) if watched else None
    if storage_task is not None:
        watchers.add(storage_task)
    # The child is done when its stdout ends and it exits; stdin stays open for replies until then.
    work = asyncio.gather(stdout_task, proc.wait())
    failure: str | None = None
    storage_full: str | None = None
    reader_error: BaseException | None = None
    try:
        done, _ = await asyncio.wait(
            {asyncio.ensure_future(work), *watchers},
            timeout=timeout_s,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if storage_task is not None and storage_task in done:
            err = storage_task.exception()
            failure = storage_full = f"storage check failed: {err!r}" if err else storage_task.result()
        elif cancel_task in done:
            failure = "cancelled"
        elif not done:
            failure = f"timed out after {timeout_s} s"
        elif work.done() and not work.cancelled() and work.exception() is not None:
            reader_error = work.exception()
    finally:
        # Cleanup runs as its own task so a second cancel (e.g. Stop pressed twice)
        # cannot abort it between terminate() and the SIGKILL fallback.
        async def cleanup() -> None:
            nonlocal limit_hit
            for w in watchers:
                w.cancel()
            stop_scans.set()
            if proc.returncode is None or failure:
                await spawned.kill()
            work.cancel()
            await asyncio.gather(work, *watchers, return_exceptions=True)
            # A reader that stopped early leaves its pipe paused, and wait() needs the pipe closed.
            try:
                await asyncio.wait_for(_drain(proc.stdout), 5)
            except asyncio.TimeoutError:
                pass
            await proc.wait()
            if failure != "cancelled":
                limit_hit = await spawned.outcome()  # also resets the unit
            for t in (stdout_task, stdin_task):
                if not t.done():
                    t.cancel()
            await asyncio.gather(stdout_task, stdin_task, return_exceptions=True)
            if work.done() and not work.cancelled():
                work.exception()  # retrieved, so it is never logged as unhandled

        cleanup_task = asyncio.ensure_future(cleanup())
        interrupted = False
        while not cleanup_task.done():
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                interrupted = True
        cleanup_task.result()
        if interrupted:
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)
            raise asyncio.CancelledError
    try:
        stderr = mask((await asyncio.wait_for(stderr_task, timeout=2)).decode(errors="replace").strip(), hidden)
    except asyncio.TimeoutError:
        stderr = ""
    if failure == "cancelled":
        raise NodeError(failure)
    if watched and not (failure or limit_hit or reader_error):
        # Once more after it exits: a run that wrote past its cap between two checks fails too.
        last = threading.Event()
        try:
            storage_full = await over_cap(last)
        finally:
            last.set()  # cancelled mid-scan: its thread stops too
    if storage_full:
        raise NodeError(storage_full)
    if limit_hit:
        raise NodeError(limit_hit)
    if failure:
        raise NodeError(failure)
    if reader_error is not None:
        raise NodeError(f"failed reading process output: {reader_error!r}")
    if proc.returncode != 0:
        if "No space left on device" in stderr:
            raise NodeError(f"scratch space full (limit {mb_text(limits.scratch_mb)})")
        raise NodeError(stderr or f"process exited with code {proc.returncode}")
    if result is None:
        raise NodeError(stderr or "no result produced")
    return result
