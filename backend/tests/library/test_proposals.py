import pytest
from pydantic import ValidationError

from app.library.proposals import Case, CodeProposal, NodeProposal
from tests.library.passed_test import passed_test_id


def test_case_needs_a_long_why_a_reach_and_an_effect():
    ok = {"why": "x" * 200, "reach": "api", "effect": "read"}
    assert Case(**ok).effect == "read"
    for bad in ({"why": "x" * 199}, {"reach": ""}, {"effect": "delete"}):
        with pytest.raises(ValidationError):
            Case(**{**ok, **bad})


def test_a_node_proposal_replaces_nothing_by_default():
    spec = {"name": "a", "title": "A", "description": "d", "inputs": [], "outputs": [], "effect": "read", "code": ""}
    case = {"why": "x" * 200, "reach": "api", "effect": "read"}
    assert NodeProposal(case=case, spec=spec, test_id=1).replaces is None
    with pytest.raises(ValidationError):
        NodeProposal(case=case, spec=spec)  # a node proposal names its test
    assert CodeProposal(case=case, node_id="n").node_id == "n"


def _registry():
    from app.nodes.builtin import register_builtin
    from app.nodes.registry import Registry
    r = Registry()
    register_builtin(r)
    return r


def _wired(storage_id, folder, access="read-write"):
    from app.engine.graph import Edge, Node, Workflow
    return Workflow(
        name="F", slug="f",
        nodes=[Node(id=storage_id, type="storage", config={"kind": "folder", "path": str(folder), "access": access}),
               Node(id="py", type="python_code", config={"code": "result = 1", "storage": ["data"]})],
        edges=[Edge(id="e", source=storage_id, source_port="files", target="py", target_port="data")],
    )


def test_folder_lines_come_from_the_graph_not_a_spoofing_id(tmp_path):
    """Unvalidated ids can hold a newline; the line is built from the wiring, not the text."""
    from app.library.proposals import folder_text
    real = tmp_path / "real"
    real.mkdir()
    spoof = "st\npath:/home/owner/Music/" + "a" * 300
    wf = _wired(spoof, real)
    text = folder_text(wf, wf.nodes[1], _registry())
    assert text == f"folder: {real.resolve()} (read-write)"
    assert "Music" not in text


def test_a_storage_node_proposal_names_its_own_folder(tmp_path):
    from app.library.proposals import folder_text
    wf = _wired("st", tmp_path, access="read")
    assert folder_text(wf, wf.nodes[0], _registry()) == f"folder: {tmp_path.resolve()} (read)"


def test_a_long_folder_path_keeps_its_start_and_its_tail(tmp_path):
    from app.library.proposals import FOLDER_MAX, folder_text
    deep = tmp_path / ("d" * 200) / ("e" * 200) / "the-real-end"
    deep.mkdir(parents=True)
    wf = _wired("st", deep)
    text = folder_text(wf, wf.nodes[1], _registry())
    path = text.removeprefix("folder: ").removesuffix(" (read-write)")
    assert len(path) == FOLDER_MAX and "…" in path
    assert path.endswith("the-real-end") and path.startswith(str(tmp_path)[:20])


def test_flat_drops_text_direction_and_format_controls():
    from app.library.proposals import _flat
    assert _flat("a‮b⁦c​d‏e﻿ f") == "abcde f"


def test_folder_lines_show_no_text_direction_controls(tmp_path):
    from app.library.proposals import folder_text
    folder = tmp_path / "dir‮etirw-daer"
    wf = _wired("st", folder)
    text = folder_text(wf, wf.nodes[1], _registry())
    assert "‮" not in text and text.endswith("etirw-daer (read-write)")


# ---- services a node proposal declares and defines ----

_WHY = "because the owner asked for this and it cannot be done with the nodes that exist today. " * 3
_CASE = {"why": _WHY, "reach": "https://example.com", "effect": "read"}
_SPEC = {
    "name": "ocr", "title": "OCR", "description": "reads a page", "effect": "read",
    "inputs": [], "outputs": [{"name": "out", "type": "text"}], "code": "out = 'x'",
    "services": ["pdf-parse"],
}
_DEF = {"title": "PDF parsing", "charge": "unit", "unit": "page", "per": 1000, "price": 1.5, "key": "PDFPARSE_API_KEY"}


class _NoEnvs:
    async def ensure(self, packages):
        import sys
        return sys.executable

    def purge(self, keep):
        pass


@pytest.fixture
def svc_client(client):
    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    return client


def _registry_pair(spec) -> dict:
    """A registry family and variant for a node proposal: one variant per name."""
    return {"family": "test-nodes", "variant": spec["name"], "family_description": "Nodes the tests propose."}


def _node(operator, spec=None, **kw):
    spec = spec or _SPEC
    kw.setdefault("test_id", passed_test_id(operator, "flow", spec))
    return operator.post("/api/workflows/flow/proposals",
                         json={"kind": "node", "case": _CASE, "spec": spec, **_registry_pair(spec), **kw})


def _row(client, pid):
    return client.get(f"/api/proposals/{pid}").json()


def test_propose_unknown_service_refused(svc_client, operator):
    r = _node(operator)
    assert r.status_code == 422
    assert "unknown service pdf-parse: add it to new_services" in r.json()["detail"]


def _add_local(client, sid="redis", **fields):
    r = client.put(f"/api/settings/services/local/{sid}", json={"address": "127.0.0.1:6379", "create": True, **fields})
    assert r.status_code == 200, r.text


def test_a_node_proposal_may_list_a_local_service(svc_client, operator):
    _add_local(svc_client, tests="open")
    spec = {**_SPEC, "services": ["redis"]}
    r = _node(operator, spec=spec)
    assert r.status_code == 201, r.text
    assert "Services: redis (local, this machine). " in _page(svc_client)
    assert svc_client.post(f"/api/proposals/{r.json()['id']}/approve").status_code == 200
    assert svc_client.get("/api/library").json()[0]["services"] == ["redis"]


def test_new_services_cannot_define_a_local_service(svc_client, operator):
    _add_local(svc_client, tests="open")
    spec = {**_SPEC, "services": ["redis"]}
    r = _node(operator, spec=spec, new_services={"redis": _DEF})
    assert r.status_code == 422
    assert "redis is a local service: only the owner defines it, in Settings → Services" in r.json()["detail"]


def test_new_service_must_be_declared(svc_client, operator):
    r = _node(operator, new_services={"pdf-parse": _DEF, "stray": _DEF})
    assert r.status_code == 422 and "stray" in r.json()["detail"]
    bad = _node(operator, new_services={"pdf-parse": {**_DEF, "price": -1}})
    assert bad.status_code == 422


def test_proposal_lists_service_states(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_if_missing("have", {"title": "Have", "charge": "hour", "price": 2.0})
    store.add_if_missing("clash", {"title": "Clash", "charge": "hour", "price": 2.0})
    spec = {**_SPEC, "services": ["have", "clash", "pdf-parse"]}
    r = _node(operator, spec=spec, new_services={"clash": {"title": "Clash", "charge": "hour", "price": 9.0},
                                                  "pdf-parse": _DEF})
    assert r.status_code == 201, r.text
    row = _row(svc_client, r.json()["id"])
    by_id = {s["id"]: s for s in row["services"]}
    assert by_id["have"]["state"] == "existing" and by_id["have"]["price"] == 2.0
    assert by_id["pdf-parse"]["state"] == "new" and by_id["pdf-parse"]["price"] == 1.5
    assert by_id["pdf-parse"]["per"] == 1000 and by_id["pdf-parse"]["key"] == "PDFPARSE_API_KEY"
    c = by_id["clash"]
    assert c["state"] == "conflict" and c["price"] == 9.0 and c["existing"]["price"] == 2.0
    assert c["note"] == "exists already; the node will use the existing price"
    assert any(s["id"] == "have" for r_ in svc_client.get("/api/proposals").json() for s in r_["services"])


def test_approve_writes_new_service_to_local(svc_client, operator):
    pid = _node(operator, new_services={"pdf-parse": _DEF}).json()["id"]
    assert svc_client.app.state.service_catalog.find("pdf-parse") is None
    assert svc_client.post(f"/api/proposals/{pid}/approve").status_code == 200
    found = svc_client.app.state.service_catalog.find("pdf-parse")
    assert found is not None and found.price == 1.5 and found.unit == "page"
    assert svc_client.app.state.service_catalog.source("pdf-parse") == "local"
    assert _row(svc_client, pid)["status"] == "approved"
    assert svc_client.get("/api/library").json()[0]["services"] == ["pdf-parse"]


def test_approve_conflict_keeps_existing(svc_client, operator):
    svc_client.app.state.service_store.add_if_missing("pdf-parse", {"title": "Mine", "charge": "hour", "price": 3.0})
    pid = _node(operator, new_services={"pdf-parse": _DEF}).json()["id"]
    assert svc_client.post(f"/api/proposals/{pid}/approve").status_code == 200
    found = svc_client.app.state.service_catalog.find("pdf-parse")
    assert found.price == 3.0 and found.charge == "hour"


def _page(client):
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    return page["text"]


def test_phone_page_lists_each_service_with_its_price(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_if_missing("gpu", {"title": "RunPod GPU", "charge": "hour", "price": 0.69})
    store.add_if_missing("render", {"title": "Render", "charge": "hour", "price": 2.0})
    store.add_if_missing("free", {"title": "Free tier", "charge": "hour"})
    spec = {**_SPEC, "services": ["pdf-parse", "gpu", "render", "free"]}
    r = _node(operator, spec=spec, new_services={"pdf-parse": _DEF, "render": {"title": "Render", "charge": "hour", "price": 9.0}})
    assert r.status_code == 201, r.text
    text = _page(svc_client)
    assert ("Services: PDF parsing (new), $1.50 per 1000 page, sites: none; RunPod GPU, $0.69 per hour; "
            "Render: exists already; the node will use the existing price; Free tier, no price. ") in text
    assert text.index("Services: ") < text.index("Node: ")


def test_phone_page_names_the_sites_of_each_new_service(svc_client, operator):
    from app.library.proposals import SERVICES_MAX
    from app.operator.escalation import MAX_TEXT
    svc_client.app.state.service_store.add_if_missing(
        "have", {"title": "Have", "charge": "hour", "price": 2.0, "sites": ["old.example.org"]})
    spec = {**_SPEC, "services": ["pdf-parse", "have", "bare"]}
    r = _node(operator, spec=spec, new_services={
        "pdf-parse": {**_DEF, "sites": ["api.example.com", "*.example.org"]},
        "bare": {"title": "Bare", "charge": "hour", "price": 1.0}})
    assert r.status_code == 201, r.text
    text = _page(svc_client)
    assert ("Services: PDF parsing (new), $1.50 per 1000 page, sites: api.example.com, *.example.org; "
            "Have, $2.00 per hour; Bare (new), $1.00 per hour, sites: none. ") in text
    seg = text.split("Services: ")[1].split(". Node: ")[0]
    assert len(seg) <= SERVICES_MAX and len(text) <= MAX_TEXT


def test_phone_page_with_many_long_new_sites_holds_the_page_limit(svc_client, operator):
    from app.library.proposals import SERVICES_MAX
    from app.services.sites import MAX_SITES
    sites = [f"{'s' * 50}{n}.example.com" for n in range(MAX_SITES)]
    new = {f"svc-{i}": {"title": f"Service {i}", "charge": "hour", "price": 1.0, "sites": sites} for i in range(3)}
    r = _node(operator, spec={**_SPEC, "services": list(new)}, new_services=new)
    assert r.status_code == 201, r.text
    seg = _page(svc_client).split("Services: ")[1].split(". Node: ")[0]
    assert len(seg) <= SERVICES_MAX
    assert seg.startswith(f"Service 0 (new), $1.00 per hour, sites: {sites[0]}, ") and "…" in seg
    assert seg.endswith("more (see the proposal in the dashboard)")


def test_approve_after_a_declared_service_was_deleted(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_if_missing("pdf-parse", {"title": "Mine", "charge": "hour", "price": 3.0})
    pid = _node(operator).json()["id"]
    assert _row(svc_client, pid)["services"][0]["state"] == "existing"
    store.delete_service("pdf-parse")
    assert svc_client.post(f"/api/proposals/{pid}/approve").status_code == 200
    assert _row(svc_client, pid)["status"] == "approved"
    assert svc_client.get("/api/library").json()[0]["services"] == ["pdf-parse"]


def test_phone_page_prices_are_plain_fixed_point(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_if_missing("tiny", {"title": "Tiny", "charge": "hour", "price": 0.00001})
    store.add_if_missing("big", {"title": "Big", "charge": "hour", "price": 1500000})
    store.add_if_missing("two", {"title": "Two", "charge": "hour", "price": 2})
    _node(operator, spec={**_SPEC, "services": ["tiny", "big", "two"]})
    text = _page(svc_client)
    assert "Tiny, $0.00001 per hour; Big, $1500000.00 per hour; Two, $2.00 per hour" in text
    assert "e-" not in text.split("Services: ")[1].split("Node: ")[0]


def test_phone_page_counts_services_it_cannot_fit(svc_client, operator):
    from app.library.proposals import SERVICES_MAX
    store = svc_client.app.state.service_store
    ids = [f"svc-{i}" for i in range(12)]
    titles = {i: f"Service {n} " + "x" * 60 for n, i in enumerate(ids)}
    for i in ids:
        store.add_if_missing(i, {"title": titles[i], "charge": "hour", "price": 1.0})
    _node(operator, spec={**_SPEC, "services": ids})
    seg = _page(svc_client).split("Services: ")[1].split(". Node: ")[0]
    entries = seg.split("; ")
    marker = entries.pop()
    shown = len(entries)
    assert 0 < shown < 12 and len(seg) <= SERVICES_MAX
    assert marker == f"+{12 - shown} more (see the proposal in the dashboard)"
    assert all(e == f"{titles[ids[n]]}, $1.00 per hour" for n, e in enumerate(entries))


def test_phone_page_secrets_list_every_key_the_node_gets(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_if_missing("gpu", {"title": "RunPod GPU", "charge": "hour", "price": 0.69, "key": "RUNPOD_API_KEY"})
    store.add_if_missing("clash", {"title": "Clash", "charge": "hour", "price": 2.0, "key": "OLD_KEY"})
    store.add_if_missing("free", {"title": "Free tier", "charge": "hour"})
    spec = {**_SPEC, "secrets": ["X"], "services": ["gpu", "clash", "pdf-parse", "free"]}
    r = _node(operator, spec=spec, new_services={
        "clash": {"title": "Clash", "charge": "hour", "price": 9.0, "key": "NEW_KEY"},
        "pdf-parse": {**_DEF, "key": "SOME_EXISTING_SECRET"}})
    assert r.status_code == 201, r.text
    text = _page(svc_client)
    assert ("Secrets: X, RUNPOD_API_KEY (service gpu), OLD_KEY (service clash), "
            "SOME_EXISTING_SECRET (service pdf-parse). ") in text
    assert "NEW_KEY" not in text  # a conflict keeps the existing key: that is what the node gets


def test_phone_page_secrets_from_a_service_alone(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_if_missing("pdf-parse", {"title": "PDF", "charge": "hour", "price": 1.0, "key": "RUNPOD_API_KEY"})
    assert _node(operator).status_code == 201
    assert "Secrets: RUNPOD_API_KEY (service pdf-parse). " in _page(svc_client)


def test_key_list_too_long_for_the_phone_page_refused(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_if_missing("pdf-parse", {"title": "PDF", "charge": "hour", "price": 1.0, "key": "RUNPOD_API_KEY"})
    long_secrets = [f"SECRET_{n}_" + "X" * 50 for n in range(5)]
    r = _node(operator, spec={**_SPEC, "secrets": long_secrets})
    assert r.status_code == 422
    assert "too many secrets to show on one page: declare fewer or shorter secret names" in r.json()["detail"]
    assert svc_client.portal.call(svc_client.app.state.run_store.esc_open, "flow", "proposal") == []


def test_key_list_that_fits_is_shown_whole(svc_client, operator):
    from app.library.proposals import SECRETS_MAX
    store = svc_client.app.state.service_store
    store.add_if_missing("pdf-parse", {"title": "PDF", "charge": "hour", "price": 1.0, "key": "RUNPOD_API_KEY"})
    tail = ", RUNPOD_API_KEY (service pdf-parse)"
    secrets = [f"S{n}" + "X" * 62 for n in range(4)]
    shown = ", ".join(secrets) + tail
    assert len(shown) > SECRETS_MAX - 10 and len(shown) <= SECRETS_MAX
    assert _node(operator, spec={**_SPEC, "secrets": secrets}).status_code == 201
    assert f"Secrets: {shown}. " in _page(svc_client)
