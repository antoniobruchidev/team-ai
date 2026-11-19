"""Node proposals name a registry family and variant; approval writes them to the index."""

import json

import pytest

from app.library.registry_index import Entry

_WHY = "because the owner asked for this and it cannot be done with the nodes that exist today. " * 3
_CASE = {"why": _WHY, "reach": "https://example.com", "effect": "read"}
_SPEC = {
    "name": "picker", "title": "Picker", "description": "picks a template", "effect": "read",
    "inputs": [], "outputs": [{"name": "out", "type": "text"}], "code": "out = 'x'",
}
_PAIR = {"family": "template-picker", "variant": "runpod", "family_description": "Picks a pod template."}


class _NoEnvs:
    async def ensure(self, packages):
        import sys
        return sys.executable

    def purge(self, keep):
        pass


@pytest.fixture
def reg_client(client):
    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    return client


def _node(operator, name="picker", **kw):
    return operator.post("/api/workflows/flow/proposals",
                         json={"kind": "node", "case": _CASE, "spec": {**_SPEC, "name": name}, **kw})


def _row(client, pid):
    return client.get(f"/api/proposals/{pid}").json()


def _approve(client, pid):
    r = client.post(f"/api/proposals/{pid}/approve")
    assert r.status_code == 200, r.text
    return _row(client, pid)


def _index(client):
    return client.app.state.registry_index


def _page(client):
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    return page["text"]


def test_new_node_without_family_refused(reg_client, operator):
    r = _node(operator)
    assert r.status_code == 422
    assert "family and variant" in r.json()["detail"]


def test_family_without_variant_refused(reg_client, operator):
    assert _node(operator, family="template-picker", family_description="d").status_code == 422


def test_bad_slug_and_unsorted_refused(reg_client, operator):
    assert _node(operator, **{**_PAIR, "family": "Not A Slug"}).status_code == 422
    assert _node(operator, **{**_PAIR, "family": "unsorted"}).status_code == 422


def test_new_family_without_description_refused(reg_client, operator):
    r = _node(operator, family="template-picker", variant="runpod")
    assert r.status_code == 422
    assert "needs a description" in r.json()["detail"]


def test_pair_taken_refused_at_submit(reg_client, operator):
    _index(reg_client).apply({"runpod": Entry(family="image-render", variant="comfyui")},
                             {"image-render": "Renders images."})
    r = _node(operator, name="other", family="image-render", variant="comfyui")
    assert r.status_code == 422
    assert "already" in r.json()["detail"]


def test_approve_writes_the_entry(reg_client, operator):
    pid = _node(operator, **_PAIR).json()["id"]
    assert _approve(reg_client, pid)["status"] == "approved"
    assert _index(reg_client).entry("picker") == Entry(family="template-picker", variant="runpod")
    assert _index(reg_client).families() == {"template-picker": "Picks a pod template."}


def test_existing_family_keeps_its_description(reg_client, operator):
    _index(reg_client).apply({}, {"template-picker": "The owner's words."})
    pid = _node(operator, **{**_PAIR, "family_description": "Rewritten."}).json()["id"]
    assert _approve(reg_client, pid)["status"] == "approved"
    assert _index(reg_client).families() == {"template-picker": "The owner's words."}


def test_second_claim_fails_at_approval(reg_client, operator):
    first = _node(operator, name="picker", **_PAIR).json()["id"]
    second = _node(operator, name="picker-two", **_PAIR).json()["id"]
    assert _approve(reg_client, first)["status"] == "approved"
    row = _approve(reg_client, second)
    assert row["status"] == "failed"
    assert "already" in row["error"]
    assert reg_client.app.state.library.latest("picker-two") is None
    assert _index(reg_client).entry("picker-two") is None


def test_reapprove_after_crash_writes_missing_entry(reg_client, operator):
    pid = _node(operator, **_PAIR).json()["id"]
    _approve(reg_client, pid)
    index = _index(reg_client)
    raw = json.loads(index.path.read_text())
    del raw["entries"]["picker"]
    index.path.write_text(json.dumps(raw))
    assert index.entry("picker") is None
    proposals = reg_client.app.state.proposals
    row = reg_client.portal.call(proposals.get, pid)
    reg_client.portal.call(proposals._apply, row)
    assert index.entry("picker") == Entry(family="template-picker", variant="runpod")
    assert [v.version for v in reg_client.app.state.library.versions() if v.spec.name == "picker"] == [1]


def test_replaces_with_other_family_refused(reg_client, operator):
    _approve(reg_client, _node(operator, **_PAIR).json()["id"])
    r = _node(operator, replaces=1, family="image-render", variant="runpod", family_description="Renders.")
    assert r.status_code == 422
    assert "already" in r.json()["detail"]


def test_replaces_without_family_keeps_entry(reg_client, operator):
    _approve(reg_client, _node(operator, **_PAIR).json()["id"])
    pid = _node(operator, replaces=1).json()["id"]
    assert "Registry: template-picker[runpod][v2]." in _page(reg_client)
    assert _approve(reg_client, pid)["status"] == "approved"
    assert reg_client.app.state.library.latest("picker").version == 2
    assert _index(reg_client).entry("picker") == Entry(family="template-picker", variant="runpod")


def test_unsorted_name_replaced_without_family(reg_client, operator):
    """A name the index does not know (published before the registry) stays unsorted."""
    _approve(reg_client, _node(operator, **_PAIR).json()["id"])
    raw = json.loads(_index(reg_client).path.read_text())
    raw["entries"] = {}
    _index(reg_client).path.write_text(json.dumps(raw))
    pid = _node(operator, replaces=1).json()["id"]
    assert pid
    assert "Registry: unsorted[picker][v2]." in _page(reg_client)
    assert _approve(reg_client, pid)["status"] == "approved"
    assert _index(reg_client).entry("picker") is None


def test_page_text_shows_registry_name(reg_client, operator):
    _node(operator, **_PAIR)
    text = _page(reg_client)
    assert "Registry: template-picker[runpod][v1]." in text
    assert text.index("wants to add library node picker. Registry: ") < text.index("Effect: ")


# --- the registry kind: sorting nodes that exist already ---

def _unsorted(client, operator, name):
    """A library node the index does not know (published before the registry)."""
    pid = _node(operator, name=name, family=f"{name}-fam", variant="plain", family_description="d").json()["id"]
    _approve(client, pid)
    index = _index(client)
    raw = json.loads(index.path.read_text())
    del raw["entries"][name], raw["families"][f"{name}-fam"]
    index.path.write_text(json.dumps(raw))


def _sort(operator, assign, families=None, reason="they belong together"):
    return operator.post("/api/workflows/flow/proposals", json={
        "kind": "registry", "assign": assign, "families": families or {}, "reason": reason})


_COMFY = {"family": "image-render", "variant": "comfyui"}


def test_registry_proposal_assigns_on_approval(reg_client, operator):
    _unsorted(reg_client, operator, "runpod")
    r = _sort(operator, {"runpod": _COMFY}, {"image-render": "Renders images."})
    assert r.status_code == 201, r.text
    assert _approve(reg_client, r.json()["id"])["status"] == "approved"
    assert _index(reg_client).entry("runpod") == Entry(**_COMFY)
    assert _index(reg_client).families() == {"image-render": "Renders images."}


def test_registry_proposal_unknown_name_refused(reg_client, operator):
    r = _sort(operator, {"ghost": _COMFY}, {"image-render": "Renders images."})
    assert r.status_code == 422
    assert "ghost is not a library node" in r.json()["detail"]


def test_registry_proposal_conflict_refused_at_submit(reg_client, operator):
    _unsorted(reg_client, operator, "runpod")
    _index(reg_client).apply({"other": Entry(**_COMFY)}, {"image-render": "Renders images."})
    assert _sort(operator, {"runpod": _COMFY}).status_code == 422


def test_registry_proposal_conflict_fails_at_approval(reg_client, operator):
    _unsorted(reg_client, operator, "runpod")
    pid = _sort(operator, {"runpod": _COMFY}, {"image-render": "Renders images."}).json()["id"]
    _index(reg_client).apply({"other": Entry(**_COMFY)}, {"image-render": "Renders images."})
    row = _approve(reg_client, pid)
    assert row["status"] == "failed"
    assert "already" in row["error"]
    assert _index(reg_client).entry("runpod") is None


def test_registry_proposal_already_assigned_is_a_noop(reg_client, operator):
    _unsorted(reg_client, operator, "runpod")
    _index(reg_client).apply({"runpod": Entry(**_COMFY)}, {"image-render": "Renders images."})
    pid = _sort(operator, {"runpod": _COMFY}).json()["id"]
    assert _approve(reg_client, pid)["status"] == "approved"
    assert _index(reg_client).entry("runpod") == Entry(**_COMFY)


def test_registry_proposal_page_text(reg_client, operator):
    _unsorted(reg_client, operator, "runpod")
    _sort(operator, {"runpod": _COMFY}, {"image-render": "Renders images."}, reason="grouping")
    text = _page(reg_client)
    assert "wants to sort library nodes into the registry: runpod → image-render[comfyui]" in text
    assert "Why: grouping" in text


def test_registry_proposal_too_many_nodes_refused(reg_client, operator, monkeypatch):
    for name in ("alpha", "beta"):
        _unsorted(reg_client, operator, name)
    monkeypatch.setattr("app.library.proposals.MAX_TEXT", 300)
    big = {"alpha": {"family": "f" * 100, "variant": "v1"}, "beta": {"family": "f" * 100, "variant": "v2"}}
    r = _sort(operator, big, {"f" * 100: "d"})
    assert r.status_code == 422
    assert "too many nodes to show on one page" in r.json()["detail"]
