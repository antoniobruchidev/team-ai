"""Judges a test's `matches` and `schema` checks in a process of its own.

A regular expression (and a schema's `pattern`) can backtrack for hours, and Python's `re` holds
the GIL: run in the backend it would freeze TeamAI. node_tests runs this file with the backend's
interpreter in isolated mode (`-I`), so it imports nothing of the app, and kills it on its timeout.

stdin: a JSON list of {"matches": pattern} or {"schema": schema}, each with "actual".
stdout: a JSON list of [ok, note], one per item, in order.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

MAX_NOTE = 300


def cut(text: str) -> str:
    return text if len(text) <= MAX_NOTE else text[: MAX_NOTE - 1] + "…"


def judge_matches(pattern: str, actual: str) -> tuple[bool, str]:
    ok = re.fullmatch(pattern, actual) is not None
    return ok, "" if ok else "does not match the pattern"


def judge_schema(schema: dict, value: Any) -> tuple[bool, str]:
    from jsonschema import Draft202012Validator

    try:
        errors = sorted(Draft202012Validator(schema).iter_errors(value), key=lambda e: list(e.absolute_path))
    except Exception as e:  # an unresolvable or endless $ref: this check fails, the others still run
        line = (str(e).splitlines() or [type(e).__name__])[0]
        return False, cut(f"schema could not be checked: {line}")
    if not errors:
        return True, ""
    first = errors[0]
    where = "/".join(str(p) for p in first.absolute_path) or "(root)"
    return False, cut(f"{where}: {first.message}")


def main() -> None:
    items = json.load(sys.stdin)
    out = []
    for item in items:
        if "matches" in item:
            out.append(judge_matches(item["matches"], item["actual"]))
        else:
            out.append(judge_schema(item["schema"], item["actual"]))
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
