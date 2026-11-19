import pytest
import yaml

from app.providers.catalog_store import CatalogEditError, DriftError
from app.services.catalog import ServiceCatalog
from app.services.store import ServiceStore

SHARED = """\
services:
  pdf-parse: {title: PDF, charge: unit, unit: page, per: 1000, price: 1.5, key: PDFPARSE_API_KEY}
"""
LOCAL = """\
services:
  runpod-gpu: {title: GPU, charge: hour, price: 0.69}
"""
GPU = {"title": "GPU", "charge": "hour", "price": 0.69}


@pytest.fixture
def env(tmp_path):
    shared, local = tmp_path / "external-resources.yaml", tmp_path / "local-external-resources.yaml"
    shared.write_text(SHARED)
    local.write_text(LOCAL)
    cat = ServiceCatalog(shared, local)
    return ServiceStore(shared, local, cat), cat, shared, local


def _ids(path):
    return set((yaml.safe_load(path.read_text()) or {}).get("services") or {})


def test_put_new_defaults_to_given_file(env):
    store, cat, shared, local = env
    store.put_service("ocr", {"charge": "unit", "unit": "page", "price": 2}, "shared")
    assert "ocr" in _ids(shared) and "ocr" not in _ids(local)
    assert cat.source("ocr") == "shared" and cat.find("ocr").price == 2


def test_create_never_overwrites(env):
    store, cat, shared, _ = env
    before = shared.read_text()
    with pytest.raises(CatalogEditError) as e:
        store.put_service("pdf-parse", {"charge": "hour", "price": 1}, "local", create=True)
    assert str(e.value) == "pdf-parse exists already"
    assert shared.read_text() == before
    with pytest.raises(CatalogEditError, match="runpod-gpu exists already"):
        store.put_service("runpod-gpu", GPU, "shared", create=True)


def test_put_existing_stays_in_its_file(env):
    store, cat, shared, local = env
    store.put_service("pdf-parse", {"title": "PDF", "charge": "unit", "unit": "page", "price": 9}, "local")
    assert "pdf-parse" in _ids(shared) and "pdf-parse" not in _ids(local)
    assert cat.find("pdf-parse").price == 9 and cat.source("pdf-parse") == "shared"


def test_delete_returns_entry(env):
    store, cat, shared, local = env
    gone = store.delete_service("pdf-parse")
    assert gone.id == "pdf-parse" and gone.per == 1000 and gone.key == "PDFPARSE_API_KEY"
    assert _ids(shared) == set() and cat.find("pdf-parse") is None
    with pytest.raises(CatalogEditError):
        store.delete_service("pdf-parse")


def test_move_shared_to_local(env):
    store, cat, shared, local = env
    store.move_service("pdf-parse", "local")
    assert _ids(shared) == set() and _ids(local) == {"runpod-gpu", "pdf-parse"}
    assert cat.source("pdf-parse") == "local" and cat.find("pdf-parse").per == 1000


def test_drift_refused(env):
    store, cat, shared, _ = env
    shared.write_text(SHARED + "# edited by hand\n")
    edited = shared.read_text()
    with pytest.raises(DriftError) as e:
        store.put_service("ocr", {"charge": "hour", "price": 1}, "shared")
    assert str(e.value) == f"config/{shared.name} changed on disk; reload Settings"
    assert shared.read_text() == edited
    store.reload()
    store.put_service("ocr", {"charge": "hour", "price": 1}, "shared")
    assert "ocr" in _ids(shared)


def test_add_if_missing_never_overwrites(env):
    store, cat, shared, local = env
    assert store.add_if_missing("ocr", {"charge": "hour"}) is True
    assert "ocr" in _ids(local) and cat.find("ocr").price is None
    before = (shared.read_text(), local.read_text())
    assert store.add_if_missing("ocr", {"charge": "hour", "price": 5}) is False
    assert store.add_if_missing("pdf-parse", {"charge": "hour", "price": 5}) is False
    assert (shared.read_text(), local.read_text()) == before


@pytest.mark.parametrize(
    "id,fields",
    [
        ("Bad_Id", {"charge": "hour"}),
        ("ocr", {"charge": "unit"}),
        ("ocr", {"charge": "hour", "price": -1}),
        ("ocr", {"charge": "hour", "key": "lower"}),
        ("ocr", {"charge": "hour", "id": "x"}),
    ],
)
def test_invalid_fields_refused_nothing_written(env, id, fields):
    store, cat, shared, local = env
    before = (shared.read_text(), local.read_text())
    with pytest.raises(CatalogEditError):
        store.put_service(id, fields, "local")
    assert (shared.read_text(), local.read_text()) == before
    assert cat.find(id) is None


def test_missing_local_file_created_and_emptied(env, tmp_path):
    store, cat, shared, local = env
    local.unlink()
    store.reload()
    store.put_service("ocr", {"charge": "hour"}, "local")
    assert _ids(local) == {"ocr"}
    store.delete_service("ocr")
    assert local.read_text() == "services: {}\n"


REDIS = {"address": "127.0.0.1:6379", "tests": "open"}


def test_saving_a_paid_service_keeps_local_services(env):
    store, cat, _, local = env
    store.put_local_service("redis", REDIS)
    store.put_service("gpu2", GPU, "local")
    assert "redis" in cat.local and "gpu2" in cat.services
    assert "redis" in yaml.safe_load(local.read_text())["local_services"]


def test_put_local_service_refuses_an_id_used_by_a_paid_service(env):
    store, cat, _, _ = env
    store.put_service("gpu2", GPU, "local")
    with pytest.raises(CatalogEditError, match="gpu2 is a paid service already"):
        store.put_local_service("gpu2", REDIS)
    store.put_local_service("redis", REDIS)
    with pytest.raises(CatalogEditError, match="redis is a local service already"):
        store.put_service("redis", GPU, "local")
    with pytest.raises(CatalogEditError, match="exists already"):
        store.put_local_service("redis", REDIS, create=True)


def test_delete_local_service_returns_it(env):
    store, cat, _, local = env
    store.put_local_service("redis", REDIS)
    gone = store.delete_local_service("redis")
    assert gone.id == "redis" and gone.port == 6379
    assert cat.local == {} and "redis" not in (yaml.safe_load(local.read_text()) or {}).get("local_services", {})
    with pytest.raises(CatalogEditError):
        store.delete_local_service("redis")


def test_add_if_missing_refuses_a_local_id(env):
    store, cat, _, _ = env
    store.put_local_service("redis", REDIS)
    with pytest.raises(CatalogEditError, match="redis is a local service already"):
        store.add_if_missing("redis", GPU)
    assert cat.find("redis") is None
