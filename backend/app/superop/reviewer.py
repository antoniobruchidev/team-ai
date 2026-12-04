"""The reviewer: while dogs out is on, one approval request is judged by a fresh, headless Claude Code
session that has no tools, no MCP servers, no settings, no slash commands and no saved session.

Its argv is fixed here; nothing from a request reaches the argv or the environment. The packet goes in
on stdin only. The session runs in its own process group in an empty temporary folder, and that group
is killed and the folder removed however the run ends.

TeamAI then judges the answer with its own rules: an answer that is not exactly of the schema's shape,
an approve of a packet that was cut, and an approve that leaves a scan flag unexplained all become
`pass`. `review` never raises, except that a cancellation is passed on once the process group is gone.

Not covered: a descendant that leaves the process group (`setsid`, or a double fork into a new session)
is not in the group TeamAI kills, and survives the run.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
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
REAP_S = 2  # after the grace, how long the kill and reap may still take: _end ends by GRACE + REAP
REASONS_MAX = 10
REASON_CHARS = 500
ERROR_CHARS = 200
_FENCE = re.compile(r"```json[ \t]*\n(.*?)\n[ \t]*```", re.DOTALL)
_LOGIN = frozenset({"CLAUDE_CODE_OAUTH_TOKEN"})  # a CLAUDE_CODE_ variable the login needs: kept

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
BAD_MODEL = "reviewer_model is not a model name"

VERDICTS = ("approve", "reject", "pass")


@dataclass
class Verdict:
    verdict: str  # approve | reject | pass
    reasons: list[str]
    note: str  # why TeamAI changed or refused the reviewer's answer, or ""
    model: str
    cost: float
    digest: str = ""  # the digest of the packet this verdict was given for


def _read_prompt(path: Path = PROMPT_FILE) -> str:
    """reviewer.md's text; "" when missing or unreadable."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


# Read once, when the backend starts: nothing written to the file while it runs (an Operator's edit
# included) reaches a review before the next start.
PROMPT = _read_prompt()


def _prompt() -> str:
    """The reviewer's instructions as read at start; "" when the file was missing."""
    return PROMPT


def argv(claude: str, model: str | None, prompt: str | None = None) -> list[str]:
    """The reviewer's whole command line. `prompt` is reviewer.md's text; None: as read at start."""
    return [claude, "-p", "--output-format", "json",
            "--json-schema", json.dumps(SCHEMA, separators=(",", ":")),
            "--system-prompt", _prompt() if prompt is None else prompt,
            "--tools", "", "--strict-mcp-config", "--setting-sources", "",
            "--disable-slash-commands", "--no-session-persistence",
            *(["--model", model] if model else [])]


def _dropped(name: str) -> bool:
    return name == "CLAUDECODE" or (name.startswith("CLAUDE_CODE_") and name not in _LOGIN)  # a parent session's markers


def _env() -> dict[str, str]:
    """What the super-operator's own session gets (the backend's environment without HARNESS_*, the
    desktop session, any API key or auth token, any cloud-provider switch and any other endpoint:
    it runs under the owner's subscription), without a parent Claude Code's markers. HOME,
    CLAUDE_CONFIG_DIR and CLAUDE_CODE_OAUTH_TOKEN pass, so it signs in as the super-operator does."""
    return {k: v for k, v in server_proc.subscription_env("HARNESS_").items() if not _dropped(k)}


def _one_line(text: str) -> str:
    """Whitespace collapsed, control and format characters removed."""
    text = " ".join(text.split())
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Cs"))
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
    """Kill the reviewer's whole process group, even after a clean exit, and reap the child, all
    within KILL_GRACE_S + REAP_S."""
    pgid = proc.pid
    loop = asyncio.get_running_loop()
    grace = loop.time() + KILL_GRACE_S
    deadline = grace + REAP_S
    try:
        if _signal(pgid, signal.SIGTERM):
            while _signal(pgid, 0) and loop.time() < grace:
                await asyncio.sleep(0.05)
    finally:
        _signal(pgid, signal.SIGKILL)

    async def sink(stream) -> None:
        if stream is not None:
            while await stream.read(65536):
                pass

    try:  # the pipes must reach their end before wait() returns
        await asyncio.wait_for(asyncio.gather(sink(proc.stdout), sink(proc.stderr), proc.wait()),
                               max(0.1, deadline - loop.time()))
    except (TimeoutError, OSError, ValueError):
        log.warning("reviewer: process %s not reaped in time", pgid)


# ---- reading the answer ------------------------------------------------------------------------


class _Duplicate(ValueError):
    pass


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise _Duplicate("duplicate key")
    return dict(pairs)


def _loads(text: str):
    """JSON, refusing an object with a key given twice anywhere in it."""
    return json.loads(text, object_pairs_hook=_no_duplicates)


def _object_in(text: str) -> dict | None:
    """The verdict object in `result`: the whole string after strip() as one JSON object, or exactly
    one ```json fence with nothing but whitespace around it. Nothing is looked for inside prose."""
    text = text.strip()
    try:
        whole = _loads(text)
    except ValueError:
        whole = None
    if isinstance(whole, dict):
        return whole
    m = _FENCE.fullmatch(text)
    if m is None or "```" in m.group(1):
        return None
    try:
        inner = _loads(m.group(1))
    except ValueError:
        return None
    return inner if isinstance(inner, dict) else None


_KEYS = {"verdict", "reasons", "flags"}
_FLAG_KEYS = {"id", "explanation"}


def _shape(obj) -> tuple[str, list[str], dict[int, str]] | None:
    """(verdict, reasons, {flag id: explanation}) when `obj` has exactly the schema's shape, else None."""
    if not isinstance(obj, dict) or set(obj) != _KEYS:
        return None
    verdict, reasons, flags = obj["verdict"], obj["reasons"], obj["flags"]
    if not isinstance(verdict, str) or verdict not in VERDICTS:
        return None
    if not isinstance(reasons, list) or not reasons or not all(isinstance(r, str) for r in reasons):
        return None
    if not isinstance(flags, list):
        return None
    explained: dict[int, str] = {}
    for f in flags:
        if not isinstance(f, dict) or set(f) != _FLAG_KEYS:
            return None
        fid, why = f["id"], f["explanation"]
        if type(fid) is not int or not isinstance(why, str):
            return None
        why = _one_line(why)
        if len(why) >= len(explained.get(fid, "")):
            explained[fid] = why  # a duplicate id: the longest counts
    cleaned = [c[:REASON_CHARS] for r in reasons if (c := _one_line(r))][:REASONS_MAX]
    if not cleaned:
        return None
    return verdict, cleaned, explained


_WORD = re.compile(r"[^\W\d_]{2,}")


def _explains(why: str, flag_texts: list[str]) -> bool:
    """At least MIN_EXPLANATION characters, with at least 3 distinct words of letters, left once
    every flag's own text in the packet is taken out: the reviewer's own words, not a quotation."""
    own = _one_line(why).casefold()
    for text in flag_texts:
        quoted = _one_line(text).casefold()
        if quoted:
            own = own.replace(quoted, " ")
    own = " ".join(own.split())
    return len(own) >= MIN_EXPLANATION and len(set(_WORD.findall(own))) >= 3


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
    prompt = _prompt()  # as read when the backend started
    if not prompt.strip():
        return passed(NO_ANSWER.format(error=NO_PROMPT))
    if model and (model.startswith("-") or any(c.isspace() for c in model)):
        return passed(NO_ANSWER.format(error=BAD_MODEL))
    claude = _claude(settings)
    if claude is None:
        return passed(NO_ANSWER.format(error=NO_CLAUDE))
    data = packet.text().encode("utf-8")
    cut = bool(packet.cut)  # text() sets it
    args = argv(claude, model or None, prompt)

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
        outer = _loads(run.out.decode("utf-8"))
    except ValueError:  # UnicodeDecodeError and a duplicate key included
        return passed(UNREADABLE)
    if not isinstance(outer, dict):
        return passed(UNREADABLE)
    cost = outer.get("total_cost_usd")
    ok = isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0
    cost = float(cost) if ok else 0.0
    used = outer.get("model") if isinstance(outer.get("model"), str) and outer.get("model") else ""
    usage = outer.get("modelUsage")
    if not used and isinstance(usage, dict) and usage:
        used = str(next(iter(usage)))
    used = _one_line(used)[:200] or model
    if outer.get("is_error") is not False or outer.get("subtype", "success") != "success":
        said = outer.get("result")
        error = (run.err or (_one_line(said)[:ERROR_CHARS] if isinstance(said, str) else "")
                 or _one_line(str(outer.get("subtype") or ""))[:ERROR_CHARS] or "it reported an error")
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
        texts = [str(f.get("text") or "") for f in packet.flags]
        missing = [f["id"] for f in packet.flags if not _explains(explained.get(f["id"], ""), texts)]
        if missing:
            return passed(UNEXPLAINED.format(ids=", ".join(str(i) for i in missing)), reasons, used, cost)
    return Verdict(verdict, reasons, "", used, cost, digest)
