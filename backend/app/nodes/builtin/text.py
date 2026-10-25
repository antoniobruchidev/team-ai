from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeType, Port
from app.templating import render


class TextConfig(BaseModel):
    text: str


class Text(NodeType):
    family = "context"
    name = "text"
    title = "Text"
    description = "Static text; may reference the goal via {{ goal.* }}"
    outputs = [Port("text", "text")]
    Config = TextConfig
    ui = {"color": "#7c9cff"}

    async def run(self, ctx, inputs, config):
        return {"text": render(config.text, {"goal": ctx.goal})}
