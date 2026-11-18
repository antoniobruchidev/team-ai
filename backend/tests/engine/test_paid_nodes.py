from app.engine.graph import Node, Workflow
from app.engine.paid import paid_nodes
from app.nodes.base import NodeType
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog


class _Svc(NodeType):
    family = "library"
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
