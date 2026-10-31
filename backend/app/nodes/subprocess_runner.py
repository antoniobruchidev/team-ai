from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable

from app.nodes.base import NodeError
from app.sandbox import Limits, Mount, SandboxUnavailable, get_sandbox, mb_text
from app.store.secrets import mask

BOOTSTRAP = r'''
import json, sys, traceback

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

payload = json.loads(sys.stdin.read())
outputs = payload["outputs"]
ns = {"inputs": payload["inputs"], "goal": payload.get("goal"), "__name__": "__harness__"}
ns.update(payload.get("extra") or {})
if payload.get("secrets") is not None:
    ns["secrets"] = payload["secrets"]
real = sys.stdout
writer = _LogWriter(real)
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
    mounts: list[Mount] = [],
) -> dict:
    hidden = list((secrets or {}).values())

    def scrub(value):
        if isinstance(value, str):
            return mask(value, hidden)
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, dict):
            return {scrub(k): scrub(v) for k, v in value.items()}
        return value

    try:
        spawned = await get_sandbox().spawn(
            [python, "-I", "-c", BOOTSTRAP], python=python, limits=limits, network=network, lan=lan,
            mounts=list(mounts), timeout_s=timeout_s)
    except SandboxUnavailable as e:
        raise NodeError(f"sandbox unavailable: {e}") from None
    proc = spawned.proc
    limit_hit: str | None = None
    result: dict | None = None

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

    async def feed_stdin() -> None:
        assert proc.stdin is not None
        try:
            payload = json.dumps(
                {"code": code, "inputs": inputs, "outputs": outputs, "goal": goal,
                 "extra": extra, "secrets": secrets}, default=str
            )
            proc.stdin.write(payload.encode())
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    async def watch_cancel() -> None:
        while not cancelled():
            await asyncio.sleep(0.1)

    stdout_task = asyncio.create_task(read_stdout())
    stderr_task = asyncio.create_task(read_tail(proc.stderr))  # type: ignore[union-attr]
    stdin_task = asyncio.create_task(feed_stdin())
    cancel_task = asyncio.create_task(watch_cancel())
    work = asyncio.gather(stdout_task, stdin_task, proc.wait())
    failure: str | None = None
    reader_error: BaseException | None = None
    try:
        done, _ = await asyncio.wait(
            {asyncio.ensure_future(work), cancel_task},
            timeout=timeout_s,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if cancel_task in done:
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
            cancel_task.cancel()
            if proc.returncode is None or failure:
                await spawned.kill()
            work.cancel()
            await asyncio.gather(work, cancel_task, return_exceptions=True)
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
