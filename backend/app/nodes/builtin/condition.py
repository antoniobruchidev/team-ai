from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeType, Port
from app.nodes.expressions import eval_expr


class ConditionConfig(BaseModel):
    expression: str = "value"


class Condition(NodeType):
    family = "control"
    name = "condition"
    title = "Condition"
    description = "Routes the value to 'true' or 'false' by evaluating an expression"
    inputs = [Port("value", "any")]
    outputs = [Port("true", "any"), Port("false", "any")]
    Config = ConditionConfig
    ui = {"color": "#f5b942"}

    def code_texts(self, config):
        return [config.expression]

    async def run(self, ctx, inputs, config):
        value = inputs["value"]
        result = eval_expr(config.expression, {"value": value, "goal": ctx.goal})
        return {"true": value} if result else {"false": value}
