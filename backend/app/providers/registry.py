from __future__ import annotations

from typing import Mapping

from app.providers.anthropic_provider import AnthropicProvider
from app.providers.base import Provider, ProviderError
from app.providers.catalog import Catalog
from app.providers.fake import FakeProvider
from app.providers.openai_compat import OpenAICompatProvider

_cache: dict[str, Provider] = {}


def get_provider(name: str, catalog: Catalog, env: Mapping[str, str]) -> Provider:
    if name in _cache:
        return _cache[name]
    try:
        cfg = catalog.providers[name]
    except KeyError:
        raise ProviderError(f"unknown provider: {name}") from None
    api_key: str | None = None
    if cfg.api_key_env:
        api_key = env.get(cfg.api_key_env)
        if not api_key:
            raise ProviderError(f"missing API key: set {cfg.api_key_env} in .env")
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
    _cache[name] = provider
    return provider
