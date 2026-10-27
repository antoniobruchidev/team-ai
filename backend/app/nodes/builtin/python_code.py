from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeType, Port
from app.nodes.subprocess_runner import run_python


class PythonCodeConfig(BaseModel):
    code: str = "result = inputs['input']"
    inputs: list[str] = ["input"]
    outputs: list[str] = ["result"]
    timeout_s: int = 300


class PythonCode(NodeType):
    family = "code"
    name = "python_code"
    title = "Python"
    description = "Runs Python code in a killable subprocess (no sandbox)"
    Config = PythonCodeConfig
    ui = {"color": "#4cc38a", "widgets": {"code": "code:python"}}

    def ports(self, config):
        config = config or PythonCodeConfig()
        return (
            [Port(n, "any") for n in config.inputs],
            [Port(n, "any") for n in config.outputs],
        )

    def code_texts(self, config):
        return [config.code]

    async def run(self, ctx, inputs, config):
        return await run_python(
            config.code, inputs, config.outputs, config.timeout_s,
            on_log=lambda m: ctx.log(m), cancelled=ctx.cancelled, goal=ctx.goal,
        )
