"""Node proposals name a registry family and variant; approval writes them to the index."""

import json

import pytest

from app.library.registry_index import Entry
from tests.library.passed_test import passed_test_id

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
    spec = {**_SPEC, "name": name}
    kw.setdefault("test_id", passed_test_id(operator, "flow", spec))
    return operator.post("/api/workflows/flow/proposals",
                         json={"kind": "node", "case": _CASE, "spec": spec, **kw})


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
    big = {"alpha": {"family": "f" * 60, "variant": "v1"}, "beta": {"family": "f" * 60, "variant": "v2"}}
    r = _sort(operator, big, {"f" * 60: "d"})
    assert r.status_code == 422
    assert "too many nodes to show on one page" in r.json()["detail"]


# --- final review fixes ---

def _sorted_name(client, name, family="image-render", variant="comfyui", description="Renders images."):
    """A library node that has a registry entry already."""
    pid = _node(client.operator, name=name, family=family, variant=variant,
                family_description=description).json()["id"]
    _approve(client, pid)


@pytest.fixture
def sorted_client(reg_client, operator):
    reg_client.operator = operator
    return reg_client


def test_registry_proposal_moves_a_sorted_name(sorted_client, operator):
    _sorted_name(sorted_client, "runpod")
    r = _sort(operator, {"runpod": {"family": "pods", "variant": "runpod"}}, {"pods": "Starts pods."})
    assert r.status_code == 201, r.text
    text = _page(sorted_client)
    assert "runpod → pods[runpod] (was image-render[comfyui])" in text
    row = _row(sorted_client, r.json()["id"])
    assert row["body"]["was"] == {"runpod": {"family": "image-render", "variant": "comfyui"}}
    assert _approve(sorted_client, r.json()["id"])["status"] == "approved"
    assert _index(sorted_client).entry("runpod") == Entry(family="pods", variant="runpod")


def test_node_proposal_still_refuses_a_move(sorted_client, operator):
    _sorted_name(sorted_client, "picker", **{k: _PAIR[k] for k in ("family", "variant")},
                 description=_PAIR["family_description"])
    r = _node(operator, replaces=1, family="pods", variant="runpod", family_description="Starts pods.")
    assert r.status_code == 422
    assert "is already template-picker[runpod]" in r.json()["detail"]


def test_registry_proposal_family_keys_validated(reg_client, operator):
    _unsorted(reg_client, operator, "runpod")
    for bad in ("Not A Slug", "unsorted", "f" * 65):
        r = _sort(operator, {"runpod": _COMFY}, {"image-render": "Renders.", bad: "d"})
        assert r.status_code == 422, bad
        assert r.json()["detail"][0]["loc"][:3] == ["body", "registry", "families"], r.text
    many = {f"fam-{i}": "d" for i in range(201)}
    r = _sort(operator, {"runpod": _COMFY}, {"image-render": "Renders.", **many})
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"][:3] == ["body", "registry", "families"], r.text


def test_registry_proposal_unused_family_refused(reg_client, operator):
    _unsorted(reg_client, operator, "runpod")
    r = _sort(operator, {"runpod": _COMFY}, {"image-render": "Renders.", "ghost": "Nothing uses it."})
    assert r.status_code == 422
    assert "family ghost is not used" in r.json()["detail"]


def test_registry_proposal_shows_new_and_changed_families(sorted_client, operator):
    _sorted_name(sorted_client, "runpod", description="Old words.")
    _unsorted(sorted_client, operator, "tts")
    r = _sort(operator, {"tts": {"family": "audio", "variant": "speech"}},
              {"audio": "Makes sound.", "image-render": "New words."})
    assert r.status_code == 201, r.text
    text = _page(sorted_client)
    assert "New family audio: Makes sound." in text
    assert 'family image-render: "New words." (was "Old words.")' in text
    body = _row(sorted_client, r.json()["id"])["body"]
    assert body["families_was"] == {"image-render": "Old words."}
    assert _approve(sorted_client, r.json()["id"])["status"] == "approved"
    assert _index(sorted_client).families()["image-render"] == "New words."


def test_registry_proposal_refused_when_no_room_for_the_reason(reg_client, operator, monkeypatch):
    from app.library import proposals as mod
    _unsorted(reg_client, operator, "runpod")
    head = "flow: wants to sort library nodes into the registry: "
    sorted_ = "runpod → image-render[comfyui]. New family image-render: Renders images"
    # exactly the room for the facts, with the escalation's `[flow] ` prefix: none left for the reason
    monkeypatch.setattr(mod, "MAX_TEXT", mod.PAGE_RESERVE + len("flow") + 3 + len(head) + len(sorted_)
                        + len(". Why: "))
    r = _sort(operator, {"runpod": _COMFY}, {"image-render": "Renders images."})
    assert r.status_code == 422, r.text
    assert "too many nodes to show on one page" in r.json()["detail"]


def test_registry_approval_without_an_index_is_refused(reg_client, operator):
    _unsorted(reg_client, operator, "runpod")
    pid = _sort(operator, {"runpod": _COMFY}, {"image-render": "Renders images."}).json()["id"]
    reg_client.app.state.proposals.registry_index = None
    row = _approve(reg_client, pid)
    assert row["status"] == "rejected"
    assert "registry" in row["reason"]


def test_corrupt_index_does_not_block_a_version_without_family(reg_client, operator):
    _approve(reg_client, _node(operator, **_PAIR).json()["id"])
    _index(reg_client).path.write_text("{not json")
    r = _node(operator, replaces=1)
    assert r.status_code == 201, r.text
    assert _approve(reg_client, r.json()["id"])["status"] == "approved"
    assert reg_client.app.state.library.latest("picker").version == 2
    # the idempotent branch too: approving again after a crash publishes nothing more
    proposals = reg_client.app.state.proposals
    row = reg_client.portal.call(proposals.get, r.json()["id"])
    assert reg_client.portal.call(proposals._apply, row) == {"type": "lib:picker@2", "version": 2}


def test_reapprove_after_crash_when_the_pair_was_taken(reg_client, operator):
    pid = _node(operator, **_PAIR).json()["id"]
    _approve(reg_client, pid)
    index = _index(reg_client)
    raw = json.loads(index.path.read_text())
    raw["entries"] = {"usurper": raw["entries"].pop("picker")}
    index.path.write_text(json.dumps(raw))
    proposals = reg_client.app.state.proposals
    row = reg_client.portal.call(proposals.get, pid)
    from app.library.registry_index import RegistryError
    held = r"v1 of picker is published; template-picker\[runpod\] is now held by usurper"
    with pytest.raises(RegistryError, match=held):
        reg_client.portal.call(proposals._apply, row)


def test_node_page_text_shows_a_new_family_description(reg_client, operator):
    _node(operator, **_PAIR)
    assert "New family template-picker: Picks a pod template. " in _page(reg_client)


def test_node_row_has_the_registry_name_it_would_get(reg_client, operator):
    first = _node(operator, **_PAIR).json()["id"]
    assert _row(reg_client, first)["registry_name"] == "template-picker[runpod][v1]"
    _approve(reg_client, first)
    assert _row(reg_client, first)["registry_name"] == "template-picker[runpod][v1]"
    second = _node(operator, replaces=1).json()["id"]
    assert _row(reg_client, second)["registry_name"] == "template-picker[runpod][v2]"


def test_registry_proposal_one_character_of_room_is_enough(reg_client, operator, monkeypatch):
    from app.library import proposals as mod
    _unsorted(reg_client, operator, "runpod")
    head = "flow: wants to sort library nodes into the registry: "
    sorted_ = "runpod → image-render[comfyui]. New family image-render: Renders images"
    monkeypatch.setattr(mod, "MAX_TEXT", mod.PAGE_RESERVE + len("flow") + 3 + len(head) + len(sorted_)
                        + len(". Why: ") + 1)
    r = _sort(operator, {"runpod": _COMFY}, {"image-render": "Renders images."})
    assert r.status_code == 201, r.text
    assert _page(reg_client).startswith(head + sorted_ + ". Why: ")


def test_registry_proposal_drops_a_family_description_that_changes_nothing(sorted_client, operator):
    _sorted_name(sorted_client, "runpod", description="Same words.")
    _unsorted(sorted_client, operator, "flux")
    r = _sort(operator, {"flux": {"family": "image-render", "variant": "flux"}}, {"image-render": "Same words."})
    assert r.status_code == 201, r.text
    body = _row(sorted_client, r.json()["id"])["body"]
    assert body["families"] == {} and body["families_was"] == {}
    assert "image-render:" not in _page(sorted_client)
