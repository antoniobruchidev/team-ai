from __future__ import annotations

from pydantic import BaseModel

from app.engine.codetext import expression_text
from app.nodes.base import NodeType, Port
from app.nodes.expressions import check_expr, eval_expr


class LoopConfig(BaseModel):
    until: str = "False"
    max: int = 5


class Loop(NodeType):
    family = "control"
    name = "loop"
    title = "Loop"
    description = "Retries until the 'until' expression is true or max iterations is reached"
    inputs = [
        Port("value", "any"),
        Port("score", "number", required=False),
        Port("critique", "text", required=False),
    ]
    outputs = [
        Port("done", "any"),
        Port("retry", "any"),
        Port("feedback", "text"),
        Port("iteration", "number"),
    ]
    Config = LoopConfig
    ui = {"color": "#f5b942"}

    def code_texts(self, config):
        return [expression_text(config.until)]

    def problems(self, config):
        err = check_expr(config.until)
        return [f"until: {err}"] if err else []

    async def run(self, ctx, inputs, config):
        iteration = ctx.iteration
        value = inputs["value"]
        critique = inputs.get("critique")
        variables = {
            "value": value,
            "score": inputs.get("score"),
            "critique": critique,
            "iteration": iteration,
            "goal": ctx.goal,
        }
        if iteration >= config.max or eval_expr(config.until, variables):
            return {"done": value, "iteration": iteration}
        return {"retry": value, "feedback": critique or "", "iteration": iteration}
