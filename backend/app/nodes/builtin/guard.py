from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel, model_validator

from app.engine.codetext import expression_text
from app.nodes.base import NodeError, NodeType, Port
from app.nodes.expressions import check_expr, eval_expr

clock = time.monotonic  # tests patch it
_CUT = 500


class GuardRule(BaseModel):
    expression: str
    message: str
    window_s: float | None = None
    count: int | None = None

    @model_validator(mode="after")
    def _check(self):
        try:
            compile(self.expression, "<guard>", "eval")
        except SyntaxError as e:
            raise ValueError(f"expression does not compile: {e.msg}") from e
        if (self.window_s is None) != (self.count is None):
            raise ValueError("window_s and count are set together or not at all")
        if self.count is not None and self.count < 1:
            raise ValueError("count must be at least 1")
        if self.window_s is not None and self.window_s <= 0:
            raise ValueError("window_s must be above 0")
        return self


class GuardConfig(BaseModel):
    inputs: list[str] = ["value"]
    rules: list[GuardRule] = []


def _short(v: Any) -> Any:
    return v[:_CUT] + "…" if isinstance(v, str) and len(v) > _CUT else v


class Guard(NodeType):
    family = "control"
    name = "guard"
    title = "Guard"
    description = (
        "Stops the run when an owner-set rule trips, records why and wakes the operator. "
        "A rule may need `count` hits within `window_s` seconds."
    )
    Config = GuardConfig
    ui = {"color": "#e5534b"}

    def ports(self, config):
        return [Port(n, "any", required=False) for n in config.inputs], []

    def code_texts(self, config):
        return [expression_text(r.expression) for r in config.rules]

    def problems(self, config):
        found = []
        for i, rule in enumerate(config.rules):
            if err := check_expr(rule.expression):
                found.append(f"rules[{i}].expression: {err}")
        return found

    async def run(self, ctx, inputs, config):
        state = ctx.run_state()
        if state.get("tripped"):
            return {}
        variables = {**inputs, "goal": ctx.goal}
        for index, rule in enumerate(config.rules):
            try:
                hit = bool(eval_expr(rule.expression, variables))
            except NodeError as e:
                warned = state.setdefault("warned", set())
                if index not in warned:
                    warned.add(index)
                    ctx.log(f"rule {index} not evaluated: {e}", "warning")
                continue
            if rule.window_s is None:
                tripped = hit
            else:
                now = clock()
                hits = [t for t in state.setdefault("hits", {}).get(index, []) if t >= now - rule.window_s]
                if hit:
                    hits.append(now)
                state["hits"][index] = hits
                tripped = len(hits) >= rule.count
            if not tripped:
                continue
            state["tripped"] = True
            await ctx.event("guard_tripped", {
                "rule": index,
                "message": rule.message,
                "expression": rule.expression,
                "values": {k: _short(v) for k, v in inputs.items()},
                "count": rule.count,
                "window_s": rule.window_s,
            })
            ctx.stop_run(f"guard:{rule.message}")
            break
        return {}
