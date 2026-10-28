from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeType, Port


class DisplayConfig(BaseModel):
    pass


class Display(NodeType):
    family = "output"
    name = "display"
    title = "Display"
    description = "Shows markdown to the owner in a window on the canvas. Wire the output you want them to read into it."
    inputs = [Port("markdown", "text")]
    Config = DisplayConfig
    ui = {"color": "#5fd0a5"}

    async def run(self, ctx, inputs, config):
        return {}  # the input is the step's record; the window reads it from the last-run route
