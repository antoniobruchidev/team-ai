"""GET /api/library/registry and the registry keys on the library and node exports."""

import sys

import pytest

from app.library.registry_index import Entry
from tests.library.passed_test import passed_test_id

_WHY = "because the owner asked for this and it cannot be done with the nodes that exist today. " * 3
_CASE = {"why": _WHY, "reach": "https://example.com", "effect": "read"}


def _spec(name, title=None):
    return {"name": name, "title": title or name.title(), "description": f"{name} node", "effect": "read",
            "inputs": [], "outputs": [{"name": "out", "type": "text"}], "code": "out = 'x'"}


class _NoEnvs:
    async def ensure(self, packages):
        return sys.executable

    def purge(self, keep):
        pass


@pytest.fixture
def reg(client):
    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    return client


def _publish(client, name, **kw):
    r = client.post("/api/library", json={**_spec(name), **kw})
    assert r.status_code == 201, r.text


def _assign(client, name, family, variant, description="Does things."):
    client.app.state.registry_index.apply({name: Entry(family=family, variant=variant)}, {family: description})


def _registry(client):
    r = client.get("/api/library/registry")
    assert r.status_code == 200, r.text
    return r.json()["families"]


def test_registry_route_groups_by_family(reg):
    _publish(reg, "comfy")
    _publish(reg, "comfy")  # version 2
    _publish(reg, "flux")
    _publish(reg, "tts")
    _assign(reg, "comfy", "image-render", "comfyui", "Renders images.")
    _assign(reg, "flux", "image-render", "flux", "Renders images.")
    _assign(reg, "tts", "audio", "speech", "Makes sound.")
    fams = _registry(reg)
    assert [f["family"] for f in fams] == ["audio", "image-render"]
    image = fams[1]
    assert image["description"] == "Renders images."
    assert [v["variant"] for v in image["variants"]] == ["comfyui", "flux"]
    comfy = image["variants"][0]
    assert comfy["name"] == "comfy"
    assert [v["version"] for v in comfy["versions"]] == [2, 1]
    top = comfy["versions"][0]
    assert top["type"] == "lib:comfy@2" and top["title"] == "Comfy"
    assert top["registry_name"] == "image-render[comfyui][v2]"
    assert top["description"] == "comfy node" and isinstance(top["approved_at"], float)
    assert top["why"] is None  # the owner published it: no proposal


def test_registry_route_lists_unsorted_last(reg):
    _publish(reg, "zed")
    _publish(reg, "alpha")
    _publish(reg, "sorted")
    _assign(reg, "sorted", "zzz-family", "one")
    fams = _registry(reg)
    assert [f["family"] for f in fams] == ["zzz-family", "unsorted"]
    unsorted = fams[-1]
    assert unsorted["description"] == "Library nodes not sorted into a family yet"
    assert [(v["variant"], v["name"]) for v in unsorted["variants"]] == [("alpha", "alpha"), ("zed", "zed")]
    assert unsorted["variants"][0]["versions"][0]["registry_name"] == "unsorted[alpha][v1]"


def test_registry_route_operator_sees_only_own_why(reg, operator):
    pair = {"family": "text-tools", "variant": "mine", "family_description": "Text."}
    r = operator.post("/api/workflows/flow/proposals", json={
        "kind": "node", "case": _CASE, "spec": _spec("mine"), **pair,
        "test_id": passed_test_id(operator, "flow", _spec("mine"))})
    assert r.status_code in (200, 201), r.text
    assert reg.post(f"/api/proposals/{r.json()['id']}/approve").status_code == 200
    other = OperatorFor(reg, "other")
    assert _version(registry_of(reg), "mine")["why"] == _WHY
    assert _version(registry_of(operator), "mine")["why"] == _WHY
    assert _version(registry_of(other), "mine")["why"] is None


def registry_of(who):
    r = who.get("/api/library/registry")
    assert r.status_code == 200, r.text
    return r.json()["families"]


def _version(families, name):
    return next(v for f in families for var in f["variants"] if var["name"] == name for v in var["versions"])


def OperatorFor(client, slug):
    from tests.conftest import OperatorClient
    return OperatorClient(client, slug)


def test_nodes_export_has_registry_name(reg):
    _publish(reg, "comfy")

    def lib():
        [n] = [n for n in reg.get("/api/nodes").json() if (n.get("library") or {}).get("name") == "comfy"]
        return n["library"]

    assert lib()["registry_name"] == "unsorted[comfy][v1]" and lib()["family"] is None
    _assign(reg, "comfy", "image-render", "comfyui", "Renders images.")
    assert lib()["registry_name"] == "image-render[comfyui][v1]"
    assert (lib()["family"], lib()["variant"]) == ("image-render", "comfyui")
    [row] = reg.get("/api/library").json()
    assert row["registry_name"] == "image-render[comfyui][v1]" and row["family"] == "image-render"


def test_deleting_the_last_version_removes_the_entry(reg):
    _publish(reg, "comfy")
    _publish(reg, "comfy")
    _assign(reg, "comfy", "image-render", "comfyui")
    index = reg.app.state.registry_index
    assert reg.delete("/api/library/comfy/2").status_code == 204
    assert index.entry("comfy") == Entry(family="image-render", variant="comfyui")
    assert reg.delete("/api/library/comfy/1").status_code == 204
    assert index.entry("comfy") is None
    assert index.families() == {}  # its last variant is gone, so the family goes too


def test_a_family_stays_while_another_variant_uses_it(reg):
    _publish(reg, "comfy")
    _publish(reg, "flux")
    _assign(reg, "comfy", "image-render", "comfyui")
    _assign(reg, "flux", "image-render", "flux")
    index = reg.app.state.registry_index
    assert reg.delete("/api/library/comfy/1").status_code == 204
    assert index.entry("comfy") is None
    assert "image-render" in index.families()
    assert reg.delete("/api/library/flux/1").status_code == 204
    assert index.families() == {}
