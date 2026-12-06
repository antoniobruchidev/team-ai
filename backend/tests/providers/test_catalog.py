from types import SimpleNamespace

from app.config import Settings
from app.providers.catalog import Catalog


def test_cost_opus():
    c = Catalog(Settings().models_yaml)
    assert c.cost("anthropic", "claude-opus-5-5", SimpleNamespace(input_tokens=1_000_000, output_tokens=1_000_000)) == 24.0


def test_unknown_model_cost_zero():
    assert Catalog(Settings().models_yaml).cost("anthropic", "nope", SimpleNamespace(input_tokens=10, output_tokens=10)) == 0.0


# --- two files, cache prices, local rule, provider-aware cost ---
from types import SimpleNamespace

import pytest

from app.providers.hosts import is_local_url


def _w(path, text):
    path.write_text(text)
    return path


def _usage(**kw):
    base = dict(input_tokens=0, output_tokens=0, cache_write_tokens=0, cache_read_tokens=0)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8001/v1",
        "http://127.0.0.1/v1",
        "http://[::1]/v1",
        "http://10.1.2.3/v1",
        "http://172.20.0.5/v1",
        "http://192.168.1.9:8000/v1",
        "http://[fd00::1]/v1",
        "http://box.lan/v1",
        "http://gpu.local/v1",
        "http://x.internal/v1",
    ],
)
def test_is_local_url_true(url):
    assert is_local_url(url) is True


@pytest.mark.parametrize("url", ["https://api.deepinfra.com/v1/openai", "http://172.32.0.1/v1", None, ""])
def test_is_local_url_false(url):
    assert is_local_url(url) is False


def test_provider_local_property():
    c = Catalog(Settings().models_yaml)
    assert c.providers["local"].local is True
    assert c.providers["deepinfra"].local is False


def test_local_file_overrides_shared(tmp_path):
    shared = _w(
        tmp_path / "s.yaml",
        "providers:\n  p: {kind: openai_compat, base_url: 'http://a.example/v1'}\n"
        "models:\n  - {id: m, provider: p, input_per_m: 1}\n",
    )
    local = _w(
        tmp_path / "l.yaml",
        "providers:\n  p: {kind: openai_compat, base_url: 'http://b.example/v1'}\n"
        "models:\n  - {id: m, provider: p, input_per_m: 2}\n",
    )
    c = Catalog(shared, local)
    assert c.providers["p"].base_url == "http://b.example/v1"
    assert c.find("p", "m").input_per_m == 2
    assert c.source_of_model("p", "m") == "local"
    assert c.source_of_provider("p") == "local"
    assert c.shadowed("p", "m") is True
    assert len([m for m in c.models if m.id == "m"]) == 1


def test_local_model_under_shared_provider(tmp_path):
    shared = _w(tmp_path / "s.yaml", "providers:\n  p: {kind: fake}\n")
    local = _w(tmp_path / "l.yaml", "models:\n  - {id: m, provider: p}\n")
    c = Catalog(shared, local)
    assert [m.id for m in c.models] == ["m"]
    assert c.source_of_model("p", "m") == "local"
    assert c.source_of_provider("p") == "shared"
    assert c.shadowed("p", "m") is False


def test_missing_local_file_is_empty(tmp_path):
    shared = _w(tmp_path / "s.yaml", "providers:\n  p: {kind: fake}\nmodels:\n  - {id: m, provider: p}\n")
    c = Catalog(shared, tmp_path / "nope.yaml")
    assert [m.id for m in c.models] == ["m"]
    assert c.errors == {}


def test_bad_file_reports_error_and_keeps_other(tmp_path):
    shared = _w(tmp_path / "s.yaml", "providers:\n  p: {kind: fake}\nmodels:\n  - {id: m, provider: p}\n")
    local = _w(tmp_path / "l.yaml", "providers: [unclosed")
    c = Catalog(shared, local)
    assert "local" in c.errors and "shared" not in c.errors
    assert [m.id for m in c.models] == ["m"]


def test_non_mapping_file_is_an_error(tmp_path):
    shared = _w(tmp_path / "s.yaml", "- a\n- b\n")
    c = Catalog(shared)
    assert "shared" in c.errors
    assert c.models == [] and c.providers == {}


def test_prefixed_id_is_normalised(tmp_path):
    shared = _w(
        tmp_path / "s.yaml",
        "providers:\n  deepinfra: {kind: fake}\nmodels:\n  - {id: deepinfra/x, provider: deepinfra}\n",
    )
    c = Catalog(shared)
    assert c.find("deepinfra", "x") is not None
    assert c.find("deepinfra", "deepinfra/x") is c.find("deepinfra", "x")
    assert c.models[0].id == "x"


def test_cost_uses_cache_prices_and_falls_back(tmp_path):
    body = "providers:\n  p: {kind: fake}\nmodels:\n  - {id: m, provider: p, input_per_m: 2, output_per_m: 10%s}\n"
    u = _usage(
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_write_tokens=1_000_000,
        cache_read_tokens=1_000_000,
    )
    c = Catalog(_w(tmp_path / "a.yaml", body % ", cache_write_per_m: 2.5, cache_read_per_m: 0.2"))
    assert c.cost("p", "m", u) == pytest.approx(2 + 10 + 2.5 + 0.2)
    c = Catalog(_w(tmp_path / "b.yaml", body % ""))
    assert c.cost("p", "m", u) == pytest.approx(2 + 10 + 2 + 2)


def test_cost_without_cache_counts(tmp_path):
    shared = _w(tmp_path / "s.yaml", "providers:\n  p: {kind: fake}\nmodels:\n  - {id: m, provider: p, input_per_m: 2}\n")
    plain = SimpleNamespace(input_tokens=1_000_000, output_tokens=0)
    assert Catalog(shared).cost("p", "m", plain) == pytest.approx(2.0)


def test_cost_matches_provider(tmp_path):
    shared = _w(
        tmp_path / "s.yaml",
        "providers:\n  a: {kind: fake}\n  b: {kind: fake}\nmodels:\n"
        "  - {id: m, provider: a, input_per_m: 1}\n  - {id: m, provider: b, input_per_m: 5}\n",
    )
    c = Catalog(shared)
    u = _usage(input_tokens=1_000_000)
    assert c.cost("b", "m", u) == 5.0
    assert c.cost("c", "m", u) == 0.0


def test_priced(tmp_path):
    shared = _w(
        tmp_path / "s.yaml",
        "providers:\n  p: {kind: fake}\nmodels:\n  - {id: a, provider: p, output_per_m: 1}\n"
        "  - {id: b, provider: p, input_per_m: 0, output_per_m: 0}\n  - {id: c, provider: p}\n",
    )
    c = Catalog(shared)
    assert c.find("p", "a").priced is True
    assert c.find("p", "b").priced is False
    assert c.find("p", "c").priced is False


def test_replace_with_swaps_in_place(tmp_path):
    f1 = _w(tmp_path / "1.yaml", "providers:\n  one: {kind: fake}\n")
    f2 = _w(tmp_path / "2.yaml", "providers:\n  two: {kind: fake}\n")
    c = Catalog(f1)
    ref = c
    c.replace_with(Catalog(f2))
    assert list(ref.providers) == ["two"]


# --- a hosted model marked free ---


def test_a_free_model_is_priced_and_not_token_priced(tmp_path):
    shared = _w(tmp_path / "s.yaml", "providers:\n  p: {kind: openai_compat, base_url: https://p.example/v1}\n"
                "models:\n  - {id: m, provider: p, free: true}\n  - {id: n, provider: p}\n")
    c = Catalog(shared)
    m = c.find("p", "m")
    assert m.free is True and m.priced is True and m.token_priced is False
    assert c.find("p", "n").free is False
    assert c.cost("p", "m", _usage(input_tokens=1_000_000, output_tokens=1_000_000)) == 0.0


@pytest.mark.parametrize("price", ["input_per_m: 1", "per_image: 0.04", "per_second: {720p: 0.2}"])
def test_free_with_a_price_is_a_catalog_error(tmp_path, price):
    shared = _w(tmp_path / "s.yaml", "providers:\n  p: {kind: openai_compat, base_url: https://p.example/v1}\n"
                "models:\n  - {id: ok, provider: p, input_per_m: 1}\n")
    local = _w(tmp_path / "l.yaml", f"models:\n  - {{id: m, provider: p, free: true, {price}}}\n")
    c = Catalog(shared, local)
    assert c.errors == {"local": "p/m: a free model has no prices"}
    assert c.find("p", "ok") is not None and c.find("p", "m") is None


def test_free_with_zero_prices_is_fine(tmp_path):
    shared = _w(tmp_path / "s.yaml", "providers:\n  p: {kind: fake}\n"
                "models:\n  - {id: m, provider: p, free: true, input_per_m: 0, per_second: {720p: 0}}\n")
    c = Catalog(shared)
    assert c.errors == {} and c.find("p", "m").free is True


def test_free_round_trips_through_the_file(tmp_path):
    from app.providers.catalog_store import CatalogStore

    shared = _w(tmp_path / "s.yaml", "providers:\n  p: {kind: openai_compat, base_url: https://p.example/v1}\n"
                "models:\n  - {id: m, provider: p, free: true}\n")
    store = CatalogStore(shared, tmp_path / "l.yaml")
    store.move_model("p", "m", "local")
    assert store.catalog.find("p", "m").free is True and store.catalog.source_of_model("p", "m") == "local"
    store.move_model("p", "m", "shared")
    assert store.catalog.find("p", "m").free is True
    store.reload()
    assert store.catalog.errors == {} and store.catalog.find("p", "m").free is True
