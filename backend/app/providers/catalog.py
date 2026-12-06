from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel

from app.providers.hosts import is_local_url

Source = Literal["shared", "local"]


class ProviderConfig(BaseModel):
    name: str
    kind: Literal["anthropic", "openai_compat", "fake"]
    base_url: str | None = None
    api_key_env: str | None = None

    @property
    def local(self) -> bool:
        return is_local_url(self.base_url)


class ModelInfo(BaseModel):
    id: str
    provider: str
    input_per_m: float = 0
    output_per_m: float = 0
    cache_write_per_m: float | None = None
    cache_read_per_m: float | None = None
    context: int | None = None
    per_image: float | None = None
    per_input_image: float | None = None
    per_second: float | dict[str, float] | None = None
    free: bool = False  # a hosted model that costs nothing: every price is 0, and it counts as priced

    @property
    def token_priced(self) -> bool:
        return bool(self.input_per_m or self.output_per_m)

    @property
    def media(self) -> bool:
        """An image or video model: priced per image or per second, never offered as a chat model."""
        return self.per_image is not None or self.per_input_image is not None or self.per_second is not None

    @property
    def priced(self) -> bool:
        return self.free or self.token_priced or bool(self.per_image or self.per_input_image or self.per_second)

    def per_second_for(self, resolution: str | None) -> float:
        if isinstance(self.per_second, dict):
            return self.per_second.get(resolution, 0) if resolution is not None else 0
        return self.per_second or 0


def _strip_prefix(provider: str, model_id: str) -> str:
    prefix = provider + "/"
    return model_id[len(prefix) :] if model_id.startswith(prefix) else model_id


def _has_a_price(m: ModelInfo) -> bool:
    per_second = m.per_second.values() if isinstance(m.per_second, dict) else [m.per_second]
    return any([m.input_per_m, m.output_per_m, m.cache_write_per_m, m.cache_read_per_m, m.per_image,
                m.per_input_image, *per_second])


def _load(path: Path) -> tuple[dict[str, ProviderConfig], list[ModelInfo]]:
    data = yaml.safe_load(Path(path).read_text())
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("top level must be a mapping")
    providers = {name: ProviderConfig(name=name, **cfg) for name, cfg in (data.get("providers") or {}).items()}
    models = []
    for raw in data.get("models") or []:
        m = ModelInfo(**raw)
        m.id = _strip_prefix(m.provider, m.id)
        if m.free and _has_a_price(m):
            raise ValueError(f"{m.provider}/{m.id}: a free model has no prices")
        models.append(m)
    return providers, models


class Catalog:
    def __init__(self, shared: Path, local: Path | None = None) -> None:
        self.providers: dict[str, ProviderConfig] = {}
        self.models: list[ModelInfo] = []
        self.errors: dict[Source, str] = {}
        self._provider_source: dict[str, Source] = {}
        self._model_source: dict[tuple[str, str], Source] = {}
        self._shadowed: set[tuple[str, str]] = set()
        for source, path in (("shared", shared), ("local", local)):
            if path is None or not Path(path).exists():
                continue
            try:
                providers, models = _load(Path(path))
            except Exception as err:  # a bad file contributes nothing
                self.errors[source] = " ".join(str(err).split())[:300] or type(err).__name__
                continue
            for name, cfg in providers.items():
                self.providers[name] = cfg
                self._provider_source[name] = source
            for m in models:
                key = (m.provider, m.id)
                if key in self._model_source:
                    self._shadowed.add(key)
                    self.models = [x for x in self.models if (x.provider, x.id) != key]
                self.models.append(m)
                self._model_source[key] = source

    def source_of_provider(self, name: str) -> Source:
        return self._provider_source[name]

    def source_of_model(self, provider: str, model_id: str) -> Source:
        return self._model_source[(provider, _strip_prefix(provider, model_id))]

    def shadowed(self, provider: str, model_id: str) -> bool:
        return (provider, _strip_prefix(provider, model_id)) in self._shadowed

    def find(self, provider: str, model_id: str) -> ModelInfo | None:
        model_id = _strip_prefix(provider, model_id)
        return next((m for m in self.models if m.provider == provider and m.id == model_id), None)

    def cost(self, provider: str, model_id: str, usage: Any) -> float:
        reported = getattr(usage, "reported_cost", None)
        if reported is not None:
            return reported
        m = self.find(provider, model_id)
        if m is None:
            return 0.0
        tin = usage.input_tokens
        tout = usage.output_tokens
        cw = getattr(usage, "cache_write_tokens", 0) or 0
        cr = getattr(usage, "cache_read_tokens", 0) or 0
        w_price = m.input_per_m if m.cache_write_per_m is None else m.cache_write_per_m
        r_price = m.input_per_m if m.cache_read_per_m is None else m.cache_read_per_m
        tokens = (tin * m.input_per_m + tout * m.output_per_m + cw * w_price + cr * r_price) / 1e6
        media = (
            (getattr(usage, "images", 0) or 0) * (m.per_image or 0)
            + (getattr(usage, "input_images", 0) or 0) * (m.per_input_image or 0)
            + (getattr(usage, "seconds", 0) or 0) * m.per_second_for(getattr(usage, "resolution", None))
        )
        return tokens + media

    def replace_with(self, other: Catalog) -> None:
        self.providers = other.providers
        self.models = other.models
        self.errors = other.errors
        self._provider_source = other._provider_source
        self._model_source = other._model_source
        self._shadowed = other._shadowed
