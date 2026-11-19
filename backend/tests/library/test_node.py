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

    async def ensure(self, packages, hosts=None):
        self.asked.append(packages)
        return sys.executable


class Ctx:
    goal = None
    node_id = "n1"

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


# --- local services ---

from app.library import node as node_mod  # noqa: E402
from app.library.node import DraftNodeType  # noqa: E402
from app.services.catalog import ServiceCatalog  # noqa: E402

LOCAL_YAML = (
    "local_services:\n"
    "  redis:\n"
    "    address: '127.0.0.1:6379'\n"
    "    settings: {db: 0}\n"
    "    key: R\n"
    "    test_settings: {db: 5}\n"
    "    test_key: RT\n"
    "    tests: key\n"
)


class LCtx(Ctx):
    def __init__(self):
        super().__init__()
        self.warnings = []
        self.spent = []

    def warn(self, msg):
        self.warnings.append(msg)

    def spend(self, service, quantity):
        self.spent.append((service, quantity))


def _local_setup(tmp_path, monkeypatch, yaml=LOCAL_YAML, set_secrets=("R", "RT")):
    (tmp_path / "local.yaml").write_text(yaml)
    cat = ServiceCatalog(tmp_path / "shared.yaml", tmp_path / "local.yaml")
    assert cat.errors == []
    secrets = SecretStore(tmp_path / "s.json")
    for name in set_secrets:
        secrets.set(name, f"value-{name}")
    calls = []

    async def fake_run_python(code, inputs, outputs, timeout_s, **kw):
        calls.append(kw)
        return {"out": 1}

    monkeypatch.setattr(node_mod, "run_python", fake_run_python)
    return cat, secrets, calls


def _library(tmp_path, cat, secrets, services=("redis",)):
    spec = make(code="out = 1", services=list(services))
    v = LibraryStore(tmp_path / "lib").add(
        spec, proposal=None, proposed_by="o", proposed_at=1.0, approved_by="o")
    return LibraryNodeType(v, FakeEnvs(), secrets, cat)


async def test_a_library_run_gets_the_run_side(tmp_path, monkeypatch):
    cat, secrets, calls = _local_setup(tmp_path, monkeypatch)
    t = _library(tmp_path, cat, secrets)
    await t.run(LCtx(), {"repo": "a"}, t.Config())
    assert calls[0]["local"] == {"redis": {
        "host": "127.0.0.1", "port": 6379, "settings": {"db": 0}, "key": "value-R"}}
    assert "R" not in calls[0]["secrets"] and "RT" not in calls[0]["secrets"]


async def test_a_draft_gets_the_test_side_without_keys_approval(tmp_path, monkeypatch):
    cat, secrets, calls = _local_setup(tmp_path, monkeypatch)
    t = DraftNodeType(make(code="out = 1", services=["redis"]), 1, FakeEnvs(), secrets, cat, keys=False)
    await t.run(LCtx(), {"repo": "a"}, t.Config())
    assert calls[0]["local"]["redis"]["settings"] == {"db": 5}
    assert calls[0]["local"]["redis"]["key"] == "value-RT"
    assert "R" not in calls[0]["secrets"]


async def test_a_draft_without_a_test_key_fails_before_running(tmp_path, monkeypatch):
    cat, secrets, calls = _local_setup(tmp_path, monkeypatch, set_secrets=("R",))
    t = DraftNodeType(make(code="out = 1", services=["redis"]), 1, FakeEnvs(), secrets, cat, keys=True)
    with pytest.raises(NodeError) as e:
        await t.run(LCtx(), {"repo": "a"}, t.Config())
    assert str(e.value) == "redis has no test key: add one in Settings → Services, or mark it open"
    assert calls == []


async def test_an_unknown_service_id_fails_the_run(tmp_path, monkeypatch):
    cat, secrets, calls = _local_setup(tmp_path, monkeypatch)
    t = _library(tmp_path, cat, secrets, services=("nope",))
    with pytest.raises(NodeError, match="nope is not a service in Settings → Services"):
        await t.run(LCtx(), {"repo": "a"}, t.Config())
    assert calls == []


async def test_spend_on_a_local_service_warns(tmp_path, monkeypatch):
    cat, secrets, _ = _local_setup(tmp_path, monkeypatch)

    async def spending(code, inputs, outputs, timeout_s, **kw):
        kw["on_spend"]("redis", 3)
        return {"out": 1}

    monkeypatch.setattr(node_mod, "run_python", spending)
    t = _library(tmp_path, cat, secrets)
    ctx = LCtx()
    await t.run(ctx, {"repo": "a"}, t.Config())
    assert ctx.warnings == ["redis is a local service: nothing to spend"] and ctx.spent == []


async def test_a_draft_listing_an_uncatalogued_service_runs_without_it(tmp_path, monkeypatch):
    # The Operator tests a node before proposing the service it uses (new_services): the draft
    # runs, and the unknown id gives it no local service and no key.
    cat, secrets, calls = _local_setup(tmp_path, monkeypatch)
    t = DraftNodeType(make(code="out = 1", services=["nope"]), 1, FakeEnvs(), secrets, cat, keys=True)
    await t.run(LCtx(), {"repo": "a"}, t.Config())
    assert calls[0]["local"] == {}
    assert calls[0]["secrets"] == {}


async def test_a_storage_override_replaces_the_runs_mounts(tmp_path):
    from app.nodes.base import StorageMount

    folder = (tmp_path / "scratch").resolve()
    folder.mkdir()
    spec = make(code="open(inputs['frames'] + '/a.txt', 'w').write('hi')\nout = 1", secrets=[], packages=[],
                inputs=[{"name": "frames", "type": "storage", "description": "d"}])
    v = LibraryStore(tmp_path / "lib").add(spec, proposal=None, proposed_by="o", proposed_at=1.0, approved_by="o")
    t = LibraryNodeType(v, FakeEnvs(), SecretStore(tmp_path / "s.json"))
    assert t.storage_override is None
    t.storage_override = [StorageMount("frames", folder, "/storage/frames", True, 1024 ** 3, "managed")]

    class NoWires(Ctx):
        def storage_mounts(self, node_type, config):
            raise AssertionError("the override is used instead")

    assert await t.run(NoWires(), {}, t.Config()) == {"out": 1}
    assert (folder / "a.txt").read_text() == "hi"
