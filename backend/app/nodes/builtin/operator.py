from __future__ import annotations

from pydantic import BaseModel, field_validator

from app.nodes.base import NodeError, NodeType, Port


RUN_END = "run_end"  # the port of the informational wake sent when a run finishes
GUARD = "guard"
TELEGRAM = "telegram"
WAITING_INPUT = "waiting_input"
# Informational wakes: nothing to answer, so delivery closes them and the end of their run does not.
INFO_PORTS = frozenset({RUN_END, GUARD, TELEGRAM, WAITING_INPUT})


class OperatorConfig(BaseModel):
    inputs: list[str] = []
    outputs: list[str] = []
    wake_on_run_end: bool = True
    escalation_interval_s: int = 300  # gap before the first reminder; doubles up to the cap
    escalation_cap_s: int = 1800

    @field_validator("inputs")
    @classmethod
    def _no_reserved_inputs(cls, names):
        if clash := sorted(set(names) & INFO_PORTS):
            raise ValueError(
                f"input names {clash} are reserved for informational wakes ({', '.join(sorted(INFO_PORTS))})"
            )
        return names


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
