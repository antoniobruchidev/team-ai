"""The reviewer: while dogs out is on, one approval request is judged by a fresh, headless Claude Code
session that has no tools, no MCP servers, no settings, no slash commands and no saved session.

Its argv is fixed here; nothing from a request reaches the argv or the environment. The packet goes in
on stdin only. The session runs in its own process group in an empty temporary folder, and that group
is killed and the folder removed however the run ends.

TeamAI then judges the answer with its own rules: anything it cannot read, an approve of a packet that
was cut, and an approve that leaves a scan flag unexplained all become `pass`. `review` never raises,
except that a cancellation is passed on once the process group is gone.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from app.operator.agents import server_proc

log = logging.getLogger(__name__)

REVIEWER_TIMEOUT_S = 300
MIN_EXPLANATION = 20
KILL_GRACE_S = 5

PROMPT_FILE = Path(__file__).with_name("reviewer.md")
MAX_OUT = 2 * 1024 * 1024  # bytes of stdout read; more is an answer that cannot be read
DRAIN_S = 1.0  # after the process exits, how long its pipes are still read
REASONS_MAX = 10
REASON_CHARS = 500
ERROR_CHARS = 200
_SCAN_TRIES = 200  # '{' positions tried when looking for the one object inside a prose answer

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["verdict", "reasons", "flags"],
    "properties": {
        "verdict": {"enum": ["approve", "reject", "pass"]},
        "reasons": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "flags": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["id", "explanation"],
            "properties": {"id": {"type": "integer"}, "explanation": {"type": "string"}}}},
    },
}

NO_ANSWER = "the reviewer did not answer: {error}"
UNREADABLE = "the reviewer's answer could not be read"
CUT = "the packet was too long to review whole"
UNEXPLAINED = "approve refused: flag {ids} not explained"
NO_CLAUDE = "claude was not found"
NO_PROMPT = "its instructions are missing"

VERDICTS = ("approve", "reject", "pass")


@dataclass
class Verdict:
    verdict: str  # approve | reject | pass
    reasons: list[str]
    note: str  # why TeamAI changed or refused the reviewer's answer, or ""
    model: str
    cost: float
    digest: str = ""  # the digest of the packet this verdict was given for


def _prompt() -> str:
    """reviewer.md, read at call time so the owner can edit it without a restart; "" when missing."""
    try:
        return PROMPT_FILE.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def argv(claude: str, model: str | None) -> list[str]:
    return [claude, "-p", "--output-format", "json",
            "--json-schema", json.dumps(SCHEMA, separators=(",", ":")),
            "--system-prompt", _prompt(),
            "--tools", "", "--strict-mcp-config", "--setting-sources", "",
            "--disable-slash-commands", "--no-session-persistence",
            *(["--model", model] if model else [])]


def _env() -> dict[str, str]:
    """The backend's environment without TeamAI's own variables or a parent Claude Code's markers."""
    return server_proc.agent_env("HARNESS_", "CLAUDE_CODE_", drop={"CLAUDECODE"})


def _one_line(text: str) -> str:
    """Whitespace collapsed, control and format characters removed."""
    text = " ".join(text.split())
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))
    return " ".join(text.split())


# ---- running ---------------------------------------------------------------------------------


@dataclass
class _Run:
    out: bytes = b""
    too_big: bool = False
    code: int | None = None
    err: str = ""  # stderr's last non-empty line
    broken: bool = False  # stdin was closed before the packet was all written


def _last_line(raw: bytes) -> str:
    for line in reversed(raw.decode("utf-8", "replace").splitlines()):
        if line.strip():
            return _one_line(line)[:ERROR_CHARS]
    return ""


async def _converse(proc: asyncio.subprocess.Process, data: bytes, run: _Run) -> None:
    """Write the packet, read the answer and stderr's tail, until the process exits or the answer
    overflows. A child left behind holding the pipes open does not keep this waiting."""
    out = bytearray()
    err_tail = bytearray()

    async def write_in() -> None:
        try:
            proc.stdin.write(data)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            run.broken = True
        finally:
            try:
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError, RuntimeError):
                pass

    async def read_out() -> None:
        while chunk := await proc.stdout.read(65536):
            out.extend(chunk)
            if len(out) > MAX_OUT:
                run.too_big = True
                return

    async def read_err() -> None:
        while chunk := await proc.stderr.read(65536):
            err_tail.extend(chunk)
            del err_tail[:-8192]

    tasks = [asyncio.create_task(f()) for f in (write_in, read_out, read_err)]
    writer, reader, errs = tasks
    try:
        while not reader.done() and proc.returncode is None:
            await asyncio.wait({reader}, timeout=0.05)
        if run.too_big:
            return
        if not reader.done():  # it exited: what it wrote is in the pipe already
            await asyncio.wait({reader}, timeout=DRAIN_S)
        while proc.returncode is None:  # it closed stdout but is still running
            await asyncio.sleep(0.05)
        await asyncio.wait({writer, errs}, timeout=DRAIN_S)
        if not writer.done():
            run.broken = True
        run.code = proc.returncode
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for t in tasks:
            if t.done() and not t.cancelled() and t.exception() is not None:
                log.warning("reviewer pipe: %r", t.exception())
        run.out = bytes(out)
        run.err = _last_line(bytes(err_tail))


def _signal(pgid: int, sig: int) -> bool:
    """Signal the group; False when it is gone. Never pid 0, 1 or the backend's own group."""
    if pgid <= 1 or pgid == os.getpgrp():
        return False
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        log.warning("reviewer: no permission to signal group %s", pgid)
        return False


async def _end(proc: asyncio.subprocess.Process) -> None:
    """Kill the reviewer's whole process group, even after a clean exit, and reap the child."""
    pgid = proc.pid
    loop = asyncio.get_running_loop()
    try:
        if _signal(pgid, signal.SIGTERM):
            deadline = loop.time() + KILL_GRACE_S
            while _signal(pgid, 0) and loop.time() < deadline:
                await asyncio.sleep(0.05)
    finally:
        _signal(pgid, signal.SIGKILL)

    async def sink(stream) -> None:
        if stream is not None:
            while await stream.read(65536):
                pass

    try:  # the pipes must reach their end before wait() returns
        await asyncio.wait_for(asyncio.gather(sink(proc.stdout), sink(proc.stderr), proc.wait()),
                               KILL_GRACE_S)
    except (TimeoutError, OSError, ValueError):
        log.warning("reviewer: process %s not reaped in time", pgid)


# ---- reading the answer ------------------------------------------------------------------------


def _object_in(text: str) -> dict | None:
    """The single top-level JSON object in `text`: the whole of it, or one object inside prose or a
    fence. None when there is none or more than one."""
    text = text.strip()
    try:
        whole = json.loads(text)
    except ValueError:
        whole = None
    if isinstance(whole, dict):
        return whole
    decoder = json.JSONDecoder()
    found: list[dict] = []
    i, tries = 0, 0
    while (j := text.find("{", i)) >= 0:
        tries += 1
        if tries > _SCAN_TRIES:
            return None
        try:
            obj, end = decoder.raw_decode(text, j)
        except ValueError:
            i = j + 1
            continue
        if isinstance(obj, dict):
            found.append(obj)
            if len(found) > 1:
                return None
        i = end
    return found[0] if found else None


def _shape(obj) -> tuple[str, list[str], dict[int, str]] | None:
    """(verdict, reasons, {flag id: explanation}) when `obj` has the schema's shape, else None."""
    if not isinstance(obj, dict):
        return None
    verdict, reasons, flags = obj.get("verdict"), obj.get("reasons"), obj.get("flags", [])
    if not isinstance(verdict, str) or verdict not in VERDICTS:
        return None
    if not isinstance(reasons, list) or not reasons or not all(isinstance(r, str) for r in reasons):
        return None
    if not isinstance(flags, list):
        return None
    explained: dict[int, str] = {}
    for f in flags:
        if not isinstance(f, dict):
            return None
        fid, why = f.get("id"), f.get("explanation")
        if isinstance(fid, bool) or not isinstance(fid, int) or not isinstance(why, str):
            return None
        if len(why) > len(explained.get(fid, "")):
            explained[fid] = why  # a duplicate id: the longest counts
        else:
            explained.setdefault(fid, why)
    cleaned = [_one_line(r)[:REASON_CHARS] for r in reasons[:REASONS_MAX]]
    if not any(cleaned):
        return None
    return verdict, cleaned, explained


def _explains(why: str, flag_text: str) -> bool:
    """At least MIN_EXPLANATION characters of the reviewer's own words, not the flag's text repeated."""
    own = " ".join(why.split()).casefold()
    quoted = " ".join(flag_text.split()).casefold()
    if quoted:
        own = " ".join(own.replace(quoted, " ").split())
    return len(own) >= MIN_EXPLANATION


# ---- the review ----------------------------------------------------------------------------------


def _claude(settings) -> str | None:
    if settings.super_claude is not None:
        return str(settings.super_claude)
    return shutil.which("claude")


async def review(packet, *, settings) -> Verdict:
    """The reviewer's verdict on `packet`, as TeamAI lets it stand. Never raises, except that a
    cancellation is passed on after the process group is killed and the folder removed."""
    model = getattr(settings, "reviewer_model", None) or ""
    digest = str(getattr(packet, "digest", "") or "")

    def passed(note: str, reasons: list[str] | None = None, used: str = model, cost: float = 0.0) -> Verdict:
        return Verdict("pass", reasons or [note], note, used, cost, digest)

    try:
        return await _review(packet, settings, model, passed, digest)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - review never raises: a failure is the owner's to decide
        log.exception("reviewer failed")
        return passed(NO_ANSWER.format(error=_one_line(f"{type(e).__name__}: {e}")[:ERROR_CHARS]))


async def _review(packet, settings, model: str, passed, digest: str) -> Verdict:
    if not _prompt().strip():
        return passed(NO_ANSWER.format(error=NO_PROMPT))
    claude = _claude(settings)
    if claude is None:
        return passed(NO_ANSWER.format(error=NO_CLAUDE))
    data = packet.text().encode("utf-8")
    cut = bool(packet.cut)  # text() sets it
    args = argv(claude, getattr(settings, "reviewer_model", None))

    run = _Run()
    folder = tempfile.mkdtemp(prefix="teamai-reviewer-")
    proc = None
    try:
        try:
            proc = await asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, start_new_session=True, cwd=folder, env=_env())
        except OSError as e:
            return passed(NO_ANSWER.format(error=_one_line(str(e))[:ERROR_CHARS] or "it could not start"))
        try:
            async with asyncio.timeout(REVIEWER_TIMEOUT_S):
                await _converse(proc, data, run)
        except TimeoutError:
            return passed(NO_ANSWER.format(error=f"it took longer than {REVIEWER_TIMEOUT_S} seconds"))
    finally:
        try:
            if proc is not None:
                await _end(proc)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    if run.too_big:
        return passed(UNREADABLE)
    if run.broken:
        return passed(NO_ANSWER.format(error=run.err or "it closed its input before reading the packet"))
    if run.code != 0:
        return passed(NO_ANSWER.format(error=run.err or f"it exited with code {run.code}"))

    try:
        outer = json.loads(run.out.decode("utf-8"))
    except ValueError:
        return passed(UNREADABLE)
    if not isinstance(outer, dict):
        return passed(UNREADABLE)
    cost = outer.get("total_cost_usd")
    cost = float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else 0.0
    used = outer.get("model") if isinstance(outer.get("model"), str) and outer.get("model") else ""
    usage = outer.get("modelUsage")
    if not used and isinstance(usage, dict) and usage:
        used = str(next(iter(usage)))
    used = _one_line(used)[:200] or model
    if outer.get("is_error") is True:
        said = outer.get("result")
        error = run.err or (_one_line(said)[:ERROR_CHARS] if isinstance(said, str) else "") or "it reported an error"
        return passed(NO_ANSWER.format(error=error), used=used, cost=cost)

    body = outer.get("structured_output")
    if not isinstance(body, dict):
        body = _object_in(outer["result"]) if isinstance(outer.get("result"), str) else None
    shaped = _shape(body)
    if shaped is None:
        return passed(UNREADABLE, used=used, cost=cost)
    verdict, reasons, explained = shaped

    if verdict == "approve":
        if cut:
            return passed(CUT, reasons, used, cost)
        missing = [f["id"] for f in packet.flags
                   if not _explains(explained.get(f["id"], ""), str(f.get("text") or ""))]
        if missing:
            return passed(UNEXPLAINED.format(ids=", ".join(str(i) for i in missing)), reasons, used, cost)
    return Verdict(verdict, reasons, "", used, cost, digest)
