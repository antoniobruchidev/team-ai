import pytest

from app.config import Settings
from app.providers import registry
from app.providers.base import Done, Message, ProviderError, ProviderRequest, TextDelta
from app.providers.catalog import Catalog
from app.providers.fake import FakeProvider
from app.providers.openai_compat import OpenAICompatProvider


@pytest.fixture(autouse=True)
def _clear_cache():
    registry._cache.clear()
    yield
    registry._cache.clear()


@pytest.fixture
def catalog():
    return Catalog(Settings().models_yaml)


def test_missing_key_raises(catalog):
    with pytest.raises(ProviderError, match="missing API key: set OPENAI_API_KEY in .env"):
        registry.get_provider("openai", catalog, {})
    with pytest.raises(ProviderError, match="missing API key"):
        registry.get_provider("anthropic", catalog, {"ANTHROPIC_API_KEY": ""})
    with pytest.raises(ProviderError, match="unknown provider: nope"):
        registry.get_provider("nope", catalog, {})


async def test_fake_provider_from_catalog(catalog):
    p = registry.get_provider("fake", catalog, {})
    assert isinstance(p, FakeProvider)
    assert registry.get_provider("fake", catalog, {}) is p

    req = ProviderRequest(model="fake-echo", messages=[
        Message(role="user", content="first"), Message(role="assistant", content="x"),
        Message(role="user", content="echo me please"),
    ])
    events = [e async for e in p.stream(req)]
    deltas = [e for e in events if isinstance(e, TextDelta)]
    assert len(deltas) == 3
    assert "".join(d.text for d in deltas) == "echo me please"
    assert events[-1] == Done(text="echo me please", usage={"input_tokens": 10, "output_tokens": 5},
                              stop_reason="end_turn", model="fake-echo")


async def test_fake_provider_reply_callable():
    p = FakeProvider(reply=lambda req: f"model={req.model}")
    events = [e async for e in p.stream(ProviderRequest(model="m", messages=[]))]
    assert events[-1].text == "model=m"


def test_openai_compat_built_without_key_for_local(catalog):
    p = registry.get_provider("local", catalog, {})
    assert isinstance(p, OpenAICompatProvider)
    assert p.name == "local"


def test_unknown_kind_raises(catalog):
    from app.providers.catalog import ProviderConfig
    catalog.providers["weird"] = ProviderConfig.model_construct(name="weird", kind="bogus", base_url=None, api_key_env=None)
    with pytest.raises(ProviderError, match="unknown provider kind: bogus"):
        registry.get_provider("weird", catalog, {})
