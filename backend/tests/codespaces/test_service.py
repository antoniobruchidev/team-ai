import asyncio
import json
import shlex
import stat

import httpx
import pytest

from app.codespaces import service as cs
from app.codespaces.service import CodespaceError, CodespaceService
from app.github.service import EXPOSED, GitHubService

TOKEN = "ghp_SECRETTOKEN123"


class Fake:
    """A GitHub transport and an ssh, both recording; the clock only moves when a poll or sleep says so."""

    def __init__(self, states=("Starting", "Available"), fail_create=False):
        self.calls, self.ssh_calls, self.now = [], [], 1_000_000.0
        self.states, self.polls, self.n, self.fail_create = list(states), 0, 0, fail_create
        self.ssh_exc = None

    def handler(self, request: httpx.Request):
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        if request.method == "POST":
            if self.fail_create:
                return httpx.Response(500, text=f"boom {TOKEN}")
            self.n += 1
            return httpx.Response(201, json={"name": f"cs-{self.n}", "state": "Queued"})
        if request.method == "GET":
            self.polls += 1
            self.now += 5
            state = self.states[min(self.polls - 1, len(self.states) - 1)]
            return httpx.Response(200, json={"state": state})
        return httpx.Response(202, json={})

    async def ssh(self, argv, env, stdin, timeout):
        if self.ssh_exc:
            raise self.ssh_exc
        self.ssh_calls.append((argv, env, stdin, timeout))
        return 0, "ok"

    def paths(self, method):
        return [p for m, p, _ in self.calls if m == method]


async def _git(args):
    return 0, "https://github.com/o/r.git\n"


def make(settings, fake, exposed=False):
    if not exposed:
        settings.operator_os_user = "operator"
    gh = GitHubService(settings, transport=httpx.MockTransport(fake.handler), git=_git)
    settings.tokens_dir.mkdir(parents=True, exist_ok=True)
    (settings.tokens_dir / "github_token").write_text(TOKEN)
    return CodespaceService(settings, gh, ssh=fake.ssh, clock=lambda: fake.now)


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(cs, "POLL_S", 0)


async def test_start_creates_waits_and_records(settings):
    f = Fake()
    svc = make(settings, f)
    t0 = f.now
    name = await svc.start("ticket-3-preview", "feat/x", machine="basicLinux32gb", minutes=60)
    assert f.calls[0] == ("POST", "/repos/o/r/codespaces", {
        "ref": "feat/x", "machine": "basicLinux32gb", "display_name": "teamai-ticket-3-preview",
        "idle_timeout_minutes": 30, "retention_period_minutes": 0,
    })
    assert f.paths("GET") == [f"/user/codespaces/{name}"] * 2
    rec = svc.record("ticket-3-preview")
    assert rec["name"] == name and rec["job"] == "ticket-3-preview"
    assert rec["deadline"] == t0 + 3600
    assert svc.jobs() == ["ticket-3-preview"]


async def test_keep_sets_one_day_retention(settings):
    f = Fake()
    await make(settings, f).start("j", "main", machine="m", minutes=5, keep=True)
    assert f.calls[0][2]["retention_period_minutes"] == 1440


async def test_start_failure_deletes(settings):
    f = Fake(states=("Starting",))
    svc = make(settings, f)
    with pytest.raises(CodespaceError, match="Codespace not available within 10 minutes") as e:
        await svc.start("j", "main", machine="m", minutes=5)
    assert str(e.value) == "Codespace not available within 10 minutes"
    assert f.paths("DELETE") == ["/user/codespaces/cs-1"]
    assert svc.record("j") is None


@pytest.mark.parametrize("ref", ["feat/x;rm -rf ~", "../x", "-x"])
async def test_bad_ref_refused_before_any_call(settings, ref):
    f = Fake()
    with pytest.raises(CodespaceError):
        await make(settings, f).start("j", ref, machine="m", minutes=5)
    assert f.calls == []


async def test_bad_job_and_repo_refused(settings):
    f = Fake()
    svc = make(settings, f)
    with pytest.raises(CodespaceError):
        await svc.start("Bad Job", "main", machine="m", minutes=5)
    with pytest.raises(CodespaceError):
        await svc.start("j", "main", machine="m", minutes=5, repo="a/b;c")
    assert f.calls == []


async def test_limit_is_taken_under_lock(settings):
    f = Fake()
    svc = make(settings, f)
    await svc.start("a", "main", machine="m", minutes=5)
    await svc.start("b", "main", machine="m", minutes=5)
    f.calls.clear()
    with pytest.raises(CodespaceError) as e:
        await svc.start("c", "main", machine="m", minutes=5)
    assert str(e.value) == "two TeamAI Codespaces are already running: a, b"
    assert f.paths("POST") == []


async def test_concurrent_starts_make_two(settings):
    f = Fake()
    svc = make(settings, f)
    res = await asyncio.gather(
        *(svc.start(j, "main", machine="m", minutes=5) for j in "abc"), return_exceptions=True,
    )
    assert len(f.paths("POST")) == 2
    assert sum(isinstance(r, CodespaceError) for r in res) == 1


async def test_exposed_refuses(settings):
    f = Fake()
    with pytest.raises(CodespaceError) as e:
        await make(settings, f, exposed=True).start("j", "main", machine="m", minutes=5)
    assert str(e.value) == EXPOSED
    assert f.calls == []


async def test_run_quotes_and_strips_push(settings):
    f = Fake()
    svc = make(settings, f)
    out = await svc.run("cs-1", "echo 'a b'", push=False, stdin="in", timeout_s=7)
    assert out == (0, "ok")
    argv, env, stdin, timeout = f.ssh_calls[0]
    assert argv[:8] == ["gh", "codespace", "ssh", "-c", "cs-1", "--", "bash", "-lc"]
    assert len(argv) == 9
    unquoted = shlex.split(argv[8])[0]  # the remote shell undoes the quoting once
    assert unquoted.startswith("unset GITHUB_TOKEN GH_TOKEN;") and unquoted.endswith("echo 'a b'")
    assert env["GH_TOKEN"] == TOKEN and stdin == "in" and timeout == 7
    assert TOKEN not in " ".join(argv)
    await svc.run("cs-1", "ls")
    assert f.ssh_calls[1][0][8] == "ls"


async def test_errors_hold_no_token(settings):
    f = Fake(fail_create=True)
    svc = make(settings, f)
    with pytest.raises(CodespaceError) as e:
        await svc.start("j", "main", machine="m", minutes=5)
    assert TOKEN not in str(e.value) and "500" in str(e.value)
    f.ssh_exc = RuntimeError(f"auth failed with {TOKEN}")
    with pytest.raises(CodespaceError) as e:
        await svc.run("cs-1", "ls")
    assert TOKEN not in str(e.value)


async def test_reap_deletes_expired_and_dead_keeps_live(settings):
    f = Fake()
    svc = make(settings, f)
    await svc.start("old", "main", machine="m", minutes=1)
    await svc.start("dead", "main", machine="m", minutes=100)
    f.now += 120
    gone = await svc.reap(lambda job: job != "dead")
    assert sorted(gone) == ["dead", "old"]
    assert svc.jobs() == []
    await svc.start("live", "main", machine="m", minutes=100)
    assert await svc.reap(lambda job: True) == []
    assert svc.jobs() == ["live"]


async def test_finish_is_idempotent(settings):
    f = Fake()
    svc = make(settings, f)
    await svc.start("j", "main", machine="m", minutes=5)
    await svc.finish("j")
    await svc.finish("j")
    assert f.paths("DELETE") == ["/user/codespaces/cs-1"]


async def test_registry_file_is_owner_only(settings):
    f = Fake()
    svc = make(settings, f)
    await svc.start("j", "main", machine="m", minutes=5)
    svc.set_extra("j", login="https://x")
    path = settings.data_dir / "codespaces.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert svc.record("j")["extra"] == {"login": "https://x"}


async def test_keep_awake_touches_every_live_record(settings):
    f = Fake()
    svc = make(settings, f)
    settings.operator_os_user = "operator"
    # three kinds of job share the limit of two, so write the third record directly
    await svc.start("build-1", "main", machine="m", minutes=100)
    await svc.start("t-preview", "main", machine="m", minutes=100)
    reg = settings.data_dir / "codespaces.json"
    data = json.loads(reg.read_text())
    data["node-x"] = {"name": "cs-9", "job": "node-x", "created_at": f.now, "deadline": f.now + 99, "extra": {}}
    data["old"] = {"name": "cs-8", "job": "old", "created_at": 0, "deadline": f.now - 1, "extra": {}}
    reg.write_text(json.dumps(data))
    await svc.keep_awake()
    touched = sorted(c[0][4] for c in f.ssh_calls)
    assert touched == ["cs-1", "cs-2", "cs-9"]
    assert all(c[0][8] == "true" for c in f.ssh_calls)


async def test_token_precedence(settings):
    f = Fake()
    svc = make(settings, f)
    assert svc.token_status() == {"separate": False}
    svc.configure_token("  ghp_OTHER  ")
    assert svc.token_status() == {"separate": True}
    await svc.run("cs-1", "ls")
    assert f.ssh_calls[0][1]["GH_TOKEN"] == "ghp_OTHER"
    svc.forget_token()
    assert svc.token_status() == {"separate": False}
    with pytest.raises(CodespaceError):
        svc.configure_token("bad token")


async def test_display_name_is_cut_to_48(settings):
    f = Fake()
    await make(settings, f).start("a" * 60, "main", machine="m", minutes=5)
    name = f.calls[0][2]["display_name"]
    assert len(name) == 48 and name == ("teamai-" + "a" * 60)[:48]


async def test_exposed_refuses_run_and_keep_awake_but_not_cleanup(settings):
    f = Fake()
    svc = make(settings, f)
    await svc.start("j", "main", machine="m", minutes=5)
    settings.operator_os_user = None
    with pytest.raises(CodespaceError) as e:
        await svc.run("cs-1", "ls")
    assert str(e.value) == EXPOSED
    with pytest.raises(CodespaceError):
        await svc.keep_awake()
    assert f.ssh_calls == []
    await svc.reap(lambda job: False)
    assert svc.jobs() == [] and f.paths("DELETE") == ["/user/codespaces/cs-1"]
    settings.operator_os_user = "operator"
    await svc.start("k", "main", machine="m", minutes=5)
    settings.operator_os_user = None
    await svc.finish("k")
    assert svc.jobs() == []


async def test_change_during_post_survives(settings):
    f = Fake()
    svc = make(settings, f)
    await svc.start("a", "main", machine="m", minutes=5)
    inner = f.handler

    def handler(request):
        if request.method == "POST":
            data = json.loads((settings.data_dir / "codespaces.json").read_text())
            data["a"]["extra"] = {"login": "kept"}
            (settings.data_dir / "codespaces.json").write_text(json.dumps(data))
        return inner(request)

    svc._github._transport = httpx.MockTransport(handler)
    await svc.start("b", "main", machine="m", minutes=5)
    assert svc.record("a")["extra"] == {"login": "kept"}
    assert svc.record("b") is not None


async def test_run_redacts_token_in_output(settings):
    f = Fake()
    svc = make(settings, f)

    async def ssh(argv, env, stdin, timeout):
        return 1, f"oops {TOKEN} here"

    svc._ssh = ssh
    code, out = await svc.run("cs-1", "ls")
    assert code == 1 and TOKEN not in out and "***" in out


async def test_failed_create_leaves_no_record(settings):
    f = Fake(fail_create=True)
    svc = make(settings, f)
    with pytest.raises(CodespaceError):
        await svc.start("j", "main", machine="m", minutes=5)
    assert svc.record("j") is None and svc.jobs() == []


async def test_failed_delete_keeps_record(settings):
    f = Fake()
    svc = make(settings, f)
    await svc.start("j", "main", machine="m", minutes=5)
    inner = f.handler
    svc._github._transport = httpx.MockTransport(
        lambda r: httpx.Response(500) if r.method == "DELETE" else inner(r)
    )
    with pytest.raises(CodespaceError):
        await svc.finish("j")
    assert svc.record("j") is not None
    assert await svc.reap(lambda job: False) == []
    assert svc.jobs() == ["j"]


async def test_token_file_is_owner_only(settings):
    svc = make(settings, Fake())
    svc.configure_token("ghp_OTHER")
    assert stat.S_IMODE((settings.tokens_dir / "codespaces_token").stat().st_mode) == 0o600


async def test_bad_deadline_is_expired_and_cannot_stop_reaping(settings):
    f = Fake()
    svc = make(settings, f)
    await svc.start("good", "main", machine="m", minutes=100)
    reg = settings.data_dir / "codespaces.json"
    data = json.loads(reg.read_text())
    data["nodl"] = {"name": "cs-8", "job": "nodl", "created_at": 0, "extra": {}}
    data["junk"] = {"name": "cs-9", "job": "junk", "created_at": 0, "deadline": "soon", "extra": {}}
    reg.write_text(json.dumps(data))
    await svc.keep_awake()
    assert [c[0][4] for c in f.ssh_calls] == ["cs-1"]
    assert sorted(await svc.reap(lambda job: True)) == ["junk", "nodl"]
    assert svc.jobs() == ["good"]
