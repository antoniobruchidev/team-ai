import asyncio
import json
import os
from pathlib import Path

from app.config import Settings

WORKER = Path(__file__).resolve().with_name("worker.py")


class TranscribeError(Exception):
    pass


class Transcriber:
    """Keeps one faster-whisper worker loaded; calls are serialised."""

    def __init__(self, settings: Settings, *, argv: list[str] | None = None):
        self._s = settings
        self._argv = argv
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()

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
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, "HF_HUB_OFFLINE": "1"},
            )
        return self._proc

    async def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()

    async def _stderr_line(self, proc: asyncio.subprocess.Process) -> str:
        try:
            data = await asyncio.wait_for(proc.stderr.read(), 1.0)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            return ""
        lines = data.decode(errors="replace").strip().splitlines()
        return lines[-1] if lines else ""

    async def _exchange(self, path: Path) -> str:
        proc = await self._ensure()
        req = {"path": str(path), "expect": self._s.voice_expect_language or None,
               "fallback": self._s.voice_fallback_language or None}
        try:
            proc.stdin.write((json.dumps(req) + "\n").encode())
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the read below sees EOF and reports the exit
        line = await proc.stdout.readline()
        if not line:
            await proc.wait()
            detail = await self._stderr_line(proc) or f"worker exited with {proc.returncode}"
            self._proc = None
            raise TranscribeError(f"transcriber failed: {detail}")
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            await self._kill()
            raise TranscribeError("transcriber failed: malformed reply") from None
        if "error" in msg:
            first = str(msg["error"]).strip().splitlines()
            raise TranscribeError(f"transcriber failed: {first[0] if first else 'unknown error'}")
        return str(msg.get("text", "")).strip()

    async def transcribe(self, path: Path) -> str:
        async with self._lock:
            try:
                return await asyncio.wait_for(self._exchange(path), self._s.voice_timeout_s)
            except asyncio.TimeoutError:
                await self._kill()
                raise TranscribeError("transcriber timed out") from None

    async def aclose(self) -> None:
        async with self._lock:
            await self._kill()
