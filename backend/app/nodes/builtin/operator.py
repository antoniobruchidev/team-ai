from __future__ import annotations

from pydantic import BaseModel, Field, field_validator, model_validator

from app.nodes.base import NodeError, NodeType, Port


RUN_END = "run_end"  # the port of the informational wake sent when a run finishes
GUARD = "guard"
TELEGRAM = "telegram"
WAITING_INPUT = "waiting_input"
PROPOSAL = "proposal"
TICKET = "ticket"
TEST_END = "test"  # a node test the Operator asked for has ended
BOX = "box"  # something happened inside a box with an agent: hand it to that box's subagent
PACKAGE = "package"  # a deployed package of this workflow failed, went silent or came back
DEPLOY = "deploy"  # a deploy operation on one of this workflow's packages ended
SHELL = "shell"  # a command the Operator handed the owner has ended
SUPER = "super"  # a message from the owner's super-operator
# Informational wakes: nothing to answer, so delivery closes them and the end of their run does not.
INFO_PORTS = frozenset({RUN_END, GUARD, TELEGRAM, WAITING_INPUT, PROPOSAL, TICKET, TEST_END, BOX, PACKAGE, DEPLOY, SHELL, SUPER})
AGENT_STEP = "agent_step"  # an agent step waits: hand it to its subagent
# Step wakes: open until the step is answered or its run ends; never re-sent, always replayed.
STEP_PORTS = frozenset({AGENT_STEP})
RESERVED_PORTS = INFO_PORTS | STEP_PORTS


class OperatorConfig(BaseModel):
    inputs: list[str] = []
    outputs: list[str] = []
    wake_on_run_end: bool = True
    wake_on_waiting_input: bool = True
    escalation_interval_s: int = Field(300, gt=0)  # gap before the first reminder; doubles up to the cap
    escalation_cap_s: int = Field(1800, gt=0)

    @field_validator("inputs")
    @classmethod
    def _no_reserved_inputs(cls, names):
        if clash := sorted(set(names) & RESERVED_PORTS):
            raise ValueError(
                f"input names {clash} are reserved for the harness's own wakes ({', '.join(sorted(RESERVED_PORTS))})"
            )
        return names

    @model_validator(mode="after")
    def _cap_not_below_interval(self):
        if self.escalation_cap_s < self.escalation_interval_s:
            raise ValueError("escalation_cap_s must be at least escalation_interval_s")
        return self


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
