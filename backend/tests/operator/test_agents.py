import sys
from pathlib import Path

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
        claude_sessions_dir=tmp_path / "sessions",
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
        get_agent("gemini", s)


def test_get_agent_codex():
    a = get_agent("codex", Settings())
    assert a.name == "codex" and a.pushes_wakes and not a.writes_to_pane and not a.has_menus
    assert a.valid_session_id("019a3c1e-5b7d-7c3e-8a10-0123456789ab")
    assert a.valid_session_id("5E1F0C2A-9B7D-4C3E-8A10-0123456789AB")
    assert not a.valid_session_id("ses_abc") and not a.valid_session_id("5e1f0c2a-9b7d-4c3e-8a10")
    assert a.resumable("x", True) is True and a.resumable("x", False) is False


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


DIR_PROMPT = (b"Adding a new directory:\r\n%s\r\nThis session hasn't worked here before. Is this a directory "
              b"you created or one you trust?\r\nSecurity guide\r\n\x1b[1mNo, exit\x1b[0m\r\nYes, add it\r\n")
DIR_PROMPT_END = b"Enter to confirm \xc2\xb7 Esc to cancel"
# Down to "Yes, add it" (the CLI highlights "No, exit"), then Enter: written after the prompt settles
ADD_IT = (1.5, b"\x1b[B\r")


def _claude_with_repos():
    return get_agent("claude_code", Settings(operator_repos=Path("/var/lib/harness/repos")))


def test_claude_adds_its_own_repos_folder_once():
    a = _claude_with_repos()
    launched = Launched(proc=None, session_id=None, files=[])
    half = DIR_PROMPT % b"/var/lib/harness/repos"
    assert a.on_output(launched, half) is None  # not fully painted yet
    assert a.on_output(launched, half + DIR_PROMPT_END) == ADD_IT
    assert a.on_output(launched, half + DIR_PROMPT_END) is None


# As the CLI painted it on 2026-12-03: more text, and another last line.
DIR_PROMPT_NEWER = (
    "Adding a new directory:\r\n /var/lib/harness/repos\r\n This session hasn't worked here before. Is this a "
    "directory you created or one you trust?\r\n Claude Code'll be able to read, edit, and execute files here. Its "
    "skills, commands, and agents\r\n load and can run commands, and so can the git settings of its repository. "
    "Your answer holds\r\n for this session.\r\n Security guide\r\n \u276f No, exit\r\n   Yes, add it\r\n"
).encode()
DIR_PROMPT_NEWER_END = " Esc to exit \u00b7 To add it, press \u2193 to Yes, then Enter".encode()


def test_claude_adds_its_repos_folder_at_the_newer_prompt_too():
    a = _claude_with_repos()
    launched = Launched(proc=None, session_id=None, files=[])
    assert a.on_output(launched, DIR_PROMPT_NEWER) is None  # its last line is not painted yet
    assert a.on_output(launched, DIR_PROMPT_NEWER + DIR_PROMPT_NEWER_END) == ADD_IT
    assert a.on_output(launched, DIR_PROMPT_NEWER + DIR_PROMPT_NEWER_END) is None
    other = DIR_PROMPT_NEWER.replace(b"/var/lib/harness/repos", b"/var/lib/harness/repos2")
    assert _claude_with_repos().on_output(Launched(proc=None, session_id=None, files=[]),
                                          other + DIR_PROMPT_NEWER_END) is None


def test_claude_leaves_another_folders_prompt_to_the_owner():
    a = _claude_with_repos()
    launched = Launched(proc=None, session_id=None, files=[])
    for other in (b"/home/someone/elsewhere", b"/var/lib/harness/repos-evil", b"/tmp/var/lib/harness/repos"):
        assert a.on_output(launched, DIR_PROMPT % other + DIR_PROMPT_END) is None
    plain = get_agent("claude_code", Settings())  # no repos folder configured: nothing to accept
    assert plain.on_output(launched, DIR_PROMPT % b"/var/lib/harness/repos" + DIR_PROMPT_END) is None


def test_claude_answers_the_folder_prompt_then_the_channel_prompt():
    a = _claude_with_repos()
    launched = Launched(proc=None, session_id=None, files=[])
    seen = DIR_PROMPT % b"/var/lib/harness/repos" + DIR_PROMPT_END
    assert a.on_output(launched, seen) == ADD_IT
    seen += b"\r\nLoading development channels ..."
    assert a.on_output(launched, seen) is None  # the folder prompt's "Enter to confirm" is not this one's
    seen += b" Enter to confirm"
    assert a.on_output(launched, seen) == b"\r"
    assert a.on_output(launched, seen) is None


def test_claude_answers_the_channel_prompt_then_the_folder_prompt():
    a = _claude_with_repos()
    launched = Launched(proc=None, session_id=None, files=[])
    seen = b"Loading development channels ... Enter to confirm"
    assert a.on_output(launched, seen) == b"\r"
    seen += b"\r\n" + DIR_PROMPT % b"/var/lib/harness/repos"
    assert a.on_output(launched, seen) is None
    assert a.on_output(launched, seen + DIR_PROMPT_END) == ADD_IT


def test_claude_resumes_only_a_session_that_reported_it():
    """Only the session's own report counts: a transcript in the owner's ~/.claude never does."""
    a = get_agent("claude_code", Settings())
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


async def test_service_writes_a_delayed_answer_only_after_its_delay(tmp_settings, run_store, tokens):
    """A prompt that ignores early keys: the agent asks for its answer to be typed later."""
    import asyncio

    class Late(ClaudeCodeAgent):
        def on_output(self, launched, scrollback):
            if b"argv:" in scrollback and not launched.state.get("answered"):
                launched.state["answered"] = True
                return 0.4, b"late\n"
            return None

    svc = OperatorService(tmp_settings, tokens, run_store, Launcher(), agents=lambda n: Late(tmp_settings))
    await svc.start("wf", "owner")
    try:
        for _ in range(100):
            if b"argv:" in svc.scrollback("wf"):
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.15)
        assert b"echo:late" not in svc.scrollback("wf")  # not typed yet
        for _ in range(100):
            if b"echo:late" in svc.scrollback("wf"):
                break
            await asyncio.sleep(0.02)
        assert b"echo:late" in svc.scrollback("wf")
    finally:
        await svc.stop("wf")


def test_get_agent_opencode_sees_local_models(tmp_path):
    local = tmp_path / "local-models.yaml"
    local.write_text(
        "providers:\n  box: {kind: openai_compat, base_url: http://box.lan/v1}\n"
        "models:\n  - {id: tiny, provider: box}\n")
    a = get_agent("opencode", Settings(local_models_yaml=local))
    assert a.catalog.find("box", "tiny") is not None


async def test_claude_start_writes_box_agent_files_and_stop_removes_them(tmp_settings, run_store, tokens, tmp_path,
                                                                        monkeypatch):
    from app.agents import definitions
    from app.agents.profiles import Profile, ProfileStore
    from app.engine.graph import BoxAgent, Node, Workflow
    from app.store.workflows import WorkflowStore

    monkeypatch.setattr(definitions, "AGENTS_DIR", tmp_path / "agents")
    await ProfileStore(run_store).put(Profile(name="watch", actions=[]))
    store = WorkflowStore(tmp_path / "user-wf")
    store.save(Workflow(name="wf", slug="wf", edges=[],
                        nodes=[Node(id="a", type="group", agent=BoxAgent(profile="watch"))]))
    svc = OperatorService(tmp_settings, tokens, run_store, Launcher(), workflows=store)
    await svc.start("wf", "owner")
    name = definitions.agent_name("wf", "a")
    md = tmp_path / "agents" / "wf" / f"{svc.box_files.name('wf', 'a')}.md"
    tok = svc.work_dir("wf") / "agents" / f"{name}.token"
    assert md.is_file() and tok.is_file() and tokens.box_paths("wf") == ["a"]
    await svc.stop("wf")
    assert not md.exists() and not tok.exists() and tokens.box_paths("wf") == []


async def test_claude_start_opens_the_tools_of_its_agent_steps(tmp_settings, run_store, tokens, tmp_path,
                                                               monkeypatch):
    import json

    from app.agents import definitions
    from app.agents.profiles import Profile, ProfileStore
    from app.engine.graph import Node, Workflow
    from app.store.workflows import WorkflowStore

    monkeypatch.setattr(definitions, "AGENTS_DIR", tmp_path / "agents")
    await ProfileStore(run_store).put(Profile(name="web", actions=[], tools=["web"]))
    await ProfileStore(run_store).put(Profile(name="files", actions=[], tools=["files"]))
    store = WorkflowStore(tmp_path / "user-wf")

    async def allow(*profiles):
        nodes = [Node(id=f"s{i}", type="agent_step", config={"profile": p, "instructions": "x"})
                 for i, p in enumerate(profiles)]
        store.save(Workflow(name="wf", slug="wf", edges=[], nodes=nodes))
        svc = OperatorService(tmp_settings, tokens, run_store, Launcher(), workflows=store)
        await svc.start("wf", "owner")
        try:
            settings = json.loads((svc.work_dir("wf") / "settings-edit.json").read_text())
            return settings["permissions"]["allow"], svc.work_dir("wf") / "steps"
        finally:
            await svc.stop("wf")

    got, _ = await allow("web")
    assert "WebSearch" in got and "WebFetch" in got and not any(r.startswith("Read(") for r in got)
    got, steps = await allow("files", "nope")
    assert "WebSearch" not in got and f"Read(/{steps.resolve()}/**)" in got and f"Edit(/{steps.resolve()}/**)" in got
    got, _ = await allow()
    assert "mcp__harness_step__*" in got and "WebSearch" not in got and not any(r.startswith("Read(") for r in got)


async def test_claude_runs_with_a_group_writable_umask(tmp_settings, run_store, tokens):
    """What the Operator's OS user creates (in a step's scratch folder) stays writable by the group,
    so the backend can remove it at the run's end."""
    specs = []

    class Recording(Launcher):
        def spawn(self, spec):
            specs.append(spec)
            return super().spawn(spec)

    svc = OperatorService(tmp_settings, tokens, run_store, Recording(),
                          agents=lambda n: ClaudeCodeAgent(tmp_settings, Recording()))
    await svc.start("wf", "owner")
    try:
        assert [s.umask for s in specs] == [0o007]
    finally:
        await svc.stop("wf")
