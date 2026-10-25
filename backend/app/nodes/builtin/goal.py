from __future__ import annotations

from pydantic import BaseModel

from app.nodes.base import NodeType, Port


class GoalConfig(BaseModel):
    objective: str = ""
    criteria: list[str] = []
    context: str = ""


class Goal(NodeType):
    family = "goal"
    name = "goal"
    title = "Goal"
    description = "Defines the objective, criteria, and context for the run"
    inputs = [Port("result", "any", required=False)]
    outputs = [Port("goal", "json")]
    Config = GoalConfig
    ui = {"color": "#ffffff"}

    async def run(self, ctx, inputs, config):
        return {
            "goal": {
                "objective": config.objective,
                "criteria": list(config.criteria),
                "context": config.context,
            }
        }
