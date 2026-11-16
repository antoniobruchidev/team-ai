import sys

import pytest

from app.config import Settings
from app.operator.agents import get_agent
from app.operator.agents.base import Launched
from app.operator.agents.claude_code import ClaudeCodeAgent
from app.operator.launcher import Launcher
from app.operator.service import OperatorService
from app.store.runs import RunStore
from app.tokens import TokenStore
from op_user import as_operator_user

# Prints its argv once, then echoes stdin lines: stands in for `claude` in a PTY.
FAKE_CLAUDE = (
    "import os, sys\nprint('argv:' + ' '.join(sys.argv[1:]), flush=True)\n"
    "for line in sys.stdin: sys.stdout.write('echo:' + line); sys.stdout.flush()"
)


@pytest.fixture
def tmp_settings(tmp_path, monkeypatch):
    s = Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
        tokens_dir=tmp_path / "tokens", tickets_dir=tmp_path / "tickets",
        claude_sessions_dir=tmp_path / "sessions", claude_projects_dir=tmp_path / "projects",
    )
    return as_operator_user(s, tmp_path, monkeypatch, claude=FAKE_CLAUDE)


@pytest.fixture
async def run_store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


@pytest.fixture
def tokens(tmp_settings):
    return TokenStore(tmp_settings.tokens_dir)


def test_get_agent_names():
    s = Settings()
    assert get_agent("claude_code", s).name == "claude_code"
    with pytest.raises(KeyError):
        get_agent("codex", s)


def test_claude_session_id_rule():
    a = get_agent("claude_code", Settings())
    assert a.valid_session_id("0b7c2f4e-1d2a-4c3b-9e8f-112233445566")
    assert not a.valid_session_id("ses_e1bcd11e6ffeo78XCegfUbyJU4")


def test_claude_on_output_confirms_once():
    a = get_agent("claude_code", Settings())
    launched = Launched(proc=None, session_id=None, files=[])
    prompt = b"Loading development channels ... Enter to confirm"
    assert a.on_output(launched, prompt) == b"\r"
    assert a.on_output(launched, prompt) is None


def test_claude_resumes_only_a_session_that_reported_it(tmp_path):
    """Only the session's own report counts: a transcript in the owner's ~/.claude never does."""
    projects = tmp_path / "projects" / "proj"
    projects.mkdir(parents=True)
    (projects / "s1.jsonl").write_text("{}\n")
    a = get_agent("claude_code", Settings(claude_projects_dir=tmp_path / "projects"))
    assert a.resumable("s1", True) is True
    assert a.resumable("s1", False) is False


def test_claude_flags_and_kill_pids():
    a = get_agent("claude_code", Settings())
    assert a.pushes_wakes is False and a.has_menus is True
    launched = Launched(proc=None, session_id=None, files=[])
    assert a.kill_pids(launched, None) == []
    assert a.kill_pids(launched, 1234) == [1234]
    assert a.state(launched) is None


async def test_service_uses_injected_agent(tmp_settings, run_store, tokens):
    calls = []

    class Probe(ClaudeCodeAgent):
        async def launch(self, ctx):
            calls.append(ctx.slug)
            return await super().launch(ctx)

    svc = OperatorService(tmp_settings, tokens, run_store, Launcher(), agents=lambda n: Probe(tmp_settings))
    await svc.start("wf", "owner")
    assert calls == ["wf"]
    s = svc.session_for("wf")
    assert s is not None and isinstance(s.agent, Probe) and s.launched.proc is s.proc
    mcp = s.launched.files[0]
    assert mcp.name == "mcp.json" and mcp.is_file()
    assert (await run_store.last_operator_session("wf", "claude_code")) is not None
    await svc.stop("wf")
    assert not mcp.exists()
    assert svc.session_for("wf") is None
