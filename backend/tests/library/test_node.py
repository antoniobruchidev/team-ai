import sys

import pytest

from app.library.node import LibraryNodeType
from app.library.store import LibraryStore
from app.nodes.base import NodeError
from app.nodes.registry import Registry
from app.store.secrets import SecretStore
from test_spec import make


class FakeEnvs:
    def __init__(self):
        self.asked = []

    async def ensure(self, packages):
        self.asked.append(packages)
        return sys.executable


class Ctx:
    goal = None

    def __init__(self):
        self.logs = []

    def log(self, msg, level="info"):
        self.logs.append(msg)

    def cancelled(self):
        return False


def node(tmp_path, envs=None, **over):
    spec = make(
        code="print('t', secrets['GH_TOKEN'])\nout = [inputs['repo'], config['limit']]",
        secrets=["GH_TOKEN"], packages=["requests==2.32.3"], **over,
    )
    v = LibraryStore(tmp_path / "lib").add(
        spec, proposal=None, proposed_by="o", proposed_at=1.0, approved_by="o"
    )
    secrets = SecretStore(tmp_path / "s.json")
    return LibraryNodeType(v, envs or FakeEnvs(), secrets), secrets


async def test_library_node_runs_in_its_env_with_config_and_secrets(tmp_path):
    envs = FakeEnvs()
    t, secrets = node(tmp_path, envs)
    secrets.set("GH_TOKEN", "tok-abcdef")
    cfg = t.Config.model_validate({"limit": 5})
    ctx = Ctx()
    out = await t.run(ctx, {"repo": "a/b"}, cfg)
    assert out == {"out": ["a/b", 5]}
    assert ctx.logs == ["t ***"]
    assert envs.asked == [["requests==2.32.3"]]


async def test_missing_secret_fails_the_node(tmp_path):
    t, _ = node(tmp_path)
    with pytest.raises(NodeError, match="secret GH_TOKEN is not set"):
        await t.run(Ctx(), {"repo": "a"}, t.Config())


def test_type_surface(tmp_path):
    t, _ = node(tmp_path, effect="write")
    assert t.name == "lib:gh-issues@1" and t.family == "library"
    assert t.effect(t.Config()) == "write" and t.code_texts(t.Config()) == []
    assert [p.name for p in t.inputs] == ["repo"] and [p.name for p in t.outputs] == ["out"]
    r = Registry()
    r.register_library(t)
    row = r.export()[0]
    assert row["config_schema"] == make().config_schema
    assert row["library"] == {
        "name": "gh-issues", "version": 1, "effect": "write",
        "family": None, "variant": None, "registry_name": "unsorted[gh-issues][v1]",
        "secrets": ["GH_TOKEN"], "packages": ["requests==2.32.3"], "network": False, "lan": False, "host_ports": [],
    }
    r.unregister(t.name)
    assert r.all() == []


async def test_library_node_passes_network_and_limits_to_the_sandbox(tmp_path):
    import app.sandbox
    from sandbox_fake import RecordingSandbox
    from app.sandbox import Limits, set_sandbox

    sb = RecordingSandbox()
    previous = app.sandbox.get_sandbox()
    set_sandbox(sb)
    try:
        t, secrets = node(tmp_path, network=True, lan=True, limits={"tasks": 100})
        secrets.set("GH_TOKEN", "tok-abcdef")
        await t.run(Ctx(), {"repo": "a"}, t.Config.model_validate({"limit": 1}))
    finally:
        set_sandbox(previous)
    assert sb.calls[0]["network"] is True and sb.calls[0]["limits"] == Limits(tasks=100)
    assert sb.calls[0]["lan"] is True
