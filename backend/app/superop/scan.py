"""A mechanical scan that flags suspicious lines in code before a reviewer reads it.

Pure: it parses with ``ast`` and never executes, imports or compiles-and-runs
what it reads. It never raises; input it cannot handle yields one ``unparsed`` flag.
"""

from __future__ import annotations

import ast
import bisect
import itertools
import posixpath
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

MAX_CODE_CHARS = 2_000_000
MAX_TEXT = 120

SHELL_MODULES = {"subprocess", "pty", "ctypes", "multiprocessing", "posix", "nt"}
NETWORK_MODULES = {
    "socket", "http", "urllib", "requests", "httpx", "aiohttp",
    "websockets", "ftplib", "smtplib", "ssl",
}
SHELL_CALLS = {
    "os.system", "os.popen", "os.fork", "os.forkpty",
    "os.posix_spawn", "os.posix_spawnp", "os.startfile",
    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
}
SHELL_CALL_PREFIXES = ("os.exec", "os.spawn", "asyncio.create_subprocess_", "asyncio.subprocess")
NETWORK_NAMES = {
    "asyncio.open_connection", "asyncio.start_server",
    "asyncio.open_unix_connection", "asyncio.start_unix_server",
}
ENV_NAMES = {"os.environ", "os.environb", "os.getenv", "os.getenvb", "os.putenv", "os.unsetenv"}
PATH_NAMES = {
    "shutil.rmtree", "os.remove", "os.unlink", "os.rmdir",
    "pathlib.Path.home", "os.path.expanduser", "os.path.expandvars",
}
# Calls whose first argument is a path: an absolute one outside the declared folders is flagged,
# however short (`/etc`). A relative path is not.
PATH_ARG_CALLS = {
    "open", "io.open", "builtins.open", "os.open", "os.listdir", "os.scandir", "os.walk",
    "os.path.join", "os.stat", "pathlib.Path", "glob.glob",
}
# getattr on one of these (or on any name the code imported) reaches what a call would name.
KNOWN_MODULES = {"os", "sys", "builtins", "subprocess", "importlib", "socket", "asyncio", "shutil",
                 "pathlib", "posix", "nt", "__builtins__"}
MAX_DOTTED = 6  # a reference longer than this is never one of the names above
DYNAMIC_CALLS = {
    "eval", "exec", "compile", "__import__", "importlib.import_module",
    "pickle.loads", "marshal.loads", "pickle.load", "marshal.load",
    "zlib.decompress", "codecs.decode",
    "builtins.eval", "builtins.exec", "builtins.__import__", "builtins.compile",
}
# getattr(anything, "<member>") reaches the same member as a flagged name does: its last part.
FLAGGED_MEMBERS = frozenset(
    name.rsplit(".", 1)[-1]
    for name in (*SHELL_CALLS, *DYNAMIC_CALLS, *NETWORK_NAMES, *ENV_NAMES, *PATH_NAMES)
) | {"system", "popen", "modules", "__dict__", "__builtins__"}
_EXEC_MEMBER = re.compile(r"(?:exec|spawn)(?:l|le|lp|lpe|v|ve|vp|vpe)\Z|create_subprocess_\w+\Z")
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
    rule: str   # shell | network | path | env | dynamic | reader | unparsed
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
    """(1-based line where the match starts, window text); one per line at most."""
    folded = _fold(_NEWLINES.sub("\n", text))
    lines = folded.split("\n")
    starts = [0, *itertools.accumulate(len(x) + 1 for x in lines)]
    out = []
    last = -1
    for m in _READER_RE.finditer(folded):
        idx = bisect.bisect_right(starts, m.start()) - 1
        if idx == last:  # the line already has its flag
            continue
        last = idx
        off = m.start() - starts[idx]
        out.append((idx + 1, _window(lines[idx], _flat_pos(lines[idx], off))))
    return out


def scan_text(text: str, *, where: str) -> list[Flag]:
    """The reader rule only, over free text. Flags carry no line number."""
    try:
        if len(text) > MAX_CODE_CHARS:
            return [Flag("unparsed", where, None, "input too large to scan")]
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
    return (s.startswith(("~", "$HOME", "${HOME}")) or "/home/" in s or "/root" in s)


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


def _dotted(node: ast.AST, limit: int | None = None) -> str | None:
    """`a.b.c` for a chain of attributes on a name; None for anything else, or for a chain longer
    than `limit` (so reading every attribute of a long chain stays linear)."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        if limit is not None and len(parts) > limit:
            return None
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
    if name == "__builtins__" or name.startswith("__builtins__."):
        return True
    if name == "sys.modules" or name.startswith("sys.modules."):
        return True
    return name.startswith("base64.") and name.endswith("decode")


def _imported(tree: ast.AST) -> set[str]:
    """Every name an import binds."""
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                out.add(a.asname or a.name.split(".")[0])
        elif isinstance(n, ast.ImportFrom):
            for a in n.names:
                if a.name != "*":
                    out.add(a.asname or a.name)
    return out


def _abs_outside(value: str, folders: list[str]) -> bool:
    """An absolute path, of any length, outside the declared folders."""
    if not value.startswith("/"):
        return False
    norm = posixpath.normpath(value)
    return not any(norm == f or norm.startswith(f.rstrip("/") + "/") for f in folders)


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
    if len(code) > MAX_CODE_CHARS:
        return [Flag("unparsed", where, None, "input too large to scan")]
    lines = _split_lines(code)

    def text_at(n: int, col: int | None = None) -> str:
        if not 1 <= n <= len(lines):
            return ""
        line = lines[n - 1]
        pos = 0
        if col and len(line) > MAX_TEXT:  # col_offset counts UTF-8 bytes
            pos = _flat_pos(line, len(line.encode("utf-8", "replace")[:col].decode("utf-8", "ignore")))
        return _window(line, pos)

    found: dict[tuple[int, str], Flag] = {}

    def add(rule: str, line: int, text: str | None = None, col: int | None = None) -> None:
        if (line, rule) not in found:
            found[(line, rule)] = Flag(rule, where, line, text_at(line, col) if text is None else text)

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
    _scan_tree(tree, add, found, lines, norm_sites, [posixpath.normpath(f) for f in folders])
    return ordered()


def _scan_tree(tree: ast.AST, add, found, lines: list[str], sites: list[str], folders: list[str]) -> None:
    aliases = _aliases(tree)
    imported = _imported(tree)

    def resolve(name: str) -> str:
        head, _, rest = name.partition(".")
        if head in aliases:
            return aliases[head] + ("." + rest if rest else "")
        return name

    def network(line: int, col: int | None) -> None:
        # With sites declared the reviewer still explains it: a client library reaches any host.
        if sites:
            add("network", line, f"sites are declared, and this reaches the network: {_line_text(lines, line)}"[:MAX_TEXT])
        else:
            add("network", line, col=col)

    def by_name(name: str, line: int, col: int | None) -> None:
        if _is_shell_name(name):
            add("shell", line, col=col)
        if _is_dynamic_name(name):
            add("dynamic", line, col=col)
        if name in NETWORK_NAMES:
            network(line, col)
        if name in ENV_NAMES:
            add("env", line, col=col)
        if name in PATH_NAMES:
            add("path", line, col=col)

    fold_cache: dict[int, str] = {}
    for n in ast.walk(tree):
        line = getattr(n, "lineno", None)
        col = getattr(n, "col_offset", None)
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            if isinstance(n, ast.Import):
                mods = [a.name for a in n.names]
                full = []
            else:
                mods = [n.module or ""] if not n.level else []
                full = [f"{n.module}.{a.name}" for a in n.names] if n.module and not n.level else []
            for m in mods:
                root = m.split(".")[0]
                if root in SHELL_MODULES or _is_shell_name(m):
                    add("shell", line, col=col)
                if root in NETWORK_MODULES:
                    network(line, col)
                if isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names):
                    if root in STAR_SHELL:
                        add("shell", line, col=col)
                    if root in STAR_DYNAMIC:
                        add("dynamic", line, col=col)
            for f in full:
                by_name(f, line, col)
        elif isinstance(n, (ast.Attribute, ast.Name)):
            # A reference, called or not (`f = os.system`): what it names, as the imports resolve it.
            raw = n.id if isinstance(n, ast.Name) else _dotted(n, MAX_DOTTED)
            if raw is not None:
                by_name(resolve(raw), line, col)
            if isinstance(n, ast.Attribute) and n.attr == "__dict__":  # a namespace read by key
                add("dynamic", line, col=col)
        elif isinstance(n, ast.Subscript):
            # vars(<module or name>)[...]: a namespace read by key
            v = n.value
            if isinstance(v, ast.Call) and v.args and isinstance(v.func, ast.Name) and v.func.id == "vars":
                add("dynamic", line, col=col)
        elif isinstance(n, ast.Call):
            raw = _dotted(n.func, MAX_DOTTED)
            if raw is None:
                continue
            name = resolve(raw)
            if name == "getattr":
                if not (len(n.args) >= 2 and isinstance(n.args[1], ast.Constant)
                        and isinstance(n.args[1].value, str)):
                    add("dynamic", line, col=col)
                elif n.args and _on_module(n.args[0], imported):
                    add("dynamic", line, col=col)
                elif n.args[1].value in FLAGGED_MEMBERS or _EXEC_MEMBER.match(n.args[1].value):
                    add("dynamic", line, col=col)  # whatever it is taken from
            if name in PATH_ARG_CALLS and n.args:
                first = n.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str) and \
                        _abs_outside(first.value.strip(), folders):
                    add("path", line, col=col)
        elif isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes)):
            _scan_string(n, add, found, lines, fold_cache, sites, folders)


def _on_module(node: ast.AST, imported: set[str]) -> bool:
    """getattr's first argument is a module, or something the code imported (`getattr(os, "system")`)."""
    raw = _dotted(node, MAX_DOTTED)
    if raw is None:
        return False
    head = raw.partition(".")[0]
    return head in imported or head in KNOWN_MODULES


def _line_text(lines: list[str], n: int) -> str:
    return _window(lines[n - 1]) if 1 <= n <= len(lines) else ""


def _scan_string(n: ast.Constant, add, found, lines: list[str], fold_cache: dict[int, str],
                 sites: list[str], folders: list[str]) -> None:
    value = n.value if isinstance(n.value, str) else n.value.decode("latin-1")
    start = n.lineno
    col = n.col_offset
    end = getattr(n, "end_lineno", None) or start
    if len(value) >= 200:
        joined = "".join(value.split())
        if len(joined) >= 200 and _BLOB_RE.match(joined):
            add("dynamic", start, col=col)
    if (start, "reader") not in found and _READER_RE.search(_fold(value)):
        if start not in fold_cache:
            fold_cache[start] = _fold(lines[start - 1]) if 1 <= start <= len(lines) else ""
        src = fold_cache[start]
        m = _READER_RE.search(src) if len(src) <= 4 * MAX_TEXT else None
        add("reader", start, _window(src, _flat_pos(src, m.start()) if m else 0))
    if _bad_url(value, sites):
        add("network", start, col=col)
    for i, piece in enumerate(value.split("\n")):
        ln = min(start + i, end)
        c = col if i == 0 else None
        if _bad_url(piece, sites):
            add("network", ln, col=c)
        if _path_flag(piece.strip(), folders):
            add("path", ln, col=c)
