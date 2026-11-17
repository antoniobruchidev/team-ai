import pytest

from app.config import Settings
from app.providers import registry
from app.providers.base import Done, Message, ProviderError, ProviderRequest, TextDelta
from app.providers.catalog import Catalog
from app.providers.keys import KeySource
from app.providers.fake import FakeProvider
from app.providers.openai_compat import OpenAICompatProvider


def _ks(catalog, tmp_path, environ=None):
    return KeySource(catalog, tmp_path / "keys", tmp_path / ".env", environ=environ or {})


@pytest.fixture(autouse=True)
def _clear_cache():
    registry._cache.clear()
    yield
    registry._cache.clear()


@pytest.fixture
def catalog():
    return Catalog(Settings().models_yaml)


def test_missing_key_raises(catalog, tmp_path):
    ks = _ks(catalog, tmp_path)
    with pytest.raises(ProviderError, match="missing API key: add a key for openai in Settings"):
        registry.get_provider("openai", catalog, ks)
    with pytest.raises(ProviderError, match="missing API key"):
        registry.get_provider("anthropic", catalog, _ks(catalog, tmp_path, {"ANTHROPIC_API_KEY": ""}))
    with pytest.raises(ProviderError, match="unknown provider: nope"):
        registry.get_provider("nope", catalog, ks)


async def test_fake_provider_from_catalog(catalog, tmp_path):
    p = registry.get_provider("fake", catalog, _ks(catalog, tmp_path))
    assert isinstance(p, FakeProvider)
    assert registry.get_provider("fake", catalog, _ks(catalog, tmp_path)) is p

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


def test_openai_compat_built_without_key_for_local(catalog, tmp_path):
    p = registry.get_provider("local", catalog, _ks(catalog, tmp_path))
    assert isinstance(p, OpenAICompatProvider)
    assert p.name == "local"


def test_unknown_kind_raises(catalog, tmp_path):
    from app.providers.catalog import ProviderConfig
    catalog.providers["weird"] = ProviderConfig.model_construct(name="weird", kind="bogus", base_url=None, api_key_env=None)
    with pytest.raises(ProviderError, match="unknown provider kind: bogus"):
        registry.get_provider("weird", catalog, _ks(catalog, tmp_path))


async def test_fake_slow_model_pauses_before_each_chunk(monkeypatch):
    import asyncio
    from app.providers import fake as fake_mod

    pauses: list[float] = []

    async def fake_sleep(s: float) -> None:
        pauses.append(s)

    monkeypatch.setattr(fake_mod.asyncio, "sleep", fake_sleep)
    p = FakeProvider()
    req = ProviderRequest(model=fake_mod.SLOW_MODEL, messages=[Message(role="user", content="abcdef")])
    events = [ev async for ev in p.stream(req)]
    assert [ev.text for ev in events if isinstance(ev, TextDelta)] == ["ab", "cd", "ef"]
    assert pauses == [fake_mod.CHUNK_DELAY_S] * 3
    assert fake_mod.CHUNK_DELAY_S * 3 >= 1.0  # one call is long enough to be stopped by hand

    pauses.clear()
    fast = ProviderRequest(model="fake-echo", messages=[Message(role="user", content="abcdef")])
    _ = [ev async for ev in p.stream(fast)]
    assert pauses == []
