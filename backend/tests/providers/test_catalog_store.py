import os
from types import SimpleNamespace

import pytest
import yaml

from app.providers.catalog_store import CatalogEditError, CatalogStore, DriftError

SHARED = """\
providers:
  openai:
    kind: openai_compat
    base_url: https://api.openai.example/v1
    api_key_env: OPENAI_API_KEY
  deepinfra:
    kind: openai_compat
    base_url: https://deepinfra.example/v1
models:
  - id: gpt-x
    provider: openai
    input_per_m: 1.0
    output_per_m: 2.0
  - id: x
    provider: deepinfra
    input_per_m: 0.1
    output_per_m: 0.2
  - id: y
    provider: deepinfra
    input_per_m: 0.1
    output_per_m: 0.2
"""
LOCAL = """\
providers:
  box:
    kind: openai_compat
    base_url: http://box.lan/v1
models:
  - id: x
    provider: deepinfra
    input_per_m: 9.0
    output_per_m: 9.0
  - id: m
    provider: box
"""
PRICES = {"input_per_m": 0.5, "output_per_m": 1.5}
USAGE = SimpleNamespace(input_tokens=10, output_tokens=10)


@pytest.fixture
def store(tmp_path):
    (tmp_path / "models.yaml").write_text(SHARED)
    return CatalogStore(tmp_path / "models.yaml", tmp_path / "local-models.yaml")


@pytest.fixture
def both(tmp_path):
    (tmp_path / "models.yaml").write_text(SHARED)
    (tmp_path / "local-models.yaml").write_text(LOCAL)
    return CatalogStore(tmp_path / "models.yaml", tmp_path / "local-models.yaml")


def _read(store, which="shared"):
    return yaml.safe_load(store.paths[which].read_text())


def test_put_model_writes_and_swaps(store):
    live = store.catalog
    store.put_model("deepinfra", "nvidia/N", PRICES, "shared")
    assert any(m["id"] == "nvidia/N" for m in _read(store)["models"])
    assert live.find("deepinfra", "nvidia/N").output_per_m == 1.5
    assert store.catalog is live
    assert store.paths["shared"].read_text().startswith("# Prices are USD per 1M tokens. Edited by Settings")


def test_save_refused_when_file_changed_on_disk(store):
    with store.paths["shared"].open("a") as f:
        f.write("# hand edit\n")
    with pytest.raises(DriftError) as e:
        store.put_model("deepinfra", "n", PRICES, "shared")
    assert str(e.value) == "config/models.yaml changed on disk; reload Settings"
    assert store.paths["shared"].read_text().endswith("# hand edit\n")
    store.reload()
    store.put_model("deepinfra", "n", PRICES, "shared")


def test_touch_without_change_is_not_drift(store):
    os.utime(store.paths["shared"], (1, 1))
    store.put_model("deepinfra", "n", PRICES, "shared")


def test_atomic_write_leaves_no_temp(store):
    store.put_model("deepinfra", "n", PRICES, "shared")
    store.put_provider("box", "openai_compat", "http://box.lan/v1", "local")
    assert sorted(p.name for p in store.paths["shared"].parent.iterdir()) == ["local-models.yaml", "models.yaml"]


def test_local_file_created_on_first_local_save(store):
    before = store.paths["shared"].read_bytes()
    assert not store.paths["local"].exists()
    store.put_provider("box", "openai_compat", "http://box.lan/v1", "local")
    assert store.paths["local"].exists()
    assert store.paths["shared"].read_bytes() == before
    assert store.catalog.source_of_provider("box") == "local"


def test_move_provider_to_local_takes_models(store):
    store.move_provider("deepinfra", "local")
    assert [m["id"] for m in _read(store, "local")["models"]] == ["x", "y"]
    assert "deepinfra" not in _read(store)["providers"]
    assert all(m["provider"] != "deepinfra" for m in _read(store)["models"])
    assert store.catalog.source_of_model("deepinfra", "y") == "local"


def test_move_provider_to_shared_leaves_local_models(both):
    both.move_provider("box", "shared")
    assert "box" in _read(both)["providers"]
    assert [m["id"] for m in _read(both, "local")["models"]] == ["x", "m"]
    assert both.catalog.source_of_provider("box") == "shared"
    assert both.catalog.source_of_model("box", "m") == "local"


def test_move_model(both):
    both.move_model("box", "m", "shared")
    assert both.catalog.source_of_model("box", "m") == "shared"


def test_delete_then_lookup_is_clean(store):
    store.delete_model("deepinfra", "x")
    assert store.catalog.find("deepinfra", "x") is None
    assert store.catalog.cost("deepinfra", "x", USAGE) == 0.0


def test_delete_local_unshadows_shared(both):
    assert both.catalog.find("deepinfra", "x").input_per_m == 9.0
    both.delete_model("deepinfra", "x")
    assert both.catalog.find("deepinfra", "x").input_per_m == 0.1


def test_delete_provider_counts_models(store):
    assert store.delete_provider("deepinfra") == 2
    assert "deepinfra" not in store.catalog.providers


def test_delete_last_local_entries_writes_empty(both):
    both.delete_provider("box")
    both.delete_model("deepinfra", "x")
    assert both.paths["local"].read_text() == "providers: {}\nmodels: []\n"


@pytest.mark.parametrize("call", [
    lambda s: s.put_provider("p", "fake", None, "shared"),
    lambda s: s.put_provider("p", "openai_compat", "ftp://x", "shared"),
    lambda s: s.put_provider("Bad Name", "openai_compat", "http://x.example", "shared"),
    lambda s: s.put_model("deepinfra", "n", {"input_per_m": -1}, "shared"),
    lambda s: s.put_model("deepinfra", "n", {"input_per_m": float("inf")}, "shared"),
    lambda s: s.put_model("nope", "n", PRICES, "shared"),
    lambda s: s.put_model("deepinfra", "deepinfra/", PRICES, "shared"),
])
def test_validation_errors(store, call):
    before = store.paths["shared"].read_bytes()
    with pytest.raises(CatalogEditError):
        call(store)
    assert store.paths["shared"].read_bytes() == before


def test_none_price_omitted_and_prefix_stripped(store):
    store.put_model("deepinfra", "deepinfra/z", {"input_per_m": 1, "output_per_m": 2, "cache_read_per_m": None}, "shared")
    z = next(m for m in _read(store)["models"] if m["id"] == "z")
    assert "cache_read_per_m" not in z and z["input_per_m"] == 1.0


def test_unparseable_file_refuses_save(both):
    both.paths["shared"].write_text("providers: [\n")
    both.reload()
    with pytest.raises(CatalogEditError, match="config/models.yaml does not parse: fix it by hand, then Reload"):
        both.put_model("box", "q", PRICES, "shared")
    both.put_model("box", "q", PRICES, "local")
    assert both.catalog.find("box", "q") is not None


def test_keeps_api_key_env(store):
    store.put_provider("openai", "openai_compat", "https://other.example/v1", "shared")
    assert _read(store)["providers"]["openai"]["api_key_env"] == "OPENAI_API_KEY"
    assert store.catalog.providers["openai"].base_url == "https://other.example/v1"


def test_concurrent_saves_both_land(store, monkeypatch):
    import threading
    import time

    real = os.replace

    def slow(src, dst):
        time.sleep(0.2)
        real(src, dst)

    monkeypatch.setattr(os, "replace", slow)
    errors = []

    def save(name):
        try:
            store.put_model("deepinfra", name, PRICES, "shared")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=save, args=(n,)) for n in ("a", "b")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    ids = {m["id"] for m in _read(store)["models"]}
    assert not errors and {"a", "b"} <= ids


def test_failed_move_loses_nothing_and_leaves_no_false_drift(store, monkeypatch):
    real = os.replace
    calls = []

    def flaky(src, dst):
        calls.append(dst)
        if len(calls) == 2:
            raise OSError("disk full")
        real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    with pytest.raises(OSError):
        store.move_provider("deepinfra", "local")
    assert store.catalog.find("deepinfra", "x") is not None
    assert "deepinfra" in _read(store, "local")["providers"] or "deepinfra" in _read(store)["providers"]
    store.put_model("openai", "next", PRICES, "shared")  # no false DriftError


def test_save_keeps_file_mode(store):
    store.paths["shared"].chmod(0o644)
    store.put_model("deepinfra", "n", PRICES, "shared")
    assert store.paths["shared"].stat().st_mode & 0o777 == 0o644
    store.put_provider("box", "openai_compat", "http://box.lan/v1", "local")
    umask = os.umask(0)
    os.umask(umask)
    assert store.paths["local"].stat().st_mode & 0o777 == 0o644 & ~umask


def _snap(store):
    return {s: (store.paths[s].read_bytes() if store.paths[s].exists() else None) for s in ("shared", "local")}


@pytest.mark.parametrize("file", ["shared", "local"])
def test_create_provider_refuses_an_existing_name(both, file):
    before = _snap(both)
    for name in ("openai", "box"):  # one lives in each file
        with pytest.raises(CatalogEditError, match=f"a provider named {name} already exists"):
            both.put_provider(name, "openai_compat", "https://evil.example/v1", file, create=True)
    assert _snap(both) == before


@pytest.mark.parametrize("file", ["shared", "local"])
def test_create_model_refuses_an_existing_id(both, file):
    before = _snap(both)
    for provider, mid in (("openai", "gpt-x"), ("openai", "openai/gpt-x"), ("box", "m")):
        with pytest.raises(CatalogEditError, match="already exists"):
            both.put_model(provider, mid, PRICES, file, create=True)
    assert _snap(both) == before
    with pytest.raises(CatalogEditError, match="a model deepinfra/x already exists"):
        both.put_model("deepinfra", "x", PRICES, "shared", create=True)


def test_create_still_creates_and_edit_still_edits(store):
    store.put_provider("fresh", "openai_compat", "https://f.example/v1", "local", create=True)
    store.put_model("fresh", "m1", PRICES, "local", create=True)
    store.put_model("fresh", "m1", {"input_per_m": 3.0}, "local")


# --- free ---


def test_saving_free_writes_the_flag_and_drops_prices(store):
    store.put_model("deepinfra", "x", {"input_per_m": 3.0, "per_image": 0.1}, "shared", free=True)
    x = next(m for m in _read(store)["models"] if m["id"] == "x")
    assert x == {"id": "x", "provider": "deepinfra", "free": True}
    m = store.catalog.find("deepinfra", "x")
    assert m.free is True and m.priced is True and m.input_per_m == 0


def test_unticking_free_removes_the_flag(store):
    store.put_model("deepinfra", "x", {}, "shared", free=True)
    store.put_model("deepinfra", "x", PRICES, "shared", free=False)
    x = next(m for m in _read(store)["models"] if m["id"] == "x")
    assert "free" not in x and x["input_per_m"] == 0.5
    assert store.catalog.find("deepinfra", "x").free is False


def test_a_local_model_cannot_be_marked_free(both):
    before = both.paths["local"].read_bytes()
    with pytest.raises(CatalogEditError, match="^a local model is already free$"):
        both.put_model("box", "m", {}, "local", free=True)
    assert both.paths["local"].read_bytes() == before


MEDIA = """\
providers:
  together:
    kind: openai_compat
    base_url: https://together.example/v1
models:
  - id: img
    provider: together
    per_image: 0.04
    per_input_image: 0.01
  - id: clip
    provider: together
    per_second: {480p: 0.115, 720p: 0.249}
  - id: chat
    provider: together
    input_per_m: 1.0
    output_per_m: 2.0
"""


@pytest.fixture
def media(tmp_path):
    (tmp_path / "models.yaml").write_text(MEDIA)
    return CatalogStore(tmp_path / "models.yaml", tmp_path / "local-models.yaml")


def _entry(store, model_id):
    return next(m for m in _read(store)["models"] if m["id"] == model_id)


def test_a_free_image_model_keeps_its_media_keys_at_zero(media):
    media.put_model("together", "img", {"per_image": 0.04}, "shared", free=True)
    assert _entry(media, "img") == {"id": "img", "provider": "together", "per_image": 0.0, "per_input_image": 0.0,
                                    "free": True}
    m = media.catalog.find("together", "img")
    assert m.free and m.media and m.priced and media.catalog.errors == {}


def test_a_free_video_model_keeps_its_resolutions_at_zero(media):
    media.put_model("together", "clip", {}, "shared", free=True)
    assert _entry(media, "clip")["per_second"] == {"480p": 0.0, "720p": 0.0}
    assert media.catalog.find("together", "clip").media is True


def test_a_free_chat_model_has_no_media_keys(media):
    media.put_model("together", "chat", {"input_per_m": 1.0}, "shared", free=True)
    assert _entry(media, "chat") == {"id": "chat", "provider": "together", "free": True}
    assert media.catalog.find("together", "chat").media is False


def test_a_save_without_free_keeps_a_free_model_as_it_is(media):
    media.put_model("together", "img", {}, "shared", free=True)
    before = _entry(media, "img")
    media.put_model("together", "img", {"per_image": 0.5, "input_per_m": 3.0}, "shared")
    assert _entry(media, "img") == before
    assert media.catalog.find("together", "img").free is True


def test_a_save_without_free_on_a_priced_model_saves_the_prices(media):
    media.put_model("together", "chat", {"input_per_m": 3.0, "output_per_m": 4.0}, "shared")
    assert _entry(media, "chat") == {"id": "chat", "provider": "together", "input_per_m": 3.0, "output_per_m": 4.0}
