import re
import shlex
from pathlib import Path

import pytest
import yaml

from app.build import launch as launch_mod
from app.build.launch import LaunchFailed, fire_text, launch, routine_prompt
from app.codespaces import lifecycle
from app.github import watch
from app.store.tickets import TicketStore

ROOT = Path(__file__).resolve().parents[3]
SHA = "a" * 40
TOKEN = "sk-ant-oat01-SECRETSECRET"
TICKET = {"id": 4, "branch": "feat/x", "design_path": "docs/d.md", "plan_path": "docs/p.md", "plan_commit": SHA}


class FakeService:
    def __init__(self, head=SHA):
        self.head, self.calls, self.finished = head, [], []

    async def start(self, job, ref, *, machine, minutes, **kw):
        self.calls.append(("start", job, ref, machine, minutes))
        return "cs-1"

    async def run(self, name, command, *, stdin=None, timeout_s=3600, push=True):
        self.calls.append(("run", command, stdin))
        return (0, self.head + "\n") if command == "git rev-parse HEAD" else (0, "")

    async def finish(self, job):
        self.finished.append(job)


class FakeClaude:
    def __init__(self, token=TOKEN):
        self._t = token

    def configured(self):
        return self._t is not None

    def token(self):
        return self._t


class Boom:
    async def dispatch(self, *a):
        raise AssertionError("not used")

    def status(self):
        raise AssertionError("routine untouched")


async def test_codespace_route_only_when_picked():
    svc = FakeService()
    with pytest.raises(AssertionError):
        await launch(TICKET, Boom(), Boom(), "subscription", via="auto", codespaces=svc, claude=FakeClaude())
    assert svc.calls == []


async def test_codespace_route_launches():
    svc = FakeService()
    got = await launch(TICKET, None, None, "subscription", via="codespace", codespaces=svc, claude=FakeClaude())
    assert got == ("codespace", "https://github.com/codespaces")
    assert svc.calls[0] == ("start", "ticket-4-build", "feat/x", "standardLinux32gb", 360)
    assert svc.calls[1][:2] == ("run", "git rev-parse HEAD")


async def test_head_mismatch_deletes_before_token():
    svc = FakeService(head="b" * 40)
    with pytest.raises(LaunchFailed, match="the branch moved since the plan was approved"):
        await launch(TICKET, None, None, "subscription", via="codespace", codespaces=svc, claude=FakeClaude())
    assert svc.finished == ["ticket-4-build"]
    assert not any(c[0] == "run" and c[2] and TOKEN in c[2] for c in svc.calls)
    assert all(c[1] == "git rev-parse HEAD" for c in svc.calls if c[0] == "run")


async def test_head_check_uses_last_line_amid_ssh_noise():
    svc = FakeService(head="Warning: Permanently added host\nsome stderr noise\n" + SHA)
    got = await launch(TICKET, None, None, "subscription", via="codespace", codespaces=svc, claude=FakeClaude())
    assert got[0] == "codespace" and svc.finished == []


async def test_head_check_noise_does_not_hide_a_moved_branch():
    svc = FakeService(head="noise\n" + "b" * 40)
    with pytest.raises(LaunchFailed, match="the branch moved"):
        await launch(TICKET, None, None, "subscription", via="codespace", codespaces=svc, claude=FakeClaude())


async def test_token_only_on_stdin():
    svc = FakeService()
    await launch(TICKET, None, None, "subscription", via="codespace", codespaces=svc, claude=FakeClaude())
    assert [c[2] for c in svc.calls if c[0] == "run" and c[2] and TOKEN in c[2]] == [TOKEN + "\n"]
    for c in svc.calls:
        assert TOKEN not in repr(c[:2] + c[3:])
    assert TOKEN not in repr(TICKET)


def _flags(text: str) -> dict:
    parts = shlex.split(text)
    return {p: parts[i + 1] for i, p in enumerate(parts) if p in ("--allowedTools", "--disallowedTools")}


async def test_tool_fencing_matches_actions_workflow():
    svc = FakeService()
    await launch(TICKET, None, None, "subscription", via="codespace", codespaces=svc, claude=FakeClaude())
    command = [c[1] for c in svc.calls if c[0] == "run" and c[2] == TOKEN + "\n"][0]
    assert command.startswith("read -r CLAUDE_CODE_OAUTH_TOKEN; export CLAUDE_CODE_OAUTH_TOKEN; nohup claude -p ")
    assert command.endswith(">/tmp/build.log 2>&1 &")
    wf = yaml.safe_load((ROOT / ".github/workflows/claude-build.yml").read_text())
    steps = [s for s in wf["jobs"]["build"]["steps"] if s.get("with", {}).get("claude_args")]
    assert steps
    for step in steps:
        want = _flags(step["with"]["claude_args"].replace("${{ inputs.branch }}", "feat/x"))
        assert _flags(command) == want


async def test_prompt_is_the_guide_block():
    text = (ROOT / "docs/guide/routine-prompt.md").read_text()
    block = re.search(r"^```\n(.*?)^```", text, re.S | re.M).group(1).strip()
    assert routine_prompt() == block
    svc = FakeService()
    await launch(TICKET, None, None, "subscription", via="codespace", codespaces=svc, claude=FakeClaude())
    written = [c for c in svc.calls if c[0] == "run" and "/tmp/build-prompt.txt" in c[1] and c[2] != TOKEN + "\n"]
    assert written and block in written[0][2] and fire_text(TICKET) in written[0][2]


async def test_no_claude_token_fails_launch():
    svc = FakeService()
    with pytest.raises(LaunchFailed, match="no Claude token for the Codespace route: set it in Codespaces"):
        await launch(TICKET, None, None, "subscription", via="codespace", codespaces=svc, claude=FakeClaude(None))
    assert svc.calls == []


async def test_unreadable_head_has_its_own_message():
    svc = FakeService()
    real = svc.run

    async def run(name, command, **kw):
        if command == "git rev-parse HEAD":
            return 128, ""
        return await real(name, command, **kw)

    svc.run = run
    with pytest.raises(LaunchFailed, match="could not read the branch head in the Codespace"):
        await launch(TICKET, None, None, "subscription", via="codespace", codespaces=svc, claude=FakeClaude())
    assert svc.finished == ["ticket-4-build"]


async def test_failing_delete_never_masks_the_launch_error():
    svc = FakeService(head="b" * 40)

    async def boom(job):
        raise RuntimeError("x")

    svc.finish = boom
    with pytest.raises(LaunchFailed, match="the branch moved"):
        await launch(TICKET, None, None, "subscription", via="codespace", codespaces=svc, claude=FakeClaude())


async def _building(tmp_path, **extra):
    store = TicketStore(tmp_path)
    await store.file("flow", "T", "plan", "b", None)
    t = store.get(1)
    t.update(status="building", route="codespace", branch="feat/x", **extra)
    store._save(t)
    return store


async def test_pr_open_finishes_build_codespace(tmp_path):
    store = await _building(tmp_path)
    svc = FakeService()

    class GH:
        async def status(self):
            return {"configured": True}

        async def branch_pull(self, branch):
            return {"merged": False, "open": True, "url": "https://github.com/o/r/pull/9"}

    t = store.get(1)
    t["kind"] = "plan"
    store._save(t)
    assert await watch.poll_once(store, GH(), None, svc) == [1]
    assert svc.finished == ["ticket-1-build"]


async def test_deadline_notes_ticket(tmp_path):
    store = await _building(tmp_path)
    await lifecycle.note_ended_builds(store, ["ticket-1-build", "run-x"])
    t = store.get(1)
    assert t["launch_error"] == "Codespace build ended without a pull request"
    assert t["status"] == "building"
    assert await store.begin_launch(1) == "building"  # Start build stays offered


async def test_deadline_spares_a_ticket_with_a_pr(tmp_path):
    store = await _building(tmp_path, pr="https://github.com/o/r/pull/9")
    await lifecycle.note_ended_builds(store, ["ticket-1-build"])
    assert store.get(1)["launch_error"] is None


async def test_sweep_notes_expired_build(tmp_path):
    store = await _building(tmp_path)

    class Svc:
        async def reap(self, alive):
            assert alive("ticket-1-build")  # alive, so only the deadline took it
            return ["ticket-1-build"]

    await lifecycle.sweep(Svc(), store)
    assert store.get(1)["launch_error"] == "Codespace build ended without a pull request"


async def test_dismiss_finishes_both_jobs(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import tickets as api

    store = await _building(tmp_path)
    svc = FakeService()
    app = FastAPI()
    app.state.tickets, app.state.codespaces, app.state.preview_tasks = store, svc, {}
    app.include_router(api.router)
    app.dependency_overrides[api.require_owner] = lambda: None
    r = TestClient(app).post("/tickets/1/dismiss", json={"reason": "no"})
    assert r.status_code == 200, r.text
    assert sorted(svc.finished) == ["ticket-1-build", "ticket-1-preview"]


async def test_failed_delete_after_pr_is_retried_by_the_reaper(tmp_path):
    store = await _building(tmp_path)
    t = store.get(1)
    t["kind"] = "plan"
    store._save(t)
    calls = []

    class Svc(FakeService):
        async def finish(self, job):
            calls.append(job)
            raise RuntimeError("delete failed")

    class GH:
        async def status(self):
            return {"configured": True}

        async def branch_pull(self, branch):
            return {"merged": False, "open": True, "url": "https://github.com/o/r/pull/9"}

    assert await watch.poll_once(store, GH(), None, Svc()) == [1]
    assert calls == ["ticket-1-build"]
    assert store.get(1)["pr"]
    assert lifecycle.make_alive(store)("ticket-1-build") is False  # the reaper deletes it next tick

    class Reaper:
        async def reap(self, alive):
            assert not alive("ticket-1-build")
            return ["ticket-1-build"]

    await lifecycle.sweep(Reaper(), store)
    assert store.get(1)["launch_error"] is None
