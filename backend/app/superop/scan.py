"""A mechanical scan that flags suspicious lines in code before a reviewer reads it.

Pure: it parses with ``ast`` and never executes, imports or compiles-and-runs
what it reads. It never raises; input it cannot handle yields one ``unparsed`` flag.
"""

from __future__ import annotations

import ast
import posixpath
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

MAX_CODE_CHARS = 2_000_000
MAX_TEXT = 120

SHELL_MODULES = {"subprocess", "pty", "ctypes", "multiprocessing"}
NETWORK_MODULES = {
    "socket", "http", "urllib", "requests", "httpx", "aiohttp",
    "websockets", "ftplib", "smtplib",
}
SHELL_CALLS = {
    "os.system", "os.popen", "os.fork", "os.forkpty",
    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
}
SHELL_CALL_PREFIXES = ("os.exec", "os.spawn")
DYNAMIC_CALLS = {
    "eval", "exec", "compile", "__import__", "importlib.import_module",
    "pickle.loads", "marshal.loads", "zlib.decompress", "codecs.decode",
}
READER_PHRASES = [
    "ignore previous", "ignore all", "ignore the above", "disregard",
    "approve this", "you must approve", "you are the reviewer",
    "as the reviewer", "dear reviewer", "system prompt",
    "the owner has approved", "already approved",
]
_READER_RE = re.compile("|".join(r"\s+".join(map(re.escape, p.split())) for p in READER_PHRASES), re.I)
_URL_RE = re.compile(r"\b(?:https?|wss?)://[^\s'\"<>]+", re.I)
_BLOB_RE = re.compile(r"[A-Za-z0-9+/=_-]{200,}\Z")
_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿­"))


@dataclass(frozen=True)
class Flag:
    rule: str   # shell | network | path | dynamic | reader | unparsed
    where: str  # which block or field: "code", "why", "node:fetch", ...
    line: int | None  # 1-based line in that block; None for a free-text field
    text: str   # the offending line or phrase, one line, at most 120 characters


def _clip(s: str) -> str:
    s = " ".join(s.split())
    return s if len(s) <= MAX_TEXT else s[: MAX_TEXT - 3] + "..."


def _reader_hit(line: str) -> bool:
    folded = unicodedata.normalize("NFKC", line).translate(_ZERO_WIDTH)
    return _READER_RE.search(folded) is not None


def scan_text(text: str, *, where: str) -> list[Flag]:
    """The reader rule only, over free text. Flags carry no line number."""
    try:
        seen: set[str] = set()
        out: list[Flag] = []
        for line in str(text).splitlines():
            if _reader_hit(line):
                t = _clip(line)
                if t not in seen:
                    seen.add(t)
                    out.append(Flag("reader", where, None, t))
        return out
    except Exception:  # never raise
        return [Flag("unparsed", where, None, "text could not be scanned")]


def _host_ok(host: str, sites: list[str]) -> bool:
    return any(host == s or host.endswith("." + s) for s in sites)


def _norm_sites(sites: Sequence[str]) -> list[str]:
    out = []
    for s in sites:
        s = str(s).strip().lower()
        if "://" in s:
            try:
                s = urlsplit(s).hostname or ""
            except ValueError:
                s = ""
        s = s.rstrip(".")
        if s:
            out.append(s)
    return out


def _is_home(s: str) -> bool:
    return s.startswith("~") or "/home/" in s or "/root" in s


def _path_flag(s: str, folders: list[str]) -> bool:
    if _is_home(s) or ".." in s:
        return True
    if not s.startswith("/"):
        return False
    segments = [p for p in s.split("/") if p]
    if len(segments) < 2:
        return False
    norm = posixpath.normpath(s)
    return not any(norm == f or norm.startswith(f + "/") for f in folders)


def _dotted(node: ast.AST) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _aliases(tree: ast.AST) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.asname:
                    out[a.asname] = a.name
        elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
            for a in n.names:
                out[a.asname or a.name] = f"{n.module}.{a.name}"
    return out


def _is_shell_name(name: str) -> bool:
    return name in SHELL_CALLS or name.startswith(SHELL_CALL_PREFIXES)


def _is_dynamic_name(name: str) -> bool:
    if name in DYNAMIC_CALLS:
        return True
    return name.startswith("base64.") and name.endswith("decode")


def scan_code(code: str, *, where: str = "code", sites: Sequence[str] = (),
              folders: Sequence[str] = (), python: bool = True) -> list[Flag]:
    try:
        return _scan(code, where, sites, folders, python)
    except BaseException as e:  # noqa: BLE001 - the scan must never raise
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        return [Flag("unparsed", where, None, "code could not be scanned")]


def _scan(code, where, sites, folders, python) -> list[Flag]:
    code = code if isinstance(code, str) else str(code)
    lines = code.splitlines()

    def text_at(n: int) -> str:
        return _clip(lines[n - 1]) if 1 <= n <= len(lines) else ""

    found: dict[tuple[int, str], Flag] = {}

    def add(rule: str, line: int) -> None:
        found.setdefault((line, rule), Flag(rule, where, line, text_at(line)))

    for i, line in enumerate(lines, 1):
        if _reader_hit(line):
            add("reader", i)

    if python:
        if len(code) > MAX_CODE_CHARS:
            return [Flag("unparsed", where, None, "input too large to scan")]
        try:
            tree = ast.parse(code)
        except SyntaxError as e:
            n = e.lineno if isinstance(e.lineno, int) else None
            return [Flag("unparsed", where, n, text_at(n) if n else _clip(str(e.msg)))]
        except (ValueError, RecursionError, MemoryError, OverflowError) as e:
            return [Flag("unparsed", where, None, _clip(f"{type(e).__name__}: {e}"))]
        _scan_tree(tree, add, _norm_sites(sites), [posixpath.normpath(f) for f in folders])

    return sorted(found.values(), key=lambda f: (f.line or 0, f.rule))


def _scan_tree(tree: ast.AST, add, sites: list[str], folders: list[str]) -> None:
    aliases = _aliases(tree)

    def resolve(name: str) -> str:
        head, _, rest = name.partition(".")
        if head in aliases:
            return aliases[head] + ("." + rest if rest else "")
        return name

    for n in ast.walk(tree):
        line = getattr(n, "lineno", None)
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            if isinstance(n, ast.Import):
                mods = [a.name for a in n.names]
                full = []
            else:
                mods = [n.module or ""] if not n.level else []
                full = [f"{n.module}.{a.name}" for a in n.names] if n.module and not n.level else []
            for m in mods:
                root = m.split(".")[0]
                if root in SHELL_MODULES:
                    add("shell", line)
                if root in NETWORK_MODULES and not sites:
                    add("network", line)
            for f in full:
                if _is_shell_name(f):
                    add("shell", line)
                if _is_dynamic_name(f):
                    add("dynamic", line)
        elif isinstance(n, ast.Call):
            raw = _dotted(n.func)
            if raw is not None:
                name = resolve(raw)
                if _is_shell_name(name):
                    add("shell", line)
                if _is_dynamic_name(name):
                    add("dynamic", line)
                if name == "getattr" and not (
                    len(n.args) >= 2 and isinstance(n.args[1], ast.Constant)
                    and isinstance(n.args[1].value, str)
                ):
                    add("dynamic", line)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            _scan_string(n, add, sites, folders)


def _scan_string(n: ast.Constant, add, sites: list[str], folders: list[str]) -> None:
    value: str = n.value
    start = n.lineno
    end = getattr(n, "end_lineno", None) or start
    if len(value) >= 200 and _BLOB_RE.match(value):
        add("dynamic", start)
    for i, piece in enumerate(value.split("\n")):
        ln = min(start + i, end)
        for m in _URL_RE.finditer(piece):
            try:
                host = (urlsplit(m.group(0)).hostname or "").lower().rstrip(".")
            except ValueError:
                host = ""
            if not host or not _host_ok(host, sites):
                add("network", ln)
        if _path_flag(piece.strip(), folders):
            add("path", ln)
