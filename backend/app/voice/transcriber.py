import asyncio
import json
import collections
import os
import signal
from pathlib import Path

from app.config import Settings

WORKER = Path(__file__).resolve().with_name("worker.py")


STREAM_LIMIT = 1_000_000  # one reply line may be up to 1 MB
STDERR_LINES = 20


class TranscribeError(Exception):
    pass


class TranscribeTimeout(TranscribeError):
    pass


class Transcriber:
    """Keeps one faster-whisper worker loaded; calls are serialised."""

    def __init__(self, settings: Settings, *, argv: list[str] | None = None):
        self._s = settings
        self._argv = argv
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._tail: collections.deque[str] = collections.deque(maxlen=STDERR_LINES)
        self._drain: asyncio.Task | None = None

    def _command(self) -> list[str]:
        if self._argv is not None:
            return self._argv
        s = self._s
        return [str(s.voice_python), "-I", str(WORKER), "--model", s.voice_model,
                "--device", s.voice_device, "--compute-type", s.voice_compute_type]

    async def _ensure(self) -> asyncio.subprocess.Process:
        if self._proc is None or self._proc.returncode is not None:
            self._proc = await asyncio.create_subprocess_exec(
                *self._command(),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, limit=STREAM_LIMIT, start_new_session=True,
                env={**os.environ, "HF_HUB_OFFLINE": "1"},
            )
            self._tail.clear()
            self._drain = asyncio.create_task(self._drain_stderr(self._proc))
        return self._proc

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        # Read continuously so a chatty worker never blocks on a full pipe.
        try:
            while line := await proc.stderr.readline():
                self._tail.append(line.decode(errors="replace").rstrip())
        except (ValueError, asyncio.LimitOverrunError):
            self._tail.append("(unreadable stderr line)")

    def _stderr_tail(self) -> str:
        return " | ".join(l for l in self._tail if l)[-500:]

    async def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        await proc.wait()
        await self._finish_drain()

    async def _finish_drain(self) -> None:
        drain, self._drain = self._drain, None
        if drain is not None:
            try:
                await asyncio.wait_for(drain, 1.0)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                drain.cancel()

    async def _exchange(self, path: Path) -> str:
        proc = await self._ensure()
        req = {"path": str(path), "expect": self._s.voice_expect_language or None,
               "fallback": self._s.voice_fallback_language or None}
        try:
            proc.stdin.write((json.dumps(req) + "\n").encode())
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the read below sees EOF and reports the exit
        try:
            line = await proc.stdout.readline()
        except ValueError:  # a line over the stream limit
            await self._kill()
            raise TranscribeError("transcriber failed: reply too large") from None
        if not line:
            await proc.wait()
            await self._finish_drain()
            detail = self._stderr_tail() or f"worker exited with {proc.returncode}"
            self._proc = None
            raise TranscribeError(f"transcriber failed: {detail}")
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            msg = None
        if not isinstance(msg, dict):
            await self._kill()
            raise TranscribeError("transcriber failed: malformed reply")
        if "error" in msg:
            first = str(msg["error"]).strip().splitlines()
            raise TranscribeError(f"transcriber failed: {first[0] if first else 'unknown error'}")
        return str(msg.get("text", "")).strip()

    async def transcribe(self, path: Path) -> str:
        async with self._lock:
            fresh = self._proc is None or self._proc.returncode is not None
            limit = self._s.voice_timeout_s + (self._s.voice_load_timeout_s if fresh else 0.0)
            try:
                return await asyncio.wait_for(self._exchange(path), limit)
            except asyncio.TimeoutError:
                await self._kill()
                tail = self._stderr_tail()
                raise TranscribeTimeout(
                    "transcriber timed out" + (f": {tail}" if tail else "")) from None
            except TranscribeError:
                raise
            except BaseException:
                # Cancellation or an unexpected error leaves a reply in flight;
                # a surviving worker would answer the next clip with it.
                await asyncio.shield(self._kill())
                raise

    async def aclose(self) -> None:
        async with self._lock:
            await self._kill()
