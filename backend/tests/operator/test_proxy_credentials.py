import asyncio
from pathlib import Path

import pytest

from app.operator.agents.opencode_config import ProviderKeyError
from app.providers.catalog import Catalog
from app.providers.keys import KeySource

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def cat():
    return Catalog(REPO / "config" / "models.yaml")


def source(cat, tmp_path, env_file=None):
    return KeySource(cat, tmp_path / "keys", env_file or tmp_path / ".env", environ={})


def header(src, provider):
    return asyncio.run(src.header(provider))


def test_anthropic_header(cat, tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"{cat.providers['anthropic'].api_key_env}=sk-test-a\n")
    assert header(source(cat, tmp_path, env), "anthropic") == ("x-api-key", "sk-test-a")


def test_openai_compat_header(cat, tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"{cat.providers['deepinfra'].api_key_env}=sk-test-d\n")
    assert header(source(cat, tmp_path, env), "deepinfra") == ("Authorization", "Bearer sk-test-d")


def test_missing_or_blank_key(cat, tmp_path):
    name = cat.providers["deepinfra"].api_key_env
    src = source(cat, tmp_path)  # no file
    with pytest.raises(ProviderKeyError) as e:
        header(src, "deepinfra")
    assert str(e.value) == "add a key for deepinfra in Settings \u2192 Models"
    (tmp_path / ".env").write_text(f"{name}=  \n")
    with pytest.raises(ProviderKeyError, match="add a key for deepinfra in Settings"):
        header(src, "deepinfra")


def test_unknown_provider(cat, tmp_path):
    with pytest.raises(ProviderKeyError, match="nope"):
        header(source(cat, tmp_path), "nope")


def test_saved_key_is_read_fresh(cat, tmp_path):
    src = source(cat, tmp_path)
    src.set_key("deepinfra", "one")
    assert header(src, "deepinfra")[1] == "Bearer one"
    src.set_key("deepinfra", "two")
    assert header(src, "deepinfra")[1] == "Bearer two"
