"""The env every agent's server and pane start with: no access to the owner's desktop session."""
from pathlib import Path

from app.config import Settings
from app.operator.agents.claude_code import ClaudeCodeAgent
from app.operator.agents.codex import CodexAgent
from app.operator.agents.opencode import OpenCodeAgent
from app.providers.catalog import Catalog

REPO = Path(__file__).resolve().parents[3]
DESKTOP = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XAUTHORIZATION")


def test_no_agent_gets_the_owners_display(monkeypatch, tmp_path):
    # The Operator user cannot open the owner's display: with these set, a TUI copying a selection
    # tries the X11 clipboard and prints "Authorization required, but no authorization protocol
    # specified" into the pane. Without them it copies through the terminal (OSC 52).
    for name in DESKTOP:
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("LANG", "C.UTF-8")
    s = Settings(workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data")
    envs = {
        "claude_code": ClaudeCodeAgent(s)._base_env(),
        "codex": CodexAgent._base_env(),
        "opencode": OpenCodeAgent(s, Catalog(REPO / "config" / "models.yaml"), None)._base_env(),
    }
    for agent, env in envs.items():
        assert not set(DESKTOP) & set(env), agent
        assert env["LANG"] == "C.UTF-8", agent
