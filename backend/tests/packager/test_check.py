from types import SimpleNamespace

import pytest

from app.agents.profiles import Profile
from app.engine.boxes import GROUP_TYPE
from app.engine.codegate import CodeGate, code_hash
from app.engine.graph import Edge, Node, Workflow
from app.nodes.base import NodeType, Port
from app.nodes.builtin import BUILTIN_NODES, register_builtin
from app.nodes.registry import Registry
from app.packager.check import ALLOWED_TYPES, REFUSED_TYPES, package_problems
from app.services.catalog import ServiceCatalog
from tests.library.test_spec import make


class LibStub(NodeType):
    family = "library"
    inputs: list = []
    outputs: list = []

    def __init__(self, name, **spec):
        self.name = name
        self.version = SimpleNamespace(spec=make(**spec))


@pytest.fixture
def registry():
    r = Registry()
    register_builtin(r)
    r.register(LibStub("lib:plain@1"))
    r.register(LibStub("lib:lan@1", network=True, lan=True))
    r.register(LibStub("lib:ports@1", network=True, host_ports=[5432]))
    r.register(LibStub("lib:redis@1", services=["redis"]))
    r.register(LibStub("lib:pod@1", services=["gpu"]))
    return r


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


def check(w, registry, gate, services, profiles=None):
    return package_problems(w, registry, gate=gate, services=services, profiles=profiles or {})


@pytest.mark.parametrize("type_,reason", sorted(REFUSED_TYPES.items()))
async def test_refused_types(registry, gate, services, type_, reason):
    assert check(wf(node("x", type_)), registry, gate, services) == [f"x ({type_}): {reason}"]


async def test_a_clean_workflow_has_no_problems(registry, gate, services):
    w = wf(node("g", "goal"), node("s", "storage"), node("l", "llm_call"), node("o", "operator"),
           node("post", "webhook_post"), node("p", "lib:plain@1"), PY)
    assert check(w, registry, gate, services) == []


async def test_operator_with_an_edge(registry, gate, services):
    w = wf(node("op", "operator"), node("g", "goal"),
           edges=[Edge(id="e", source="g", source_port="goal", target="op", target_port="in")])
    assert "op (operator): a package has no Operator: unwire it" in check(w, registry, gate, services)


async def test_folder_storage(registry, gate, services):
    w = wf(node("st", "storage", {"kind": "folder", "path": "/x"}))
    # its folder text is also unapproved, which is a second line
    assert "st (storage): folder storage is on the owner's machine: use managed" in check(
        w, registry, gate, services)


async def test_local_llm(registry, gate, services):
    w = wf(node("m", "llm_call", {"provider": "local"}))
    assert check(w, registry, gate, services) == ["m (llm_call): the local model is on the owner's machine"]


@pytest.mark.parametrize("name", ["lan", "ports", "redis", "pod"])
async def test_library_nodes_that_reach_the_owner(registry, gate, services, name):
    t = f"lib:{name}@1"
    assert check(wf(node("n", t)), registry, gate, services) == [
        f"n ({t}): reaches the owner's machine or pods"]


async def test_draft_code(registry, gate, services):
    assert check(wf(node("d", "draft:t1")), registry, gate, services) == ["d (draft:t1): draft code cannot ship"]


async def test_unapproved_code(registry, gate, services):
    w = wf(node("bad", "python_code", {"code": "result = 2", "inputs": []}))
    assert check(w, registry, gate, services) == ["bad (python_code): code waits for the owner's approval"]


async def test_missing_profile(registry, gate, services):
    w = wf(node("a", "agent_step", {"profile": "ghost"}))
    assert "a (agent_step): profile ghost does not exist" in check(w, registry, gate, services)
    ok = {"ghost": Profile(name="ghost", actions=[])}
    assert not any("profile" in p for p in check(w, registry, gate, services, ok))


async def test_box_agent_with_a_missing_profile(registry, gate, services):
    box = node("bx", GROUP_TYPE, {"nodes": [], "edges": [], "inputs": [], "outputs": []},
               agent={"profile": "ghost"})
    assert check(wf(box), registry, gate, services) == ["bx (group): profile ghost does not exist"]


async def test_unknown_type(registry, gate, services):
    assert check(wf(node("u", "mystery")), registry, gate, services) == ["u (mystery): not packageable"]


async def test_webhook_input_is_needed_once(registry, gate, services):
    none = Workflow(name="T", slug="t", nodes=[], edges=[])
    assert check(none, registry, gate, services) == ["workflow: workflow t has no Webhook input"]
    two = wf(node("hook2", "webhook_input"))
    assert check(two, registry, gate, services) == ["workflow: workflow t has 2 Webhook inputs: keep one"]


async def test_problems_inside_boxes_have_dotted_paths(registry, gate, services):
    inner = {"nodes": [node("h", "human_input").model_dump(mode="json")], "edges": [],
             "inputs": [], "outputs": []}
    outer = {"nodes": [node("g2", GROUP_TYPE, inner).model_dump(mode="json")], "edges": [],
             "inputs": [], "outputs": []}
    w = wf(node("g1", GROUP_TYPE, outer))
    assert check(w, registry, gate, services) == ["g1.g2.h (human_input): needs a person"]


def test_every_builtin_is_classified():
    for cls in BUILTIN_NODES:
        assert cls.name in ALLOWED_TYPES or cls.name in REFUSED_TYPES, cls.name
