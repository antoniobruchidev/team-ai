"""unpriced(): what a workflow uses that can cost money but has no price, so a budget cannot see it."""

from pydantic import BaseModel

from app.engine.graph import Node, Workflow
from app.engine.paid import Unpriced, unpriced
from app.nodes.base import NodeType
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog


class _Cfg(BaseModel):
    pass


def _type(name: str, *services: str) -> NodeType:
    cls = type(name, (NodeType,), {"family": "library", "title": name, "Config": _Cfg, "name": name,
                                   "services": tuple(services)})
    return cls()


MODELS = (
    "providers:\n"
    "  cloud: {kind: openai_compat, base_url: https://example.invalid/v1}\n"
    "  here: {kind: openai_compat, base_url: http://localhost:1/v1}\n"
    "  fake: {kind: fake}\n"
    "models:\n"
    "  - {id: priced, provider: cloud, input_per_m: 1, output_per_m: 2}\n"
    "  - {id: free, provider: cloud}\n"
    "  - {id: mine, provider: here}\n"
    "  - {id: kontext, provider: together, per_image: 0.04}\n"
    "  - {id: unpriced-image, provider: together}\n"
    "  - {id: gratis, provider: cloud, free: true}\n"
    "  - {id: gratis-image, provider: together, free: true}\n"
)
SERVICES = (
    "services:\n"
    "  pdf-parse: {charge: unit, unit: page, price: 1.5}\n"
    "  ocr: {charge: unit, unit: page}\n"
    "  zero: {charge: unit, unit: page, price: 0}\n"
)
LOCAL = "local_services:\n  redis:\n    address: '127.0.0.1:6379'\n    tests: open\n"


def _env(tmp_path):
    (tmp_path / "models.yaml").write_text(MODELS)
    (tmp_path / "s.yaml").write_text(SERVICES)
    (tmp_path / "l.yaml").write_text(LOCAL)
    reg = Registry()
    register_builtin(reg)
    reg.register(_type("lib_priced", "pdf-parse"))
    reg.register(_type("lib_unpriced", "ocr"))
    reg.register(_type("lib_missing", "nowhere"))
    reg.register(_type("lib_local", "redis"))
    reg.register(_type("lib_zero", "zero"))
    reg.register(_type("lib_mixed", "redis", "ocr", "pdf-parse", "nowhere"))
    svc = ServiceCatalog(tmp_path / "s.yaml", tmp_path / "l.yaml")
    assert svc.errors == [] and svc.find_local("redis") is not None
    return reg, Catalog(tmp_path / "models.yaml"), svc


def _wf(*nodes):
    return Workflow(name="F", slug="f", nodes=list(nodes), edges=[])


def _unpriced(tmp_path, *nodes):
    reg, cat, svc = _env(tmp_path)
    return unpriced(_wf(*nodes), reg, cat, svc)


def test_a_priced_service_is_not_listed(tmp_path):
    assert _unpriced(tmp_path, Node(id="p", type="lib_priced")) == []


def test_a_service_priced_at_zero_is_not_listed(tmp_path):
    assert _unpriced(tmp_path, Node(id="z", type="lib_zero")) == []


def test_a_service_with_no_price_is_listed(tmp_path):
    assert _unpriced(tmp_path, Node(id="o", type="lib_unpriced")) == [Unpriced("o", "service", "ocr")]


def test_a_service_missing_from_the_catalog_is_listed(tmp_path):
    assert _unpriced(tmp_path, Node(id="m", type="lib_missing")) == [Unpriced("m", "service", "nowhere")]


def test_a_local_service_is_never_listed(tmp_path):
    assert _unpriced(tmp_path, Node(id="r", type="lib_local")) == []
    assert _unpriced(tmp_path, Node(id="x", type="lib_mixed")) == [
        Unpriced("x", "service", "ocr"), Unpriced("x", "service", "nowhere")]


def test_a_cloud_model_with_no_price_is_listed(tmp_path):
    free = Node(id="l", type="llm_call", config={"provider": "cloud", "model": "free"})
    unknown_model = Node(id="u", type="llm_call", config={"provider": "cloud", "model": "nope"})
    unknown_provider = Node(id="v", type="llm_call", config={"provider": "elsewhere", "model": "x"})
    priced = Node(id="p", type="llm_call", config={"provider": "cloud", "model": "priced"})
    assert _unpriced(tmp_path, free, unknown_model, unknown_provider, priced) == [
        Unpriced("l", "model", "cloud/free"), Unpriced("u", "model", "cloud/nope"),
        Unpriced("v", "model", "elsewhere/x")]


def test_a_local_model_is_never_listed(tmp_path):
    mine = Node(id="m", type="llm_call", config={"provider": "here", "model": "mine"})
    unknown_here = Node(id="u", type="llm_call", config={"provider": "here", "model": "not-listed"})
    fake = Node(id="f", type="llm_call", config={"provider": "fake", "model": "fake-echo"})
    assert _unpriced(tmp_path, mine, unknown_here, fake) == []


def test_a_priced_media_model_is_not_listed(tmp_path):
    priced = Node(id="i", type="image_edit", config={"provider": "together", "model": "kontext"})
    unpriced_img = Node(id="j", type="image_edit", config={"provider": "together", "model": "unpriced-image"})
    overridden = Node(id="k", type="image_edit",
                      config={"provider": "together", "model": "unpriced-image", "price_per_image": 0.05})
    video = Node(id="v", type="video_render", config={"provider": "seedance"})
    assert _unpriced(tmp_path, priced, unpriced_img, overridden, video) == [
        Unpriced("j", "model", "together/unpriced-image"),
        Unpriced("v", "model", "together/ByteDance/Seedance-2.5")]


def test_a_free_cloud_model_is_not_listed_unpriced(tmp_path):
    llm = Node(id="l", type="llm_call", config={"provider": "cloud", "model": "gratis"})
    img = Node(id="i", type="image_edit", config={"provider": "together", "model": "gratis-image"})
    assert _unpriced(tmp_path, llm, img) == []


def test_a_free_cloud_model_is_not_a_paid_node(tmp_path):
    from app.engine.paid import paid_nodes

    reg, cat, svc = _env(tmp_path)
    llm = Node(id="l", type="llm_call", config={"provider": "cloud", "model": "gratis"})
    assert paid_nodes(_wf(llm), reg, cat, svc) == []


def _grouped(reg, wf, ids):
    from app.engine.boxes import group

    return group(wf, ids, reg)


def test_a_node_inside_a_box_is_listed_by_the_box(tmp_path):
    reg, cat, svc = _env(tmp_path)
    wf, inner = _grouped(reg, _wf(Node(id="o", type="lib_unpriced"), Node(id="t", type="text"),
                                  Node(id="u", type="text")), ["o", "t"])
    wf, outer = _grouped(reg, wf, [inner, "u"])
    assert unpriced(wf, reg, cat, svc) == [Unpriced(outer, "service", "ocr")]


def test_a_box_that_does_not_unpack_lists_nothing(tmp_path):
    reg, cat, svc = _env(tmp_path)
    broken = Node(id="b", type="group", config={"nodes": "not a list"})
    assert unpriced(_wf(broken, Node(id="o", type="lib_unpriced")), reg, cat, svc) == []


def test_no_duplicates_and_node_order(tmp_path):
    reg, cat, svc = _env(tmp_path)
    wf, box = _grouped(reg, _wf(Node(id="z", type="lib_missing"), Node(id="a", type="lib_unpriced"),
                                Node(id="b", type="lib_unpriced"), Node(id="t", type="text")), ["a", "b"])
    wf.nodes.append(Node(id="y", type="nobody-knows"))
    wf.nodes.append(Node(id="c", type="lib_unpriced"))
    assert unpriced(wf, reg, cat, svc) == [
        Unpriced("z", "service", "nowhere"), Unpriced(box, "service", "ocr"), Unpriced("c", "service", "ocr")]
