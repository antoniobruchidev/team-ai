from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from app.nodes.base import NodeType, Port
from app.templating import render

_SCHEMAS = {
    "text": {"type": "string"},
    "json": {"type": "object"},
    "boolean": {"type": "boolean"},
}


class HumanInputConfig(BaseModel):
    prompt: str
    input_type: Literal["text", "json", "boolean"] = "text"


class HumanInput(NodeType):
    family = "control"
    name = "human_input"
    title = "Human input"
    description = "Pauses the run and waits for a person to provide a value"
    inputs = [Port("context", "any", required=False)]
    outputs = [Port("value", "any")]
    Config = HumanInputConfig
    ui = {"color": "#f5b942"}

    async def run(self, ctx, inputs, config):
        prompt = render(config.prompt, {"context": inputs.get("context"), "goal": ctx.goal})
        value = await ctx.wait_input(prompt, dict(_SCHEMAS[config.input_type]))
        return {"value": value}
