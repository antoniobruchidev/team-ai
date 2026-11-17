import stat

import pytest

from app.providers import registry
from app.providers.base import ProviderError
from app.providers.catalog import Catalog
from app.providers.keys import KeySource
from app.operator.agents.opencode_config import ProviderKeyError

YAML = """
providers:
  deepinfra:
    kind: openai_compat
    base_url: https://api.deepinfra.com/v1/openai
    api_key_env: DEEPINFRA_API_KEY
  box:
    kind: openai_compat
    base_url: http://box.lan/v1
    api_key_env: BOX_API_KEY
  anthropic:
    kind: anthropic
    api_key_env: ANTHROPIC_API_KEY
"""


@pytest.fixture(autouse=True)
def _clear_cache():
    registry._cache.clear()
    yield
    registry._cache.clear()


@pytest.fixture
def catalog(tmp_path):
    p = tmp_path / "models.yaml"
    p.write_text(YAML)
    return Catalog(p)


def make(catalog, tmp_path, environ=None):
    return KeySource(catalog, tmp_path / "keys", tmp_path / ".env", environ=environ or {})


def test_saved_key_wins_over_env(catalog, tmp_path):
    (tmp_path / ".env").write_text("DEEPINFRA_API_KEY=envkey\n")
    ks = make(catalog, tmp_path)
    assert ks.key("deepinfra") == "envkey" and ks.state("deepinfra") == "env"
    ks.set_key("deepinfra", "savedkey")
    assert ks.key("deepinfra") == "savedkey" and ks.state("deepinfra") == "saved"
    ks.remove_key("deepinfra")
    assert ks.key("deepinfra") == "envkey" and ks.state("deepinfra") == "env"


def test_environ_fallback(catalog, tmp_path):
    ks = make(catalog, tmp_path, {"DEEPINFRA_API_KEY": "proc"})
    assert ks.key("deepinfra") == "proc"


def test_state_not_needed_for_local(catalog, tmp_path):
    assert make(catalog, tmp_path).state("box") == "not_needed"


def test_state_none_for_cloud_without_key(catalog, tmp_path):
    ks = make(catalog, tmp_path)
    assert ks.state("deepinfra") == "none" and ks.key("deepinfra") is None


def test_saved_file_mode_0600(catalog, tmp_path):
    ks = make(catalog, tmp_path)
    ks.set_key("deepinfra", " k1 ")
    f = tmp_path / "keys" / "deepinfra"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert ks.key("deepinfra") == "k1"


@pytest.mark.parametrize("bad", ["", "   ", "a b", "a\nb", "a\tb"])
def test_set_key_rejects_blank_and_multiline(catalog, tmp_path, bad):
    with pytest.raises(ValueError):
        make(catalog, tmp_path).set_key("deepinfra", bad)


async def test_header_message_without_key(catalog, tmp_path):
    with pytest.raises(ProviderKeyError) as e:
        await make(catalog, tmp_path).header("deepinfra")
    assert str(e.value) == "add a key for deepinfra in Settings → Models"
    with pytest.raises(ProviderKeyError, match="nope is not in config/models.yaml"):
        await make(catalog, tmp_path).header("nope")


async def test_header_shapes(catalog, tmp_path):
    ks = make(catalog, tmp_path, {"DEEPINFRA_API_KEY": "d", "ANTHROPIC_API_KEY": "a"})
    assert await ks.header("deepinfra") == ("Authorization", "Bearer d")
    assert await ks.header("anthropic") == ("x-api-key", "a")


def test_saved_key_replaces_cached_provider(catalog, tmp_path):
    ks = make(catalog, tmp_path)
    ks.set_key("deepinfra", "A")
    p1 = registry.get_provider("deepinfra", catalog, ks)
    assert p1._api_key == "A"
    ks.set_key("deepinfra", "B")
    p2 = registry.get_provider("deepinfra", catalog, ks)
    assert p2 is not p1 and p2._api_key == "B"


def test_missing_key_message(catalog, tmp_path):
    with pytest.raises(ProviderError, match="missing API key: add a key for deepinfra in Settings → Models"):
        registry.get_provider("deepinfra", catalog, make(catalog, tmp_path))


def test_deleted_provider_unknown_after_swap(catalog, tmp_path):
    ks = make(catalog, tmp_path, {"DEEPINFRA_API_KEY": "x"})
    registry.get_provider("deepinfra", catalog, ks)
    del catalog.providers["deepinfra"]
    with pytest.raises(ProviderError, match="unknown provider: deepinfra"):
        registry.get_provider("deepinfra", catalog, ks)


def test_changed_base_url_rebuilds(catalog, tmp_path):
    ks = make(catalog, tmp_path, {"DEEPINFRA_API_KEY": "x"})
    p1 = registry.get_provider("deepinfra", catalog, ks)
    catalog.providers["deepinfra"] = catalog.providers["deepinfra"].model_copy(update={"base_url": "https://other/v1"})
    assert registry.get_provider("deepinfra", catalog, ks) is not p1


def test_key_never_in_repr(catalog, tmp_path):
    ks = make(catalog, tmp_path, {"DEEPINFRA_API_KEY": "sekret-env"})
    ks.set_key("anthropic", "sekret-saved")
    for s in (repr(ks), str(ks)):
        assert "sekret" not in s


@pytest.mark.parametrize("name", ["../x", "/abs", 1, "A", "a/b"])
def test_provider_name_cannot_leave_keys_dir(catalog, tmp_path, name):
    from app.providers.catalog import ProviderConfig

    catalog.providers[name] = ProviderConfig.model_construct(
        name=str(name), kind="openai_compat", base_url="https://x/v1", api_key_env=None)
    ks = make(catalog, tmp_path)
    outside = tmp_path / "x"
    outside.write_text("planted")
    with pytest.raises(ValueError) as e:
        ks.set_key(name, "k")
    assert str(name) not in str(e.value)
    with pytest.raises(ValueError):
        ks.remove_key(name)
    assert outside.read_text() == "planted"
    assert ks.key(name) is None
    assert sorted(p.name for p in tmp_path.iterdir() if p.name != "keys") == ["models.yaml", "x"]


def test_changed_env_key_rebuilds_cached_provider(catalog, tmp_path):
    ks = make(catalog, tmp_path)
    env = tmp_path / ".env"
    env.write_text("DEEPINFRA_API_KEY=A\n")
    p1 = registry.get_provider("deepinfra", catalog, ks)
    assert registry.get_provider("deepinfra", catalog, ks) is p1
    env.write_text("DEEPINFRA_API_KEY=B\n")
    p2 = registry.get_provider("deepinfra", catalog, ks)
    assert p2 is not p1 and p2._api_key == "B"
