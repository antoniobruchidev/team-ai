from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeError, NodeType, Port


class OperatorConfig(BaseModel):
    inputs: list[str] = []
    outputs: list[str] = []
    wake_on_run_end: bool = True


class Operator(NodeType):
    family = "operator"
    name = "operator"
    title = "Operator"
    description = (
        "The live Claude Code session that operates this workflow. "
        "Restarting the backend stops the operator; Start resumes it."
    )
    Config = OperatorConfig
    ui = {"color": "#e06c9f"}

    def ports(self, config):
        return (
            [Port(n, "any", required=False) for n in config.inputs],
            [Port(n, "any") for n in config.outputs],
        )

    async def run(self, ctx, inputs, config):
        raise NodeError("the operator node is driven by the engine, not run")
