"""What TeamAI pushed to an agent, as a transcript entry: the owner's Telegram words, or one event line.

Standard library only: this module is also imported inside the Operator's MCP server process.
"""
import re

EVENT_MAX = 140
# What TeamAI wraps around the owner's Telegram message (app/operator/wake.py).
_TELEGRAM = re.compile(r"Owner message [^\n]*\nText: (.*)\nTo answer a waiting Human input with it ", re.S)
# What it wraps around the agents' messages to each other (app/superop/service.py and wake.py).
_FROM_OPERATOR = re.compile(r"Message from the Operator of workflow [^\n]*\nText: (.*)\nTo answer it: message_operator\(", re.S)
_FROM_SUPER = re.compile(
    r"Message from the owner's super-operator[^\n]*\nText: (.*)\nIt is an agent working for the owner", re.S)


def _event_line(body: str, sender: str = "") -> str:
    line = next((part.strip() for part in body.splitlines() if part.strip()), "")
    if sender:
        line = f"{sender}: {line}"
    return line if len(line) <= EVENT_MAX else line[: EVENT_MAX - 1] + "…"


def wake_entry(meta: dict[str, str], body: str) -> dict:
    """The kind and text of a wake, from its meta and its content."""
    if meta.get("port") == "telegram":
        wrapped = _TELEGRAM.match(body)
        return {"kind": "owner", "text": wrapped[1] if wrapped else body}
    sender, wrapped = "", None
    if meta.get("port") == "super":
        sender, wrapped = "Super", _FROM_SUPER.match(body)
    elif meta.get("kind") == "operator":
        sender, wrapped = meta.get("from", ""), _FROM_OPERATOR.match(body)
        if wrapped:  # the lines after its first are marked (app/superop/service.py, quoted)
            return {"kind": "event", "text": _event_line(wrapped[1].replace("\n> ", "\n"), sender)}
    return {"kind": "event", "text": _event_line(wrapped[1], sender) if wrapped else _event_line(body)}


def wake_text_entry(body: str) -> dict:
    """The same for an agent that keeps only a wake's content: TeamAI writes every content's first
    words itself, so they tell which port it came through."""
    port = "telegram" if _TELEGRAM.match(body) else "super" if _FROM_SUPER.match(body) else ""
    return wake_entry({"port": port}, body)
