from __future__ import annotations

from typing import Any, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, Field

from app.nodes.base import NodeType, Port

MAX_INPUTS = 8
ANSWER = "answer"


class AgentStepConfig(BaseModel):
    instructions: str = ""
    profile: str = ""
    inputs: list[str] = Field(default_factory=lambda: ["input"])
    output: Literal["text", "json"] = "text"
    schema_: dict | None = Field(None, alias="schema")

    model_config = {"populate_by_name": True}


def check_answer(config: AgentStepConfig, value: Any) -> str | None:
    """None when `value` fits the step's output, else why not: text needs a string; json needs a
    JSON value, matching the schema when one is set (its first error)."""
    if config.output == "text":
        return None if isinstance(value, str) else "a text output needs a string answer"
    if config.schema_ is None:
        return None
    try:
        Draft202012Validator.check_schema(config.schema_)
    except SchemaError as e:  # validate reports a broken schema; nothing can fit it
        return f"schema is not a valid JSON Schema: {e.message}"
    error = next(iter(Draft202012Validator(config.schema_).iter_errors(value)), None)
    return None if error is None else error.message


class AgentStep(NodeType):
    family = "agent"
    name = "agent_step"
    title = "Agent step"
    description = (
        "Judgment work done by an agent of the Operator: it gets the instructions and the wired inputs, may "
        "take many turns, and its work is billed to the Operator's Claude subscription, not to per-token "
        "API usage. Unlike llm_call, which makes one model call with a prompt, an agent step runs a Claude "
        "Code subagent under the permission profile named on the node, and waits for it (and for the "
        "Operator to run) before it outputs `answer`. Output is text, or JSON that must fit the optional "
        "JSON Schema."
    )
    Config = AgentStepConfig
    ui = {"color": "#b48cf0"}

    def ports(self, config):
        kind = "json" if config.output == "json" else "text"
        return [Port(n, "any") for n in config.inputs], [Port(ANSWER, kind)]

    def problems(self, config):
        found: list[str] = []
        if config.schema_ is not None:
            if config.output != "json":
                found.append("a schema needs output json")
            try:
                Draft202012Validator.check_schema(config.schema_)
            except SchemaError as e:
                found.append(f"schema is not a valid JSON Schema: {e.message}")
        names = config.inputs
        if any(not n.strip() for n in names):
            found.append("an input name is empty")
        if len(set(names)) != len(names):
            found.append("input names must be different")
        if len(names) > MAX_INPUTS:
            found.append(f"at most {MAX_INPUTS} inputs")
        return found

    def missing(self, config):
        need = []
        if not config.profile.strip():
            need.append("pick a profile")
        if not config.instructions.strip():
            need.append("write its instructions")
        return need

    async def run(self, ctx, inputs, config):
        request: dict[str, Any] = {
            "instructions": config.instructions,
            "profile": config.profile,
            "inputs": {n: inputs.get(n) for n in config.inputs},
            "output": config.output,
            "schema": config.schema_,
        }
        return {ANSWER: await ctx.wait_agent(request)}
