from __future__ import annotations

from typing import TYPE_CHECKING

from app.providers.anthropic_provider import AnthropicProvider
from app.providers.base import Provider, ProviderError
from app.providers.catalog import Catalog
from app.providers.fake import FakeProvider
from app.providers.openai_compat import OpenAICompatProvider

if TYPE_CHECKING:
    from app.providers.keys import KeySource

_cache: dict[str, tuple[tuple, str | None, Provider]] = {}  # name -> (kind, base_url), key built with, provider


def forget(name: str) -> None:
    _cache.pop(name, None)


def get_provider(name: str, catalog: Catalog, keys: KeySource) -> Provider:
    cfg = catalog.providers.get(name)
    if cfg is None:
        _cache.pop(name, None)
        raise ProviderError(f"unknown provider: {name}")
    ident = (cfg.kind, cfg.base_url)
    api_key = keys.key(name)
    hit = _cache.get(name)
    if hit is not None:
        if hit[0] == ident and hit[1] == api_key:
            return hit[2]
        del _cache[name]
    if not api_key and cfg.api_key_env and not cfg.local:
        raise ProviderError(f"missing API key: add a key for {name} in Settings → Models")
    provider: Provider
    if cfg.kind == "anthropic":
        provider = AnthropicProvider(api_key=api_key)
    elif cfg.kind == "openai_compat":
        if not cfg.base_url:
            raise ProviderError(f"provider {name} has no base_url")
        provider = OpenAICompatProvider(name, cfg.base_url, api_key)
    elif cfg.kind == "fake":
        provider = FakeProvider()
    else:
        raise ProviderError(f"unknown provider kind: {cfg.kind}")
    _cache[name] = (ident, api_key, provider)
    return provider
