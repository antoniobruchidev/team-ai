from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from app.nodes.base import NodeError, StorageMount
from app.sandbox import Limits, Mount, SandboxUnavailable, get_sandbox, mb_text
from app.store.secrets import mask

BOOTSTRAP = r'''
import io, json, sys, threading, traceback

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
    exec(payload["code"], ns)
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


def tree_size(root: Path, stop: threading.Event | None = None) -> int:
    """Bytes in the files under root, never following a symlink; stops early once stop is set."""
    total = 0
    todo = [str(root)]
    while todo and not (stop is not None and stop.is_set()):
        try:
            with os.scandir(todo.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            todo.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


async def _drain(stream: asyncio.StreamReader | None) -> None:
    while stream is not None and await stream.read(64 * 1024):
        pass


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
) -> dict:
    """storage: wired Storage folders; each port's input becomes the path the code sees, and
    while the code runs a writable one that outgrows its cap kills it.
    on_spend: the code gets spend(service, quantity); each call reaches on_spend as it is made,
    with the service masked and the quantity unchecked. Without it the code has no spend.
    on_warn: where a malformed SPEND or POD line is reported; on_log when not given.
    on_pod: the code gets start_pod(service, spec) and stop_pod(pod_id); each call reaches on_pod
    as {"op": "start", "service", "spec"} or {"op": "stop", "pod_id"}, one at a time in the order
    made. What it returns is the call's value; an exception it raises fails the call in the child
    with its message. Without it the code has no start_pod / stop_pod."""
    hidden = list((secrets or {}).values())

    def scrub(value):
        if isinstance(value, str):
            return mask(value, hidden)
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, dict):
            return {scrub(k): scrub(v) for k, v in value.items()}
        return value

    sandbox = get_sandbox()
    mounts = list(mounts)
    if storage:
        inputs = dict(inputs)
        for sm in storage:
            mount = Mount(sm.host, sm.inside, sm.writable)
            mounts.append(mount)
            inputs[sm.port] = sandbox.path_inside(mount)
    watched = [sm for sm in storage if sm.writable]
    stop_scans = threading.Event()  # a scan running in its thread ends at its next folder
    try:
        # A folder counts only what the run adds to it; a managed one counts everything in it.
        start_size = [await asyncio.to_thread(tree_size, sm.host, stop_scans) if sm.kind == "folder" else 0
                      for sm in watched]
        spawned = await sandbox.spawn(
            [python, "-I", "-c", BOOTSTRAP], python=python, limits=limits, network=network, lan=lan,
            mounts=mounts, timeout_s=timeout_s, **({"host_ports": host_ports} if host_ports else {}))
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
        for sm, base in zip(watched, start_size):
            if await asyncio.to_thread(tree_size, sm.host, stop) - base > sm.cap_bytes:
                return f"storage full (limit {cap_text(sm.cap_bytes)})"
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
