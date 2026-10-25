from __future__ import annotations

import jinja2

from app.nodes.base import NodeError

_env = jinja2.Environment(
    undefined=jinja2.Undefined, autoescape=False, keep_trailing_newline=True
)


def render(template: str, variables: dict) -> str:
    try:
        return _env.from_string(template).render(**variables)
    except Exception as e:
        raise NodeError(f"template error: {e}") from e
