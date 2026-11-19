"""Node proposals that declare RunPod services, bring new providers, or set a node time limit."""

import pytest

from test_proposals import _SPEC, _node, _page, _row, svc_client  # noqa: F401 - fixture

RUNPOD = {"title": "RunPod", "kind": "runpod", "key": "RUNPOD_API_KEY"}
GPU_4090 = {"type": "NVIDIA GeForce RTX 4090", "count": 1}
POD_4090 = {"title": "RTX 4090", "charge": "hour", "price": 0.69, "provider": "runpod", "gpu": GPU_4090}


def _runpod(store):
    store.add_provider_if_missing("runpod", RUNPOD)
    store.add_if_missing("runpod-4090", POD_4090)


def _secrets(text):
    return text.split("Secrets: ")[1].split(". Packages: ")[0]


def test_runpod_service_text_on_phone(svc_client, operator):
    _runpod(svc_client.app.state.service_store)
    r = _node(operator, spec={**_SPEC, "services": ["runpod-4090"]})
    assert r.status_code == 201, r.text
    text = _page(svc_client)
    assert "RunPod 1× NVIDIA GeForce RTX 4090, $0.69/h, started and stopped by TeamAI" in text
    assert "RUNPOD_API_KEY" not in _secrets(text)
    assert "Secrets: none. " in text
    [svc] = _row(svc_client, r.json()["id"])["services"]
    assert svc["provider"] == "runpod" and svc["provider_kind"] == "runpod"
    assert svc["gpu"] == GPU_4090 and svc["state"] == "existing"


def test_runpod_service_without_a_price_says_it_cannot_start(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_provider_if_missing("runpod", RUNPOD)
    store.add_if_missing("runpod-h100", {"title": "8x H100", "charge": "hour", "provider": "runpod",
                                         "gpu": {"type": "NVIDIA H100 80GB HBM3", "count": 8}})
    assert _node(operator, spec={**_SPEC, "services": ["runpod-h100"]}).status_code == 201
    assert "RunPod 8× NVIDIA H100 80GB HBM3, no price, cannot start pods" in _page(svc_client)


def test_plain_provider_key_listed_once(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_provider_if_missing("acme", {"title": "Acme", "key": "ACME_KEY"})
    store.add_if_missing("acme-search", {"title": "Search", "charge": "hour", "price": 1.0, "provider": "acme"})
    store.add_if_missing("acme-ocr", {"title": "OCR", "charge": "hour", "price": 2.0, "provider": "acme"})
    r = _node(operator, spec={**_SPEC, "secrets": ["X"], "services": ["acme-search", "acme-ocr"]})
    assert r.status_code == 201, r.text
    text = _page(svc_client)
    assert "Secrets: X, ACME_KEY (provider acme). " in text
    assert text.count("ACME_KEY") == 1
    rows = _row(svc_client, r.json()["id"])["services"]
    assert {s["provider_kind"] for s in rows} == {"plain"}


def test_new_provider_written_on_approval(svc_client, operator):
    r = _node(operator, spec={**_SPEC, "services": ["acme-search", "runpod-4090"]},
              new_providers={"acme": {"title": "Acme", "key": "ACME_KEY"}, "runpod": RUNPOD},
              new_services={"acme-search": {"title": "Search", "charge": "hour", "price": 1.0, "provider": "acme"},
                            "runpod-4090": POD_4090})
    assert r.status_code == 201, r.text
    text = _page(svc_client)
    assert "Search (new), $1.00 per hour, provider Acme (new)" in text
    assert "RunPod (new) 1× NVIDIA GeForce RTX 4090, $0.69/h, started and stopped by TeamAI" in text
    assert "Secrets: ACME_KEY (provider acme). " in text
    rows = {s["id"]: s for s in _row(svc_client, r.json()["id"])["services"]}
    assert rows["runpod-4090"]["provider_kind"] == "runpod" and rows["runpod-4090"]["provider_state"] == "new"
    cat = svc_client.app.state.service_catalog
    assert cat.providers.get("acme") is None
    assert svc_client.post(f"/api/proposals/{r.json()['id']}/approve").status_code == 200
    assert _row(svc_client, r.json()["id"])["status"] == "approved"
    assert cat.providers["acme"].key == "ACME_KEY" and cat.provider_source("acme") == "local"
    assert cat.providers["runpod"].kind == "runpod"
    assert cat.key_of("acme-search") == "ACME_KEY"
    assert cat.find("runpod-4090").gpu.type == "NVIDIA GeForce RTX 4090"


def test_existing_provider_kept_over_a_proposed_one(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_provider_if_missing("acme", {"title": "Acme", "key": "ACME_KEY"})
    r = _node(operator, spec={**_SPEC, "services": ["acme-search"]},
              new_providers={"acme": {"title": "Other", "key": "OTHER_KEY"}},
              new_services={"acme-search": {"title": "Search", "charge": "hour", "price": 1.0, "provider": "acme"}})
    assert r.status_code == 201, r.text
    text = _page(svc_client)
    assert "Search (new), $1.00 per hour, provider Acme, sites: none. " in text
    assert "Other" not in text.split("Node: ")[0] and "OTHER_KEY" not in text
    assert "Secrets: ACME_KEY (provider acme). " in text
    assert svc_client.post(f"/api/proposals/{r.json()['id']}/approve").status_code == 200
    assert svc_client.app.state.service_catalog.providers["acme"].key == "ACME_KEY"


def test_new_provider_and_service_checks(svc_client, operator):
    search = {"title": "Search", "charge": "hour", "price": 1.0, "provider": "acme"}
    r = _node(operator, spec={**_SPEC, "services": ["acme-search"]}, new_services={"acme-search": search})
    assert r.status_code == 422 and "new service acme-search: unknown provider 'acme'" in r.json()["detail"]
    r = _node(operator, spec={**_SPEC, "services": ["acme-search"]}, new_services={"acme-search": search},
              new_providers={"acme": {"key": "ACME_KEY"}, "stray": {"key": "STRAY_KEY"}})
    assert r.status_code == 422 and "new provider stray is not named by a new service" in r.json()["detail"]
    r = _node(operator, spec={**_SPEC, "services": ["pod"]}, new_providers={"runpod": RUNPOD},
              new_services={"pod": {"title": "Pod", "charge": "hour", "price": 1.0, "provider": "runpod"}})
    assert r.status_code == 422 and "a RunPod service needs gpu" in r.json()["detail"]
    r = _node(operator, spec={**_SPEC, "services": ["acme-search"]}, new_services={"acme-search": search},
              new_providers={"Bad_Id": {"key": "ACME_KEY"}})
    assert r.status_code == 422


def test_runpod_key_name_refused_as_secret(svc_client, operator):
    msg = "RUNPOD_API_KEY is held by TeamAI for RunPod pods; a node can't receive it"
    store = svc_client.app.state.service_store
    # A proposed RunPod provider, and the node declares its key as a secret.
    r = _node(operator, spec={**_SPEC, "secrets": ["RUNPOD_API_KEY"], "services": ["runpod-4090"]},
              new_providers={"runpod": RUNPOD}, new_services={"runpod-4090": POD_4090})
    assert r.status_code == 422 and msg in r.json()["detail"]
    _runpod(store)
    # An existing RunPod provider: as a secret, as a new service's own key, as a new plain provider's key.
    r = _node(operator, spec={**_SPEC, "secrets": ["RUNPOD_API_KEY"], "services": []})
    assert r.status_code == 422 and msg in r.json()["detail"]
    r = _node(operator, spec={**_SPEC, "services": ["sneak"]},
              new_services={"sneak": {"title": "S", "charge": "hour", "price": 1.0, "key": "RUNPOD_API_KEY"}})
    assert r.status_code == 422 and msg in r.json()["detail"]
    r = _node(operator, spec={**_SPEC, "services": ["sneak"]}, new_providers={"other": {"key": "RUNPOD_API_KEY"}},
              new_services={"sneak": {"title": "S", "charge": "hour", "price": 1.0, "provider": "other"}})
    assert r.status_code == 422 and msg in r.json()["detail"]
    # An existing service whose own key is the RunPod key.
    store.add_if_missing("old", {"title": "Old", "charge": "hour", "price": 1.0, "key": "RUNPOD_API_KEY"})
    r = _node(operator, spec={**_SPEC, "services": ["old"]})
    assert r.status_code == 422 and msg in r.json()["detail"]
    assert svc_client.portal.call(svc_client.app.state.run_store.esc_open, "flow", "proposal") == []


def test_approval_refused_when_a_named_provider_is_gone(svc_client, operator):
    store = svc_client.app.state.service_store
    store.add_provider_if_missing("acme", {"title": "Acme", "key": "ACME_KEY"})
    pid = _node(operator, spec={**_SPEC, "services": ["acme-search"]}, new_services={
        "acme-search": {"title": "Search", "charge": "hour", "price": 1.0, "provider": "acme"}}).json()["id"]
    store.delete_provider("acme")
    assert svc_client.post(f"/api/proposals/{pid}/approve").status_code == 200
    row = _row(svc_client, pid)
    assert row["status"] == "rejected" and "unknown provider" in row["reason"]
    assert svc_client.get("/api/library").json() == []


def test_timeout_minutes_shown_and_bounded(svc_client, operator):
    spec = {**_SPEC, "services": []}
    for bad in (0, 1441):
        assert _node(operator, spec={**spec, "timeout_minutes": bad}).status_code == 422
    r = _node(operator, spec={**spec, "timeout_minutes": 180})
    assert r.status_code == 201, r.text
    text = _page(svc_client)
    assert "Time limit: 180 min. " in text
    assert text.index("Time limit: ") < text.index("Node: ")


def test_default_timeout_not_shown(svc_client, operator):
    assert _node(operator, spec={**_SPEC, "services": []}).status_code == 201
    assert "Time limit" not in _page(svc_client)


async def test_library_node_timeout_used(tmp_path, monkeypatch):
    import app.library.node as node_mod
    from app.nodes.base import NodeError
    from test_services import lib, real_ctx, _run

    monkeypatch.setattr(node_mod, "MINUTE_S", 1)  # one "minute" is one second here
    t, _ = lib(tmp_path, "import time\ntime.sleep(70)\nout = 1", services=[])
    t.version.spec.timeout_minutes = 1
    ctx, live, _, _ = real_ctx(tmp_path)
    with pytest.raises(NodeError, match="timed out after 1 s"):
        await _run(t, ctx, live)


def test_spec_timeout_minutes_default_and_bounds():
    from pydantic import ValidationError
    from test_spec import make

    assert make().timeout_minutes == 5
    assert make(timeout_minutes=1440).timeout_minutes == 1440
    for bad in (0, 1441):
        with pytest.raises(ValidationError):
            make(timeout_minutes=bad)
