"""The Operator agents, by the name `operator_agent` stores."""

from app.config import Settings
from app.operator.agents.base import Launched, LaunchContext, OperatorAgent
from app.operator.agents.claude_code import ClaudeCodeAgent
from app.operator.agents.codex import CodexAgent
from app.operator.agents.opencode import OpenCodeAgent
from app.operator.launcher import Launcher
from app.providers.catalog import Catalog

__all__ = ["ClaudeCodeAgent", "CodexAgent", "LaunchContext", "Launched", "OpenCodeAgent", "OperatorAgent", "get_agent"]


def get_agent(name: str, settings: Settings, launcher: Launcher | None = None) -> OperatorAgent:
    """The agent named `name`, spawning through `launcher` (its own when None); KeyError for a
    name no agent answers to."""
    if name == "claude_code":
        return ClaudeCodeAgent(settings, launcher)
    if name == "opencode":
        return OpenCodeAgent(settings, Catalog(settings.models_yaml, settings.local_models_yaml), launcher)
    if name == "codex":
        return CodexAgent(settings, launcher)
    raise KeyError(name)
