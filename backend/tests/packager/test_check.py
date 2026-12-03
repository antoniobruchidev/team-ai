from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.agents.profiles import Profile
from app.engine.boxes import GROUP_TYPE, InnerGraph
from app.engine.codegate import CodeGate, code_hash
from app.engine.graph import Edge, Node, Workflow
from app.nodes.base import NodeType, Port
from app.nodes.builtin import BUILTIN_NODES, register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.library.spec import LibrarySpec
from app.packager.check import ALLOWED_TYPES, OWNER_MACHINE, REFUSED_TYPES, RESERVED_SECRET, package_problems
from app.services.catalog import ServiceCatalog
from tests.library.test_spec import make


class _Empty(BaseModel):
    pass


class LibStub(NodeType):
    family = "library"
    Config = _Empty
    outputs: list = []

    def __init__(self, name, ports=(), **spec):
        self.name = name
        self.inputs = list(ports)
        if spec.pop("stored", False):  # a version stored before the prefix was reserved
            base = make().model_dump(mode="json")
            self.version = SimpleNamespace(spec=LibrarySpec.model_validate({**base, **spec}, context={"stored": True}))
        else:
            self.version = SimpleNamespace(spec=make(**spec))


class MasterStub(NodeType):
    family = "library"
    Config = _Empty
    inputs: list = []
    outputs: list = []

    def __init__(self, name, graph):
        self.name = name
        self.graph = InnerGraph.model_validate(graph)


@pytest.fixture
def registry():
    r = Registry()
    register_builtin(r)
    r.register(LibStub("lib:plain@1"))
    r.register(LibStub("lib:lan@1", network=True, lan=True))
    r.register(LibStub("lib:ports@1", network=True, host_ports=[5432]))
    r.register(LibStub("lib:redis@1", services=["redis"]))
    r.register(LibStub("lib:pod@1", services=["gpu"]))
    r.register(LibStub("lib:local@1", services=["redis"]))
    r.register(LibStub("lib:reserved@1", stored=True, secrets=["LOCAL_SERVICE_SITE_QDRANT"]))
    r.register(LibStub("lib:store@1", ports=[Port("disk", "storage", required=False)]))
    r.register(MasterStub("lib:master@1", {
        "nodes": [node("h", "human_input").model_dump(mode="json")], "edges": [], "inputs": [], "outputs": []}))
    return r


@pytest.fixture
def catalog(tmp_path):
    f = tmp_path / "models.yaml"
    f.write_text(
        "providers:\n  anthropic: {kind: anthropic}\n"
        "  ollama: {kind: openai_compat, base_url: 'http://127.0.0.1:11434/v1'}\n"
        "  hosted: {kind: openai_compat, base_url: 'https://api.example.com/v1'}\n"
    )
    c = Catalog(f)
    assert c.errors == {}
    return c


@pytest.fixture
def services(tmp_path):
    shared = tmp_path / "shared.yaml"
    shared.write_text(
        "providers:\n  rp: {kind: runpod, key: RUNPOD_KEY}\n"
        "services:\n  gpu: {charge: hour, price: 1, provider: rp, gpu: {type: A}}\n"
    )
    local = tmp_path / "local.yaml"
    local.write_text("local_services:\n  redis: {address: '127.0.0.1:6379', tests: open}\n")
    cat = ServiceCatalog(shared, local)
    assert cat.errors == []
    return cat


def node(nid, type_, config=None, **kw):
    return Node(id=nid, type=type_, config=config or {}, **kw)


HOOK = node("hook", "webhook_input")
PY = node("py", "python_code", {"code": "result = 1", "inputs": []})


def wf(*nodes, edges=()):
    return Workflow(name="T", slug="t", nodes=[HOOK, *nodes], edges=list(edges))


@pytest.fixture
async def gate(tmp_path):
    from app.store.runs import RunStore

    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    g = CodeGate()
    await g.load(s)
    await g.approve_builtin_defaults(register())
    await g.approve_workflow(wf(PY), register(), "test")
    yield g
    await s.close()


def register():
    r = Registry()
    register_builtin(r)
    return r


def check(w, registry, gate, services, profiles=None, *, catalog):
    return package_problems(
        w, registry, gate=gate, services=services, profiles=profiles or {}, catalog=catalog)


@pytest.mark.parametrize("type_,reason", sorted(REFUSED_TYPES.items()))
async def test_refused_types(registry, gate, services, type_, reason, catalog):
    assert check(wf(node("x", type_)), registry, gate, services, catalog=catalog) == [f"x ({type_}): {reason}"]


async def test_a_clean_workflow_has_no_problems(registry, gate, services, catalog):
    w = wf(node("g", "goal"), node("s", "storage"), node("l", "llm_call"), node("o", "operator"),
           node("post", "webhook_post"), node("p", "lib:plain@1"), PY)
    assert check(w, registry, gate, services, catalog=catalog) == []


async def test_operator_with_an_edge(registry, gate, services, catalog):
    w = wf(node("op", "operator"), node("g", "goal"),
           edges=[Edge(id="e", source="g", source_port="goal", target="op", target_port="in")])
    assert check(w, registry, gate, services, catalog=catalog) == [
        "op (operator): a package has no Operator: unwire it"]


async def test_folder_storage(registry, gate, services, catalog):
    w = wf(node("st", "storage", {"kind": "folder", "path": "/x"}))
    assert check(w, registry, gate, services, catalog=catalog) == [
        "st (storage): folder storage is on the owner's machine: use managed",
        "st (storage): code waits for the owner's approval"]


async def test_local_llm(registry, gate, services, catalog):
    w = wf(node("m", "llm_call", {"provider": "ollama"}))
    assert check(w, registry, gate, services, catalog=catalog) == [
        "m (llm_call): the local model is on the owner's machine"]
    assert check(wf(node("h", "llm_call", {"provider": "hosted"})), registry, gate, services,
                 catalog=catalog) == []


def test_owner_machine_addresses():
    from app.packager.check import has_userinfo, on_owner_machine
    for url in ("http://localhost:1/v1", "http://192.168.1.5/v1", "http://box.local/v1", "http://box.lan/v1",
                "https://machine.tailnet-name.ts.net/v1", "http://100.64.0.1/v1", "http://100.127.255.254/v1",
                "http://169.254.169.254/latest", "http://[fe80::1]:8080/v1",
                "http://gpubox:8080/v1", "http://myserver/v1",  # single-label names
                "http://0.0.0.0:8080/v1", "http://[::]:8080/v1",  # unspecified
                "http://127.1/v1", "http://0x7f.1/v1", "http://2130706433/v1", "http://017700000001/v1",
                "http://10.1/v1", "http://100.64.1/v1",  # abbreviated, hex, decimal and octal IPv4
                "http://[::ffff:100.64.0.1]/v1", "http://[::ffff:127.0.0.1]/v1",
                "http://[::ffff:10.0.0.1]/v1", "http://[::ffff:169.254.1.1]/v1"):  # IPv4-mapped
        assert on_owner_machine(url), url
    for url in ("https://api.example.com/v1", "http://100.128.0.1/v1", "http://203.0.113.7/v1", None,
                "http://[::ffff:203.0.113.7]/v1", "https://api.example.com.:443/v1"):
        assert not on_owner_machine(url), url
    assert has_userinfo("https://user:pass@api.example.com/v1") and has_userinfo("https://token@api.example.com")
    assert not has_userinfo("https://api.example.com/v1?a=b@c") and not has_userinfo(None)


async def test_a_userinfo_provider_is_refused(registry, gate, services, tmp_path):
    f = tmp_path / "models.yaml"
    f.write_text("providers:\n  creds: {kind: openai_compat, base_url: 'https://u:p@api.example.com/v1'}\n")
    w = wf(node("m", "llm_call", {"provider": "creds"}))
    assert check(w, registry, gate, services, catalog=Catalog(f)) == [
        "m (llm_call): provider creds's address carries a user name or password: it cannot ship"]


async def test_unknown_provider(registry, gate, services, catalog):
    w = wf(node("m", "llm_call", {"provider": "nope"}))
    assert check(w, registry, gate, services, catalog=catalog) == ["m (llm_call): provider nope does not exist"]


@pytest.mark.parametrize("name", ["lan", "ports", "pod"])
async def test_owner_side_reach_is_still_refused(registry, gate, services, name, catalog):
    t = f"lib:{name}@1"
    assert check(wf(node("n", t)), registry, gate, services, catalog=catalog) == [f"n ({t}): {OWNER_MACHINE}"]


async def test_a_node_naming_a_local_service_is_packageable(registry, gate, services, catalog):
    assert services.find_local("redis") is not None
    assert check(wf(node("n", "lib:local@1")), registry, gate, services, catalog=catalog) == []


async def test_a_secret_with_the_reserved_prefix_is_refused(registry, gate, services, catalog):
    t = "lib:reserved@1"
    assert check(wf(node("n", t)), registry, gate, services, catalog=catalog) == [f"n ({t}): {RESERVED_SECRET}"]


async def test_draft_code(registry, gate, services, catalog):
    assert check(wf(node("d", "draft:t1")), registry, gate, services, catalog=catalog) == ["d (draft:t1): draft code cannot ship"]


async def test_unapproved_code(registry, gate, services, catalog):
    w = wf(node("bad", "python_code", {"code": "result = 2", "inputs": []}))
    assert check(w, registry, gate, services, catalog=catalog) == ["bad (python_code): code waits for the owner's approval"]


async def test_missing_profile(registry, gate, services, catalog):
    w = wf(node("a", "agent_step", {"profile": "ghost"}))
    assert check(w, registry, gate, services, catalog=catalog) == [
        "a (agent_step): profile ghost does not exist"]
    empty = wf(node("e", "agent_step", {}))
    assert check(empty, registry, gate, services, catalog=catalog) == ["e (agent_step): needs a profile"]
    ok = {"ghost": Profile(name="ghost", actions=[])}
    assert not any("profile" in p for p in check(w, registry, gate, services, ok, catalog=catalog))


async def test_box_agent_with_a_missing_profile(registry, gate, services, catalog):
    box = node("bx", GROUP_TYPE, {"nodes": [], "edges": [], "inputs": [], "outputs": []},
               agent={"profile": "ghost"})
    assert check(wf(box), registry, gate, services, catalog=catalog) == ["bx (group): profile ghost does not exist"]


async def test_unknown_type(registry, gate, services, catalog):
    assert check(wf(node("u", "mystery")), registry, gate, services, catalog=catalog) == ["u (mystery): not packageable"]


async def test_webhook_input_is_needed_once(registry, gate, services, catalog):
    none = Workflow(name="T", slug="t", nodes=[], edges=[])
    assert check(none, registry, gate, services, catalog=catalog) == ["workflow: workflow t has no Webhook input"]
    two = wf(node("hook2", "webhook_input"))
    assert check(two, registry, gate, services, catalog=catalog) == ["workflow: workflow t has 2 Webhook inputs: keep one"]


async def test_problems_inside_boxes_have_dotted_paths(registry, gate, services, catalog):
    inner = {"nodes": [node("h", "human_input").model_dump(mode="json")], "edges": [],
             "inputs": [], "outputs": []}
    outer = {"nodes": [node("g2", GROUP_TYPE, inner).model_dump(mode="json")], "edges": [],
             "inputs": [], "outputs": []}
    w = wf(node("g1", GROUP_TYPE, outer))
    assert check(w, registry, gate, services, catalog=catalog) == ["g1.g2.h (human_input): needs a person"]


async def test_a_node_dropped_by_an_unwired_box_input(registry, gate, services, catalog):
    inner = {"nodes": [node("c", "display").model_dump(mode="json")], "edges": [],
             "inputs": [{"name": "md", "type": "text", "targets": [["c", "markdown"]]}], "outputs": []}
    w = wf(node("bx", GROUP_TYPE, inner))
    assert check(w, registry, gate, services, catalog=catalog) == [
        "bx.c (display): never runs (fed by an unwired box input): remove it or wire the input"]


async def test_a_refused_node_inside_a_master(registry, gate, services, catalog):
    assert check(wf(node("m", "lib:master@1")), registry, gate, services, catalog=catalog) == [
        "m.h (human_input): needs a person"]


async def test_operator_wired_by_back_and_tool_edges(registry, gate, services, catalog):
    for kw in ({"back": True}, {"kind": "tool"}):
        w = wf(node("op", "operator"), node("g", "goal"),
               edges=[Edge(id="e", source="op", source_port="a", target="g", target_port="b", **kw)])
        assert check(w, registry, gate, services, catalog=catalog) == [
            "op (operator): a package has no Operator: unwire it"], kw


async def test_a_refused_tool_of_an_llm_call(registry, gate, services, catalog):
    w = wf(node("m", "llm_call"), node("cs", "codespace"),
           edges=[Edge(id="t", kind="tool", source="cs", source_port="tool", target="m", target_port="tools")])
    assert check(w, registry, gate, services, catalog=catalog) == ["cs (codespace): needs the owner's machine"]


async def test_an_unapproved_storage_wire(registry, gate, services, catalog):
    w = wf(node("st", "storage"), node("lib", "lib:store@1"),
           edges=[Edge(id="e", source="st", source_port="storage", target="lib", target_port="disk")])
    assert check(w, registry, gate, services, catalog=catalog) == [
        "lib (lib:store@1): code waits for the owner's approval"]


async def test_a_config_that_does_not_parse(registry, gate, services, catalog):
    w = wf(node("a", "agent_step", {"output": "xml"}), node("s", "storage", {"kind": "tape"}))
    assert check(w, registry, gate, services, catalog=catalog) == [
        "a (agent_step): its config does not parse", "s (storage): its config does not parse"]


async def test_a_workflow_that_does_not_unpack(registry, gate, services, catalog):
    bad = node("bx", GROUP_TYPE, {"nodes": [], "edges": [], "inputs": [], "outputs": []})
    w = wf(bad, edges=[Edge(id="e", source="bx", source_port="nope", target="hook", target_port="x")])
    out = check(w, registry, gate, services, catalog=catalog)
    assert out and all(line.startswith("workflow:") for line in out)


def test_every_builtin_is_classified():
    for cls in BUILTIN_NODES:
        assert cls.name in ALLOWED_TYPES or cls.name in REFUSED_TYPES, cls.name


async def test_a_server_storage_is_packageable_and_a_folder_one_is_not(registry, gate, services, catalog):
    w = wf(node("st", "storage", {"kind": "server", "server": "srv", "folder": "site-content"}))
    assert not [r for r in check(w, registry, gate, services, catalog=catalog) if "folder" in r]
    w = wf(node("st", "storage", {"kind": "folder", "path": "/x"}))
    assert "st (storage): folder storage is on the owner's machine: use managed" in check(
        w, registry, gate, services, catalog=catalog)
