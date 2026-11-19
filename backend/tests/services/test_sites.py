import pytest
import yaml
from pydantic import ValidationError

from app.services.catalog import ServiceCatalog, ServiceFields
from app.services.sites import host_allowed, site_problem
from app.services.store import ServiceStore


@pytest.mark.parametrize("p", ["huggingface.co", "*.proxy.runpod.net", "a-b.example.org"])
def test_good_patterns(p):
    assert site_problem(p) is None


@pytest.mark.parametrize(
    "p",
    ["*", "*.com.", "10.0.0.1", "[::1]", "example.com:443", "https://example.com",
     "Example.com", "a..b", "*.*.example.com", "example.com/x", ""],
)
def test_bad_patterns(p):
    assert site_problem(p) is not None


def test_site_length_limit():
    assert site_problem("a" * 250 + ".com") is not None


def test_wildcard_matches_subdomains_not_apex():
    assert host_allowed("abc-8188.proxy.runpod.net", ["*.proxy.runpod.net"])
    assert not host_allowed("proxy.runpod.net", ["*.proxy.runpod.net"])
    assert not host_allowed("evilproxy.runpod.net", ["*.proxy.runpod.net"])
    assert host_allowed("HuggingFace.co.", ["huggingface.co"])  # case and a trailing dot are normalised


def test_service_fields_validate_sites():
    with pytest.raises(ValidationError):
        ServiceFields(charge="hour", sites=["10.0.0.1"])
    with pytest.raises(ValidationError):
        ServiceFields(charge="hour", sites=["a.example.com"] * 2)  # unique
    with pytest.raises(ValidationError):
        ServiceFields(charge="hour", sites=[f"a{i}.example.com" for i in range(51)])  # at most 50
    assert ServiceFields(charge="hour", price=0, sites=["example.com"]).sites == ["example.com"]


def _files(tmp_path):
    shared, local = tmp_path / "shared.yaml", tmp_path / "local.yaml"
    shared.write_text(
        "services:\n"
        "  hf: {charge: hour, price: 0, sites: [huggingface.co, example.com]}\n"
        "  plain: {charge: hour, price: 0}\n"
    )
    local.write_text("services:\n  pod: {charge: hour, price: 1, sites: ['*.example.org', example.com]}\n")
    return shared, local


def test_catalog_sites_of(tmp_path):
    cat = ServiceCatalog(*_files(tmp_path))
    assert cat.sites_of(["pod", "hf", "plain", "nope"]) == ["*.example.org", "example.com", "huggingface.co"]
    assert cat.sites_of(["nope"]) == []


def test_sites_round_trip_through_the_store(tmp_path):
    shared, local = _files(tmp_path)
    cat = ServiceCatalog(shared, local)
    store = ServiceStore(shared, local, cat)
    store.put_service("new", {"charge": "hour", "price": 0, "sites": ["a.example.com", "*.b.example.org"]}, "local", create=True)
    assert yaml.safe_load(local.read_text())["services"]["new"]["sites"] == ["a.example.com", "*.b.example.org"]
    reloaded = ServiceCatalog(shared, local)
    assert reloaded.find("new").sites == ["a.example.com", "*.b.example.org"]
    assert cat.find("new").sites == ["a.example.com", "*.b.example.org"]
