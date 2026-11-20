from pydantic import BaseModel

from app.engine.graph import Node, Workflow
from app.engine.paid import paid_nodes
from app.nodes.base import NodeType
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog


class _Cfg(BaseModel):
    pass


class _Svc(NodeType):
    family = "library"
    title = "svc"
    Config = _Cfg
    name = "lib_svc"
    services = ("pdf-parse",)


def _env(tmp_path):
    models = tmp_path / "models.yaml"
    models.write_text(
        "providers:\n  cloud: {kind: openai_compat, base_url: https://example.invalid/v1}\n"
        "  here: {kind: openai_compat, base_url: http://localhost:1/v1}\n"
        "models:\n  - {id: priced, provider: cloud, input_per_m: 1, output_per_m: 2}\n"
        "  - {id: free, provider: here}\n"
    )
    reg = Registry()
    register_builtin(reg)
    reg.register(_Svc())
    return reg, Catalog(models), ServiceCatalog(tmp_path / "s.yaml", tmp_path / "l.yaml")


def _wf(*nodes):
    return Workflow(name="F", slug="f", nodes=list(nodes), edges=[])


def _paid(tmp_path, *nodes):
    reg, cat, svc = _env(tmp_path)
    return paid_nodes(_wf(*nodes), reg, cat, svc)


def test_paid_nodes_lists_image_edit(tmp_path):
    assert _paid(tmp_path, Node(id="i", type="image_edit")) == ["i"]


def test_paid_nodes_skips_text(tmp_path):
    assert _paid(tmp_path, Node(id="t", type="text")) == []


def test_paid_nodes_llm_with_priced_model(tmp_path):
    n = Node(id="l", type="llm_call", config={"provider": "cloud", "model": "priced"})
    assert _paid(tmp_path, n) == ["l"]


def test_paid_nodes_llm_with_unpriced_model(tmp_path):
    n = Node(id="l", type="llm_call", config={"provider": "here", "model": "free"})
    unknown = Node(id="u", type="llm_call", config={"provider": "nope", "model": "x"})
    assert _paid(tmp_path, n, unknown) == []


def test_paid_nodes_library_node_with_service(tmp_path):
    assert _paid(tmp_path, Node(id="p", type="lib_svc")) == ["p"]


class _LocalOnly(NodeType):
    family = "library"
    title = "local"
    Config = _Cfg
    name = "lib_local"
    services = ("redis",)


class _LocalAndPaid(NodeType):
    family = "library"
    title = "mixed"
    Config = _Cfg
    name = "lib_mixed"
    services = ("redis", "pdf-parse")


def _local_env(tmp_path):
    reg, cat, _ = _env(tmp_path)
    reg.register(_LocalOnly())
    reg.register(_LocalAndPaid())
    (tmp_path / "l.yaml").write_text("local_services:\n  redis:\n    address: '127.0.0.1:6379'\n    tests: open\n")
    svc = ServiceCatalog(tmp_path / "s.yaml", tmp_path / "l.yaml")
    assert svc.errors == [] and svc.find_local("redis") is not None
    return reg, cat, svc


def test_a_node_using_only_local_services_is_not_paid(tmp_path):
    reg, cat, svc = _local_env(tmp_path)
    nodes = [Node(id="r", type="lib_local"), Node(id="m", type="lib_mixed")]
    assert paid_nodes(_wf(*nodes), reg, cat, svc) == ["m"]


def test_the_palette_says_a_local_only_node_spends_nothing(tmp_path):
    reg, _, svc = _local_env(tmp_path)
    rows = {row["name"]: row for row in reg.export(svc)}
    assert rows["lib_local"]["spends_money"] is False
    assert rows["lib_mixed"]["spends_money"] is True
    assert rows["lib_svc"]["spends_money"] is True


def _grouped(reg, wf, ids):
    from app.engine.boxes import group

    return group(wf, ids, reg)


def test_a_priced_llm_call_inside_a_group_counts_as_the_box(tmp_path):
    reg, cat, svc = _env(tmp_path)
    llm = Node(id="l", type="llm_call", config={"provider": "cloud", "model": "priced"})
    wf, box = _grouped(reg, _wf(llm, Node(id="t", type="text")), ["l", "t"])
    assert paid_nodes(wf, reg, cat, svc) == [box]


def test_a_paid_node_in_a_nested_group_counts_as_the_outer_box(tmp_path):
    reg, cat, svc = _env(tmp_path)
    llm = Node(id="l", type="llm_call", config={"provider": "cloud", "model": "priced"})
    wf, inner = _grouped(reg, _wf(llm, Node(id="t", type="text"), Node(id="u", type="text")), ["l", "t"])
    wf, outer = _grouped(reg, wf, [inner, "u"])
    assert paid_nodes(wf, reg, cat, svc) == [outer]


def test_a_free_group_is_not_paid(tmp_path):
    reg, cat, svc = _env(tmp_path)
    wf, _ = _grouped(reg, _wf(Node(id="t", type="text"), Node(id="u", type="text")), ["t", "u"])
    assert paid_nodes(wf, reg, cat, svc) == []


def test_a_box_that_does_not_unpack_counts_as_paid(tmp_path):
    reg, cat, svc = _env(tmp_path)
    broken = Node(id="b", type="group", config={"nodes": "not a list"})
    assert paid_nodes(_wf(broken, Node(id="i", type="image_edit")), reg, cat, svc) == ["b", "i"]
