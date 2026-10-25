from __future__ import annotations

from typing import Any

from app.nodes.base import NodeError

_ALLOWED = {
    fn.__name__: fn for fn in (abs, min, max, len, round, str, int, float, bool, any, all)
}


def eval_expr(expr: str, variables: dict) -> Any:
    try:
        return eval(expr, {"__builtins__": dict(_ALLOWED)}, dict(variables))  # noqa: S307
    except Exception as e:
        raise NodeError(f"expression error: {e}") from e
