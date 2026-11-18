import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.providers.catalog_store import CatalogEditError, DriftError
from app.services.catalog import GpuSpec, ProviderInfo, ServiceCatalog, ServiceInfo
from app.services.store import ServiceStore

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "library"))

GPU = "NVIDIA GeForce RTX 4090"

SHARED = f"""\
providers:
  acme: {{title: Acme, key: ACME_KEY}}
  runpod: {{title: RunPod, kind: runpod, key: RUNPOD_API_KEY}}
services:
  acme-ocr: {{charge: unit, unit: page, price: 1, provider: acme}}
  acme-tts: {{charge: hour, price: 2, provider: acme}}
  runpod-4090: {{charge: hour, price: 0.69, provider: runpod, gpu: {{type: {GPU}, count: 1}}}}
  own-key: {{charge: hour, key: OWN_KEY}}
"""


def _write(path, text):
    path.write_text(text)
    return path


def _cat(tmp_path, shared, local=None):
    s = _write(tmp_path / "shared.yaml", shared)
    lp = tmp_path / "local.yaml"
    if local is not None:
        _write(lp, local)
    return ServiceCatalog(s, lp)


def test_provider_loads_and_shares_key(tmp_path):
    cat = _cat(tmp_path, SHARED)
    assert cat.errors == []
    assert set(cat.providers) == {"acme", "runpod"}
    assert cat.providers["acme"].kind == "plain" and cat.providers["runpod"].kind == "runpod"
    assert cat.key_of("acme-ocr") == "ACME_KEY" and cat.key_of("acme-tts") == "ACME_KEY"
    assert cat.provider_of("acme-ocr").id == "acme"
    assert cat.provider_of("own-key") is None and cat.key_of("own-key") == "OWN_KEY"
    assert cat.key_of("nope") is None and cat.provider_of("nope") is None
    gpu = cat.find("runpod-4090").gpu
    assert gpu.type == GPU and gpu.count == 1
    assert cat.provider_source("acme") == "shared" and cat.provider_source("nope") is None


def test_provider_from_the_other_file(tmp_path):
    cat = _cat(tmp_path, "services:\n  mine: {charge: hour, provider: home}\n",
               "providers:\n  home: {key: HOME_KEY}\n")
    assert cat.errors == [] and cat.key_of("mine") == "HOME_KEY"
    assert cat.provider_source("home") == "local"


def test_local_provider_shadows_shared(tmp_path):
    cat = _cat(tmp_path, SHARED, "providers:\n  acme: {title: Local Acme, key: LOCAL_ACME}\n")
    assert cat.providers["acme"].title == "Local Acme" and cat.key_of("acme-ocr") == "LOCAL_ACME"


def test_runpod_service_needs_gpu_and_hour(tmp_path):
    cat = _cat(tmp_path, f"""\
providers:
  runpod: {{kind: runpod, key: RUNPOD_API_KEY}}
services:
  by-unit: {{charge: unit, unit: minute, provider: runpod, gpu: {{type: {GPU}, count: 1}}}}
  no-gpu: {{charge: hour, price: 1, provider: runpod}}
  fine: {{charge: hour, price: 1, provider: runpod, gpu: {{type: {GPU}, count: 2}}}}
""")
    assert set(cat.services) == {"fine"}
    assert len(cat.errors) == 2
    assert any("by-unit" in e and "hour" in e for e in cat.errors)
    assert any("no-gpu" in e and "gpu" in e for e in cat.errors)


def test_gpu_only_on_a_runpod_service(tmp_path):
    with pytest.raises(ValidationError):
        ServiceInfo(id="a", charge="hour", gpu={"type": GPU, "count": 1})  # no provider
    cat = _cat(tmp_path, f"""\
providers:
  acme: {{key: ACME_KEY}}
services:
  plain-gpu: {{charge: hour, provider: acme, gpu: {{type: {GPU}, count: 1}}}}
  ok: {{charge: hour, provider: acme}}
""")
    assert set(cat.services) == {"ok"} and len(cat.errors) == 1 and "plain-gpu" in cat.errors[0]


@pytest.mark.parametrize("gpu", [{"type": GPU, "count": 0}, {"type": "", "count": 1}, {"count": 1}])
def test_bad_gpu_refused(gpu):
    with pytest.raises(ValidationError):
        GpuSpec(**gpu)


def test_service_with_provider_and_key_refused(tmp_path):
    with pytest.raises(ValidationError):
        ServiceInfo(id="a", charge="hour", provider="acme", key="ACME_KEY")
    cat = _cat(tmp_path, "providers:\n  acme: {key: ACME_KEY}\nservices:\n  a: {charge: hour, provider: acme, key: X_KEY}\n")
    assert cat.services == {} and len(cat.errors) == 1


def test_unknown_provider_drops_only_that_service(tmp_path):
    cat = _cat(tmp_path, SHARED + "  lost: {charge: hour, provider: nobody}\n")
    assert "lost" not in cat.services
    assert {"acme-ocr", "acme-tts", "runpod-4090", "own-key"} <= set(cat.services)
    assert len(cat.errors) == 1 and "lost" in cat.errors[0] and "nobody" in cat.errors[0]
    assert "shared.yaml" in cat.errors[0]


@pytest.mark.parametrize("bad", [
    {"id": "Bad_ID"}, {"id": "a", "kind": "aws"}, {"id": "a", "key": "lower"},
])
def test_invalid_provider_refused(bad):
    with pytest.raises(ValidationError):
        ProviderInfo(**bad)


def test_replace_with_copies_providers(tmp_path):
    a = ServiceCatalog(tmp_path / "x.yaml", tmp_path / "y.yaml")
    a.replace_with(_cat(tmp_path, SHARED))
    assert a.key_of("acme-ocr") == "ACME_KEY" and a.provider_source("runpod") == "shared"


# ---- store ----


@pytest.fixture
def env(tmp_path):
    shared, local = tmp_path / "external-resources.yaml", tmp_path / "local-external-resources.yaml"
    shared.write_text(SHARED)
    local.write_text("services: {}\n")
    cat = ServiceCatalog(shared, local)
    return ServiceStore(shared, local, cat), cat, shared, local


def _section(path, name):
    return (yaml.safe_load(path.read_text()) or {}).get(name) or {}


def test_put_provider_new_and_existing(env):
    store, cat, shared, local = env
    store.put_provider("home", {"title": "Home", "key": "HOME_KEY"}, "local")
    assert "home" in _section(local, "providers") and cat.provider_source("home") == "local"
    assert set(_section(shared, "services")) == {"acme-ocr", "acme-tts", "runpod-4090", "own-key"}
    store.put_provider("acme", {"title": "Acme 2", "key": "ACME2_KEY"}, "local")  # stays in its file
    assert _section(shared, "providers")["acme"]["key"] == "ACME2_KEY"
    assert "acme" not in _section(local, "providers") and cat.key_of("acme-tts") == "ACME2_KEY"
    with pytest.raises(CatalogEditError, match="acme exists already"):
        store.put_provider("acme", {"key": "X_KEY"}, "local", create=True)


def test_put_provider_kind_change_that_breaks_services_refused(env):
    store, cat, shared, _ = env
    before = shared.read_text()
    with pytest.raises(CatalogEditError, match="acme-ocr"):
        store.put_provider("acme", {"kind": "runpod", "key": "ACME_KEY"}, "shared")
    assert shared.read_text() == before


def test_put_service_checks_provider(env):
    store, cat, shared, local = env
    before = (shared.read_text(), local.read_text())
    with pytest.raises(CatalogEditError, match="nobody"):
        store.put_service("x", {"charge": "hour", "provider": "nobody"}, "local")
    with pytest.raises(CatalogEditError, match="gpu"):
        store.put_service("x", {"charge": "hour", "provider": "runpod"}, "local")
    with pytest.raises(CatalogEditError):
        store.put_service("x", {"charge": "hour", "provider": "acme", "key": "A_KEY"}, "local")
    assert (shared.read_text(), local.read_text()) == before
    store.put_service("x", {"charge": "hour", "price": 1, "provider": "runpod",
                            "gpu": {"type": GPU, "count": 8}}, "local")
    assert cat.find("x").gpu.count == 8 and cat.key_of("x") == "RUNPOD_API_KEY"
    assert _section(local, "services")["x"]["gpu"] == {"type": GPU, "count": 8}


def test_delete_provider_in_use_refused(env):
    store, cat, shared, _ = env
    before = shared.read_text()
    with pytest.raises(CatalogEditError) as e:
        store.delete_provider("acme")
    assert str(e.value) == "acme still has services: acme-ocr, acme-tts"
    assert shared.read_text() == before
    store.delete_service("runpod-4090")
    gone = store.delete_provider("runpod")
    assert gone.id == "runpod" and gone.key == "RUNPOD_API_KEY"
    assert "runpod" not in cat.providers and "runpod" not in _section(shared, "providers")
    with pytest.raises(CatalogEditError):
        store.delete_provider("runpod")


def test_move_provider(env):
    store, cat, shared, local = env
    store.move_provider("acme", "local")
    assert "acme" not in _section(shared, "providers") and "acme" in _section(local, "providers")
    assert cat.provider_source("acme") == "local" and cat.key_of("acme-ocr") == "ACME_KEY"
    assert cat.errors == []
    with pytest.raises(CatalogEditError):
        store.move_provider("nope", "local")


def test_add_provider_if_missing(env):
    store, cat, shared, local = env
    assert store.add_provider_if_missing("home", {"key": "HOME_KEY"}) is True
    assert "home" in _section(local, "providers")
    before = (shared.read_text(), local.read_text())
    assert store.add_provider_if_missing("home", {"key": "OTHER_KEY"}) is False
    assert store.add_provider_if_missing("acme", {"key": "OTHER_KEY"}) is False
    assert (shared.read_text(), local.read_text()) == before


def test_provider_drift_refused(env):
    store, cat, shared, _ = env
    shared.write_text(SHARED + "# edited by hand\n")
    edited = shared.read_text()
    with pytest.raises(DriftError):
        store.put_provider("acme", {"key": "X_KEY"}, "shared")
    with pytest.raises(DriftError):
        store.move_provider("acme", "local")
    assert shared.read_text() == edited


def test_service_edit_keeps_providers(env):
    store, cat, shared, _ = env
    store.put_service("own-key", {"charge": "hour", "price": 3, "key": "OWN_KEY"}, "shared")
    assert set(_section(shared, "providers")) == {"acme", "runpod"}
    assert cat.errors == [] and cat.key_of("acme-ocr") == "ACME_KEY"


# ---- library nodes ----


def test_library_node_gets_plain_provider_key_never_runpod(tmp_path):
    from app.library.node import LibraryNodeType
    from app.library.spec import LibraryVersion
    from app.store.secrets import SecretStore
    from test_spec import make

    spec = make(code="x", services=["acme-ocr", "own-key", "runpod-4090"], inputs=[])
    v = LibraryVersion(spec=spec, version=1, proposed_by="o", proposed_at=1.0, approved_by="o", approved_at=1.0)
    t = LibraryNodeType(v, None, SecretStore(tmp_path / "s.json"), services=_cat(tmp_path, SHARED))
    assert t._service_keys() == {"acme-ocr": "ACME_KEY", "own-key": "OWN_KEY"}
