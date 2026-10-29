import pytest

from app.build.launch import BUILD_WORKFLOW, LaunchFailed, LaunchUnknown, fire_text, launch
from app.build.routine import RoutineRefused, RoutineUnknown
from app.github.service import GitHubError

COMMIT = "abc123" + "0" * 34
TICKET = {"branch": "feat/x", "design_path": "docs/d.md", "plan_path": "docs/p.md", "plan_commit": COMMIT}
SESSION = "https://claude.ai/code/session_1"
ACTIONS = "https://github.com/a/b/actions/workflows/claude-build.yml"


class FakeGitHub:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    async def dispatch(self, workflow, ref, inputs):
        self.calls.append((workflow, ref, inputs))
        if self.fail:
            raise GitHubError("nope")

    async def actions_url(self, workflow):
        return f"https://github.com/a/b/actions/workflows/{workflow}"


class FakeRoutine:
    def __init__(self, configured=True, error=None):
        self.configured = configured
        self.error = error
        self.fired = []

    def status(self):
        return {"configured": self.configured, "routine_id": "trig_x" if self.configured else None}

    async def fire(self, text):
        self.fired.append(text)
        if self.error:
            raise self.error
        return SESSION


def test_fire_text_format():
    assert fire_text(TICKET) == f"Branch: feat/x\nDesign: docs/d.md\nPlan: docs/p.md\nCommit: {COMMIT}"


async def test_launch_fires_the_routine_with_the_fire_text():
    gh, rt = FakeGitHub(), FakeRoutine()
    assert await launch(TICKET, gh, rt, "subscription") == ("routine", SESSION)
    assert rt.fired == [fire_text(TICKET)]
    assert gh.calls == []


async def test_refused_routine_falls_back_to_actions():
    gh, rt = FakeGitHub(), FakeRoutine(error=RoutineRefused("401"))
    assert await launch(TICKET, gh, rt, "subscription") == ("actions", ACTIONS)
    assert gh.calls == [(BUILD_WORKFLOW, "main",
                         {"branch": "feat/x", "plan": "docs/p.md", "auth": "subscription", "commit": COMMIT})]


async def test_launch_unknown_does_not_fall_back():
    gh, rt = FakeGitHub(), FakeRoutine(error=RoutineUnknown("timeout"))
    with pytest.raises(LaunchUnknown) as exc:
        await launch(TICKET, gh, rt, "subscription")
    assert exc.value.route == "routine"
    assert gh.calls == []


async def test_unconfigured_routine_uses_actions():
    gh, rt = FakeGitHub(), FakeRoutine(configured=False)
    assert (await launch(TICKET, gh, rt, "api"))[0] == "actions"
    assert rt.fired == []
    assert gh.calls[0][2]["auth"] == "api"
    assert gh.calls[0][2]["commit"] == COMMIT


async def test_via_actions_skips_the_routine():
    gh, rt = FakeGitHub(), FakeRoutine()
    assert await launch(TICKET, gh, rt, "subscription", via="actions") == ("actions", ACTIONS)
    assert rt.fired == []


async def test_dispatch_failure_is_launch_failed():
    with pytest.raises(LaunchFailed):
        await launch(TICKET, FakeGitHub(fail=True), FakeRoutine(configured=False), "subscription")


async def test_a_refusal_is_logged_and_named_when_actions_then_fails(caplog):
    caplog.set_level("WARNING", logger="app.build.launch")
    rt = FakeRoutine(error=RoutineRefused("routine refused the fire (HTTP 401)"))
    with pytest.raises(LaunchFailed) as exc:
        await launch(TICKET, FakeGitHub(fail=True), rt, "subscription")
    assert str(exc.value) == "Routine refused (routine refused the fire (HTTP 401)); nope"
    [record] = [r for r in caplog.records if r.name == "app.build.launch"]
    assert record.levelname == "WARNING" and "HTTP 401" in record.getMessage()
