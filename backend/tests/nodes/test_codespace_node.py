from types import SimpleNamespace

import pytest

from app.codespaces.service import CodespaceError
from app.nodes.base import NodeError
from app.nodes.builtin.codespace import CodespaceConfig, CodespaceNode

TOKEN = "ghp_SECRETTOKEN123"


class FakeService:
    def __init__(self, codes=None, run_exc=None):
        self.calls, self.codes, self.run_exc = [], list(codes or []), run_exc

    now_t = 1000.0
    existing = False
    start_exc = None
    gh_code = 0
    deadline_in = 3600

    def now(self):
        return self.now_t

    def record(self, job):
        if self.existing or "start" in self.names():
            return {"deadline": self.now_t + self.deadline_in}
        return None

    async def start(self, job, ref, **kw):
        if self.start_exc:
            raise self.start_exc
        self.calls.append(("start", job, ref, kw))
        return "cs-1"

    async def run(self, name, command, **kw):
        self.calls.append(("run", command, kw.get("timeout_s")))
        if self.run_exc:
            raise self.run_exc
        return (self.codes.pop(0) if self.codes else 0), "out"

    async def gh(self, *args, **kw):
        self.calls.append(("gh", args))
        return self.gh_code, ""

    async def finish(self, job):
        self.calls.append(("finish", job))

    def names(self):
        return [c[0] for c in self.calls]


def ctx():
    return SimpleNamespace(run_id="R_1", node_id="Node.A", log=lambda m: None)


def node(svc):
    n = CodespaceNode()
    n.service = svc
    return n


def test_node_is_write_and_texts_cover_commands():
    n = CodespaceNode()
    a = CodespaceConfig(commands=["ls"])
    assert n.effect(a) == "write"
    assert n.code_texts(a) != n.code_texts(CodespaceConfig(commands=["ls -l"]))
    assert n.code_texts(a) == n.code_texts(CodespaceConfig(commands=["ls"], time_limit_minutes=5))


async def test_node_runs_commands_in_order_and_deletes():
    svc = FakeService(codes=[0, 1, 0])
    out = await node(svc).run(ctx(), {}, CodespaceConfig(commands=["a", "b", "c"]))
    assert svc.names() == ["start", "run", "run", "finish"]
    assert svc.calls[0][1] == "run-r-1-node-a"
    assert out["status"] == "failed" and out["kept"] is False and out["url"] is None
    assert [r["exit_code"] for r in out["results"]] == [0, 1]


async def test_node_deletes_on_command_failure():
    svc = FakeService(run_exc=CodespaceError("command timed out after 5 seconds"))
    with pytest.raises(NodeError) as e:
        await node(svc).run(ctx(), {}, CodespaceConfig(commands=["a"]))
    assert "finish" in svc.names() and TOKEN not in str(e.value)


async def test_unexpected_error_is_not_formatted():
    svc = FakeService(run_exc=RuntimeError(TOKEN))
    with pytest.raises(NodeError) as e:
        await node(svc).run(ctx(), {}, CodespaceConfig(commands=["a"]))
    assert TOKEN not in str(e.value) and "finish" in svc.names()


async def test_output_tail_is_cut():
    class Big(FakeService):
        async def run(self, name, command, **kw):
            return 0, "x" * 20000

    out = await node(Big()).run(ctx(), {}, CodespaceConfig(commands=["a"]))
    assert len(out["results"][0]["output_tail"]) == 8000


async def test_serve_keeps_until_deadline():
    svc = FakeService()
    out = await node(svc).run(ctx(), {}, CodespaceConfig(serve="npm start", port=3000))
    assert "finish" not in svc.names()
    assert out["url"] == "https://cs-1-3000.app.github.dev" and out["kept"] is True
    assert svc.calls[1][1].startswith("nohup bash -lc ") and "/tmp/serve.log" in svc.calls[1][1]


async def test_public_port_sets_visibility():
    svc = FakeService()
    await node(svc).run(ctx(), {}, CodespaceConfig(serve="s", port=3000, public=True))
    assert ("gh", ("codespace", "ports", "visibility", "3000:public", "-c", "cs-1")) in svc.calls


async def test_ref_port_overrides_config():
    svc = FakeService()
    await node(svc).run(ctx(), {"ref": "feat/x"}, CodespaceConfig(ref="main"))
    assert svc.calls[0][2] == "feat/x"


def test_ports():
    ins, outs = CodespaceNode().ports(None)
    assert [(p.name, p.required) for p in ins] == [("ref", False)] and outs[0].name == "result"


async def test_existing_job_error_does_not_finish_other_codespace():
    svc = FakeService()
    svc.existing = True
    svc.start_exc = CodespaceError("job x already has a Codespace")
    with pytest.raises(NodeError):
        await node(svc).run(ctx(), {}, CodespaceConfig(commands=["a"]))
    assert "finish" not in svc.names()


async def test_timeouts_bounded_by_deadline():
    svc = FakeService(codes=[0, 0])
    svc.deadline_in = 100
    await node(svc).run(ctx(), {}, CodespaceConfig(commands=["a", "b"], time_limit_minutes=60))
    assert [c[2] for c in svc.calls if c[0] == "run"] == [100, 100]


async def test_no_visibility_call_when_not_public():
    svc = FakeService()
    await node(svc).run(ctx(), {}, CodespaceConfig(serve="s", port=3000))
    assert "gh" not in svc.names()


@pytest.mark.parametrize("keep,deleted", [(False, True), (True, False)])
async def test_failed_visibility_deletes_unless_keep(keep, deleted):
    svc = FakeService()
    svc.gh_code = 1
    out = await node(svc).run(ctx(), {}, CodespaceConfig(serve="s", port=3000, public=True, keep=keep))
    assert out["status"] == "failed" and out["url"] is None and ("finish" in svc.names()) is deleted


async def test_failed_serve_deletes():
    svc = FakeService(codes=[1])
    out = await node(svc).run(ctx(), {}, CodespaceConfig(serve="s", port=3000))
    assert out["status"] == "failed" and "finish" in svc.names() and out["kept"] is False
