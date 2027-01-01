"""How the texts that the owner approves are written, so that one text never stands for two things.

An approval is the hash of a text, whatever node holds it. So no code and no expression may be written so that its text is
the text of other settings or of another node type. Where that could happen a marker line comes first; every other text is
as it always was, so the approvals given before stay good.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar

CODE = "# code"  # ends the settings of a Python text when the code's first line looks like one; Python skips it
EXPRESSION = "# expression"
_NOT_AN_EXPRESSION = ("{", "effect:", "storage", "library:", EXPRESSION, "\0")  # how the other texts start
# What the owner reads in a service's text; the rest are settings. By the field that only that type has.
_BODY_FIELDS = {"program": ("program", "args", "env"), "image": ("image", "command", "env")}


_unmarked: ContextVar[bool] = ContextVar("unmarked", default=False)


@contextmanager
def unmarked():
    """Inside it the texts are written as 0.5.0 wrote them, with no marker line: for CodeGate.forget_unmarked only."""
    token = _unmarked.set(True)
    try:
        yield
    finally:
        _unmarked.reset(token)


def _is_setting(line: str) -> bool:
    return line in ("network:on", "lan:on", CODE) or line.startswith("limits:")


def python_text(code: str, *, effect: str, network: bool, lan: bool, limits: str | None) -> str:
    """`limits`: None for the default ones."""
    head = f"effect:{effect}\n" + ("network:on\n" if network else "") + ("lan:on\n" if lan else "")
    if limits is not None:
        head += f"limits:{limits}\n"
    marked = not _unmarked.get() and _is_setting(code.split("\n", 1)[0])
    return head + (f"{CODE}\n" if marked else "") + code


def expression_text(expression: str) -> str:
    marked = not _unmarked.get() and expression.startswith(_NOT_AN_EXPRESSION)
    return f"{EXPRESSION}\n{expression}" if marked else expression


def is_marked(text: str) -> bool:
    return text.startswith(EXPRESSION + "\n")


def body_text(text: str) -> str | None:
    """What a text runs, without its settings (effect, network, limits, ports, folders), as a text that no node can
    have; None when it has no settings of its own."""
    if text.startswith(("effect:read\n", "effect:write\n")):
        rest = text.split("\n", 1)[1]
        while True:
            line, newline, after = rest.partition("\n")
            if not newline or not _is_setting(line):
                break
            rest = after
            if line == CODE:
                break
        return f"\0body\0python\n{rest}"
    if text.startswith("{"):
        try:
            fields = json.loads(text)
        except ValueError:
            return None
        if isinstance(fields.get("codespace"), dict):
            space = fields["codespace"]
            return "\0body\0" + json.dumps({k: space.get(k) for k in ("repo", "commands", "serve")}, sort_keys=True)
        for kind, names in _BODY_FIELDS.items():
            if kind in fields:
                return "\0body\0" + json.dumps({k: fields.get(k) for k in names}, sort_keys=True)
    return None
