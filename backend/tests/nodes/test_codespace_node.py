from types import SimpleNamespace

import pytest

from app.codespaces.service import CodespaceError
from app.nodes.base import NodeError
from app.nodes.builtin.codespace import CodespaceConfig, CodespaceNode

TOKEN = "ghp_SECRETTOKEN123"


class FakeService:
    def __init__(self, codes=None, run_exc=None):
        self.calls, self.codes, self.run_exc = [], list(codes or []), run_exc

    async def start(self, job, ref, **kw):
        self.calls.append(("start", job, ref, kw))
        return "cs-1"

    async def run(self, name, command, **kw):
        self.calls.append(("run", command))
        if self.run_exc:
            raise self.run_exc
        return (self.codes.pop(0) if self.codes else 0), "out"

    async def gh(self, *args, **kw):
        self.calls.append(("gh", args))
        return 0, ""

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
