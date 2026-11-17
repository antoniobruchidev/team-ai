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
        "opencode": OpenCodeAgent(s, Catalog(REPO / "config" / "models.yaml"), keys=None)._base_env(),
    }
    for agent, env in envs.items():
        assert not set(DESKTOP) & set(env), agent
        assert env["LANG"] == "C.UTF-8", agent


def test_opencode_never_inherits_an_api_key_variable(monkeypatch, tmp_path):
    for name, value in (("GEMINI_API_KEY", "x"), ("OPENAI_API_KEY", "y"), ("mixed_Api_Key", "z")):
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("LANG", "C.UTF-8")
    s = Settings(workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data")
    empty = tmp_path / "models.yaml"
    empty.write_text("providers: {}\nmodels: []\n")  # a catalog that names none of them
    env = OpenCodeAgent(s, Catalog(empty), keys=None)._base_env()
    assert not [k for k in env if k.upper().endswith("_API_KEY")]
    assert env["LANG"] == "C.UTF-8"
