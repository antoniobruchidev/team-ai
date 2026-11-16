"""The Operator agents, by the name `operator_agent` stores."""

from app.config import Settings
from app.operator.agents.base import Launched, LaunchContext, OperatorAgent
from app.operator.agents.claude_code import ClaudeCodeAgent

__all__ = ["ClaudeCodeAgent", "LaunchContext", "Launched", "OperatorAgent", "get_agent"]


def get_agent(name: str, settings: Settings) -> OperatorAgent:
    """The agent named `name`; KeyError for a name no agent answers to."""
    if name == "claude_code":
        return ClaudeCodeAgent(settings)
    raise KeyError(name)
