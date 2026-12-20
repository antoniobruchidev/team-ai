"""Transcript entries: the checked shape, titles and cutting.

Standard library only: this module is also imported inside the Operator's MCP server process.
Entries from an Operator are untrusted, so `clean` decides what is kept.
"""
import math
import posixpath

KINDS = frozenset({"owner", "event", "say", "step", "question", "note"})
STATES = frozenset({"running", "done", "failed", "refused"})
DETAIL_MAX = 4096
TEXT_MAX = 100_000
TITLE_MAX = 120
ID_MAX = 128
ASK_TITLE_MAX, ASK_OPTION_MAX, ASK_OPTIONS_MAX = 2000, 500, 20
FRAME_ENTRIES_MAX = 2000  # entries in one transcript frame: the follower's limit, and the receiver's cut
_CUT_NOTE = "\n… cut here; the terminal has the rest"


def cut(text: str, limit: int = DETAIL_MAX) -> str:
    return text if len(text) <= limit else text[:limit] + _CUT_NOTE


def _one_line(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= TITLE_MAX else line[: TITLE_MAX - 1] + "…"


def _arg(args: object, name: str) -> str | None:
    value = args.get(name) if isinstance(args, dict) else None
    return value if isinstance(value, str) and value.strip() else None


def step_title(tool: str, args: object) -> str:
    tool = tool if isinstance(tool, str) else ""
    path = _arg(args, "file_path")
    base = posixpath.basename(path.rstrip("/")) if path else ""
    if tool in ("Read", "Edit", "Write") and base:
        title = {"Read": "Read ", "Edit": "Changed ", "Write": "Wrote "}[tool] + base
    elif tool == "Bash" and _arg(args, "command"):
        title = "Ran: " + _arg(args, "command").strip().splitlines()[0]
    elif tool.startswith("mcp__") and tool.count("__") >= 2:
        name = tool.split("__", 2)[2].replace("_", " ").strip()
        title = name[:1].upper() + name[1:] if name else tool
    else:
        title = tool
    return _one_line(title)


def _num(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _safe(text: str) -> str:
    """Text that always encodes to UTF-8 (a lone surrogate becomes ?)."""
    return text.encode("utf-8", "replace").decode()


def _ask(raw: object) -> dict | None:
    """One question with its choices, whole, or None: the owner answers it with a button."""
    title, options = (raw.get("title"), raw.get("options")) if isinstance(raw, dict) else (None, None)
    if not isinstance(title, str) or not title.strip() or len(title) > ASK_TITLE_MAX:
        return None
    if not isinstance(options, list) or not 0 < len(options) <= ASK_OPTIONS_MAX:
        return None
    if not all(isinstance(o, str) and o.strip() and len(o) <= ASK_OPTION_MAX for o in options):
        return None
    kept = [_safe(o.strip()) for o in options]
    return {"title": _safe(title.strip()), "options": kept} if len(set(kept)) == len(kept) else None


def clean(raw: object) -> dict | None:
    """The checked entry with only its known fields, or None if it does not fit."""
    if not isinstance(raw, dict):
        return None
    id_, kind, at = raw.get("id"), raw.get("kind"), raw.get("at")
    if not isinstance(id_, str) or not 0 < len(id_) <= ID_MAX or _safe(id_) != id_:
        return None
    if not isinstance(kind, str) or kind not in KINDS or not _num(at):
        return None
    out: dict = {"id": id_, "kind": kind, "at": float(at)}
    if kind == "step":
        title, state = raw.get("title"), raw.get("state")
        if not isinstance(title, str) or not isinstance(state, str) or state not in STATES:
            return None
        out["title"], out["state"] = _one_line(_safe(title)), state
        for field in ("input", "output"):
            value = raw.get(field, "")
            if not isinstance(value, str):
                return None
            out[field] = cut(_safe(value))
        return out
    text = raw.get("text")
    if not isinstance(text, str):
        return None
    out["text"] = _safe(text)[:TEXT_MAX]
    if kind == "say" and (ask := _ask(raw.get("ask"))) is not None:
        out["ask"] = ask
    if kind == "question":
        answer = raw.get("answer", "")
        if not isinstance(answer, str):
            return None
        out["answer"] = _safe(answer)[:TEXT_MAX]
    return out


def brief(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k not in ("input", "output")}
