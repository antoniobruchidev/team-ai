import pytest
from pydantic import ValidationError

from app.services.catalog import ServiceCatalog, ServiceInfo


def _write(path, text):
    path.write_text(text)
    return path


def test_load_shared_and_local_local_shadows(tmp_path):
    shared = _write(tmp_path / "shared.yaml", """
services:
  runpod-gpu: {title: Shared GPU, charge: hour, price: 0.69}
  pdf-parse: {title: PDF, charge: unit, unit: page, per: 1000, price: 1.5, key: PDFPARSE_API_KEY}
""")
    local = _write(tmp_path / "local.yaml", """
services:
  runpod-gpu: {title: Local GPU, charge: hour, price: 0.5}
""")
    cat = ServiceCatalog(shared, local)
    assert cat.errors == []
    assert set(cat.services) == {"runpod-gpu", "pdf-parse"}
    assert cat.find("runpod-gpu").title == "Local GPU"
    assert cat.source("runpod-gpu") == "local"
    assert cat.source("pdf-parse") == "shared"
    assert cat.source("nope") is None
    assert cat.find("nope") is None
    assert cat.find("pdf-parse").priced


def test_missing_files_are_empty(tmp_path):
    cat = ServiceCatalog(tmp_path / "a.yaml", tmp_path / "b.yaml")
    assert cat.services == {} and cat.errors == []


def test_broken_file_reported_other_kept(tmp_path):
    shared = _write(tmp_path / "shared.yaml", "services: [not, a, mapping]\n")
    local = _write(tmp_path / "local.yaml", "services:\n  gpu: {charge: hour, price: 1}\n")
    cat = ServiceCatalog(shared, local)
    assert len(cat.errors) == 1 and "shared.yaml" in cat.errors[0]
    assert list(cat.services) == ["gpu"]
    top = ServiceCatalog(_write(tmp_path / "t.yaml", "- a\n"), local)
    assert "t.yaml" in top.errors[0] and "gpu" in top.services


def test_unit_required_for_unit_refused_for_hour():
    with pytest.raises(ValidationError):
        ServiceInfo(id="a", charge="unit", price=1)
    with pytest.raises(ValidationError):
        ServiceInfo(id="a", charge="hour", unit="page", price=1)
    assert ServiceInfo(id="a", charge="unit", unit="page").unit == "page"


@pytest.mark.parametrize("bad", [
    {"id": "Bad_ID", "charge": "hour"}, {"id": "-a", "charge": "hour"},
    {"id": "a", "charge": "hour", "price": -1}, {"id": "a", "charge": "hour", "price": float("inf")},
    {"id": "a", "charge": "hour", "price": float("nan")},
    {"id": "a", "charge": "unit", "unit": "page", "per": 0}, {"id": "a", "charge": "day"},
])
def test_invalid_fields_refused(bad):
    with pytest.raises(ValidationError):
        ServiceInfo(**bad)


def test_cost_unit(tmp_path):
    shared = _write(tmp_path / "s.yaml", "services:\n  pdf: {charge: unit, unit: page, per: 1000, price: 1.5}\n")
    assert ServiceCatalog(shared, tmp_path / "l.yaml").cost("pdf", 340) == pytest.approx(0.51)


def test_cost_hour(tmp_path):
    shared = _write(tmp_path / "s.yaml", "services:\n  gpu: {charge: hour, price: 0.69}\n")
    assert ServiceCatalog(shared, tmp_path / "l.yaml").cost("gpu", 1.5) == pytest.approx(1.035)


def test_cost_unknown_or_unpriced_is_zero(tmp_path):
    shared = _write(tmp_path / "s.yaml", "services:\n  gpu: {charge: hour}\n")
    cat = ServiceCatalog(shared, tmp_path / "l.yaml")
    assert not cat.find("gpu").priced
    assert cat.cost("gpu", 5) == 0.0
    assert cat.cost("nope", 5) == 0.0


def test_bad_key_name_refused():
    with pytest.raises(ValidationError):
        ServiceInfo(id="a", charge="hour", key="lower-case")
    assert ServiceInfo(id="a", charge="hour", key="RUNPOD_API_KEY").key == "RUNPOD_API_KEY"


def test_replace_with_swaps_in_place(tmp_path):
    a = ServiceCatalog(tmp_path / "x.yaml", tmp_path / "y.yaml")
    b = ServiceCatalog(_write(tmp_path / "s.yaml", "services:\n  gpu: {charge: hour, price: 1}\n"), tmp_path / "y.yaml")
    a.replace_with(b)
    assert a.find("gpu") is not None and a.source("gpu") == "shared"


REDIS = "local_services:\n  redis: {address: '127.0.0.1:6379', tests: open}\n"


def test_local_services_load_from_the_local_file(tmp_path):
    cat = ServiceCatalog(tmp_path / "shared.yaml", _write(tmp_path / "local.yaml", REDIS))
    assert cat.errors == []
    assert cat.find_local("redis").port == 6379
    assert cat.find("redis") is None
    assert [i.id for i in cat.local_of(["nope", "redis"])] == ["redis"]


def test_local_services_in_the_shared_file_are_an_error(tmp_path):
    cat = ServiceCatalog(_write(tmp_path / "shared.yaml", REDIS), tmp_path / "local.yaml")
    assert cat.local == {}
    assert any("local services belong in the local file" in e and "shared.yaml" in e for e in cat.errors)


def test_a_local_id_that_is_also_a_paid_service_is_an_error(tmp_path):
    shared = _write(tmp_path / "shared.yaml", "services:\n  redis: {charge: hour, price: 1}\n")
    cat = ServiceCatalog(shared, _write(tmp_path / "local.yaml", REDIS))
    assert cat.local == {}
    assert cat.find("redis") is not None
    assert any("local.yaml" in e and "redis" in e for e in cat.errors)
