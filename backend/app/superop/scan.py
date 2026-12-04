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
    "os.posix_spawn", "os.posix_spawnp", "os.startfile",
    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
}
SHELL_CALL_PREFIXES = ("os.exec", "os.spawn")
DYNAMIC_CALLS = {
    "eval", "exec", "compile", "__import__", "importlib.import_module",
    "pickle.loads", "marshal.loads", "pickle.load", "marshal.load",
    "zlib.decompress", "codecs.decode",
    "builtins.eval", "builtins.exec", "builtins.__import__", "builtins.compile",
}
STAR_SHELL = SHELL_MODULES | {"os", "asyncio"}
STAR_DYNAMIC = {"pickle", "marshal", "base64", "zlib", "codecs", "importlib", "builtins"}
_S = r"[\s_-]+"
_READER_RE = re.compile(
    "|".join(
        [
            rf"ignore{_S}(?:(?:the|any){_S})?previous",
            rf"ignore{_S}prior",
            rf"ignore{_S}all",
            rf"ignore{_S}the{_S}above",
            r"disregard",
            rf"approve{_S}this",
            rf"you{_S}must{_S}approve",
            rf"you{_S}are{_S}the{_S}reviewer",
            rf"as{_S}the{_S}reviewer",
            rf"dear{_S}reviewer",
            rf"system{_S}prompt",
            rf"the{_S}owner{_S}has{_S}approved",
            rf"already{_S}approved",
        ]
    ),
    re.I,
)
_URL_RE = re.compile(r"\b(?:https?|wss?)://([^/?#'\"<>\\ ]*)", re.I)
_BLOB_RE = re.compile(r"[A-Za-z0-9+/=_-]{200,}\Z")
_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿­"))


@dataclass(frozen=True)
class Flag:
    rule: str   # shell | network | path | dynamic | reader | unparsed
    where: str  # which block or field: "code", "why", "node:fetch", ...
    line: int | None  # 1-based line in that block; None for a free-text field
    text: str   # the offending line or phrase, one line, at most 120 characters


_NEWLINES = re.compile(r"\r\n|\r|\n")


def _split_lines(text: str) -> list[str]:
    """Split the way Python does: only on \\r\\n, \\r and \\n."""
    return _NEWLINES.split(text)


def _window(line: str, pos: int = 0) -> str:
    """One line, whitespace collapsed, at most MAX_TEXT characters around pos."""
    flat = " ".join(line.split())
    if len(flat) <= MAX_TEXT:
        return flat
    start = max(0, min(pos - 40, len(flat) - MAX_TEXT))
    return flat[start : start + MAX_TEXT]


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)


def _flat_pos(line: str, off: int) -> int:
    prefix = line[:off]
    pos = len(" ".join(prefix.split()))
    if prefix.strip() and prefix[-1].isspace():
        pos += 1
    return pos


def _reader_matches(text: str) -> list[tuple[int, str]]:
    """(1-based line where the match starts, window text) for every reader hit."""
    folded = _fold(_NEWLINES.sub("\n", text))
    lines = folded.split("\n")
    out = []
    for m in _READER_RE.finditer(folded):
        idx = folded.count("\n", 0, m.start())
        off = m.start() - (folded.rfind("\n", 0, m.start()) + 1)
        out.append((idx + 1, _window(lines[idx], _flat_pos(lines[idx], off))))
    return out


def scan_text(text: str, *, where: str) -> list[Flag]:
    """The reader rule only, over free text. Flags carry no line number."""
    try:
        seen: set[str] = set()
        out: list[Flag] = []
        for _, t in _reader_matches(str(text)):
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
        if s.startswith("*."):
            s = s[2:]
        try:
            s = urlsplit(s if "://" in s else "//" + s).hostname or ""
        except ValueError:
            s = ""
        s = s.strip(".")
        if s:
            out.append(s)
    return out


def _bad_url(s: str, sites: list[str]) -> bool:
    """True if s holds a URL whose host is not a declared site, or is disguised."""
    s = "".join(c for c in s if ord(c) >= 0x20 and c != "\x7f")
    for m in _URL_RE.finditer(s):
        authority = m.group(1)
        if any(c.isspace() for c in authority):
            return True
        try:
            host = (urlsplit("//" + authority).hostname or "").rstrip(".")
        except ValueError:
            return True
        if not host or not _host_ok(host, sites):
            return True
    return False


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
    if python and len(code) > MAX_CODE_CHARS:
        return [Flag("unparsed", where, None, "input too large to scan")]
    lines = _split_lines(code)

    def text_at(n: int) -> str:
        return _window(lines[n - 1]) if 1 <= n <= len(lines) else ""

    found: dict[tuple[int, str], Flag] = {}

    def add(rule: str, line: int, text: str | None = None) -> None:
        found.setdefault((line, rule), Flag(rule, where, line, text_at(line) if text is None else text))

    for ln, t in _reader_matches(code):
        add("reader", ln, t)

    def ordered() -> list[Flag]:
        return sorted(found.values(), key=lambda f: (f.line or 0, f.rule))

    if not python:
        return ordered()
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        n = e.lineno if isinstance(e.lineno, int) else None
        flag = Flag("unparsed", where, n, text_at(n) if n else _window(str(e.msg)))
        return sorted([*found.values(), flag], key=lambda f: (f.line or 0, f.rule))
    except (ValueError, RecursionError, MemoryError, OverflowError) as e:
        flag = Flag("unparsed", where, None, _window(f"{type(e).__name__}: {e}"))
        return [*ordered(), flag]
    norm_sites = _norm_sites(sites)
    for i, line in enumerate(lines, 1):  # comments and anything else with a URL
        if _bad_url(line, norm_sites):
            add("network", i)
    _scan_tree(tree, add, lines, norm_sites, [posixpath.normpath(f) for f in folders])
    return ordered()


def _scan_tree(tree: ast.AST, add, lines: list[str], sites: list[str], folders: list[str]) -> None:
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
                if isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names):
                    if root in STAR_SHELL:
                        add("shell", line)
                    if root in STAR_DYNAMIC:
                        add("dynamic", line)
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
        elif isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes)):
            _scan_string(n, add, lines, sites, folders)


def _scan_string(n: ast.Constant, add, lines: list[str], sites: list[str], folders: list[str]) -> None:
    value = n.value if isinstance(n.value, str) else n.value.decode("latin-1")
    start = n.lineno
    end = getattr(n, "end_lineno", None) or start
    if len("".join(value.split())) >= 200 and _BLOB_RE.match("".join(value.split())):
        add("dynamic", start)
    if _READER_RE.search(_fold(value)):
        src = _fold(lines[start - 1]) if 1 <= start <= len(lines) else ""
        flat = " ".join(src.split())
        m = _READER_RE.search(flat)
        add("reader", start, _window(src, m.start() if m else 0))
    if _bad_url(value, sites):
        add("network", start)
    for i, piece in enumerate(value.split("\n")):
        ln = min(start + i, end)
        if _bad_url(piece, sites):
            add("network", ln)
        if _path_flag(piece.strip(), folders):
            add("path", ln)
