import asyncio
from pathlib import Path

import pytest

from app.operator.agents.opencode_config import ProviderKeyError
from app.operator.proxy.credentials import EnvKeySource
from app.providers.catalog import Catalog

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def cat():
    return Catalog(REPO / "config" / "models.yaml")


def header(src, provider):
    return asyncio.run(src.header(provider))


def test_anthropic_header(cat, tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"{cat.providers['anthropic'].api_key_env}=sk-test-a\n")
    assert header(EnvKeySource(cat, env), "anthropic") == ("x-api-key", "sk-test-a")


def test_openai_compat_header(cat, tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"{cat.providers['deepinfra'].api_key_env}=sk-test-d\n")
    assert header(EnvKeySource(cat, env), "deepinfra") == ("Authorization", "Bearer sk-test-d")


def test_missing_or_blank_key(cat, tmp_path):
    name = cat.providers["deepinfra"].api_key_env
    src = EnvKeySource(cat, tmp_path / ".env")  # no file
    with pytest.raises(ProviderKeyError) as e:
        header(src, "deepinfra")
    assert str(e.value) == f"set {name} in .env"
    (tmp_path / ".env").write_text(f"{name}=  \n")
    with pytest.raises(ProviderKeyError, match=f"set {name} in .env"):
        header(src, "deepinfra")


def test_unknown_provider(cat, tmp_path):
    with pytest.raises(ProviderKeyError, match="nope"):
        header(EnvKeySource(cat, tmp_path / ".env"), "nope")


def test_key_is_read_fresh(cat, tmp_path):
    name = cat.providers["deepinfra"].api_key_env
    env = tmp_path / ".env"
    src = EnvKeySource(cat, env)
    env.write_text(f"{name}=one\n")
    assert header(src, "deepinfra")[1] == "Bearer one"
    env.write_text(f"{name}=two\n")
    assert header(src, "deepinfra")[1] == "Bearer two"
