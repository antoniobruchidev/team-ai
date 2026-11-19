from __future__ import annotations

import math
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from app.services.sites import MAX_SITES, site_problem
from app.store.secrets import SECRET_NAME

Source = Literal["shared", "local"]

SERVICE_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _secret_name(v: str | None) -> str | None:
    if v is not None and not SECRET_NAME.match(v):
        raise ValueError("key must be a secret name: capital letters, digits and underscores")
    return v


def _slug(v: str) -> str:
    if not SERVICE_ID.match(v):
        raise ValueError("id must be a slug: lower-case letters, digits and hyphens")
    return v


class GpuSpec(BaseModel):
    """The one GPU configuration a RunPod service starts: a RunPod GPU type id and how many."""

    type: str = Field(min_length=1)  # e.g. "NVIDIA GeForce RTX 4090"
    count: int = Field(default=1, ge=1)


class ProviderFields(BaseModel):
    """A service provider holds the one key its services share; kind runpod also starts pods."""

    title: str = ""
    kind: Literal["plain", "runpod"] = "plain"
    key: str | None = None

    _key = field_validator("key")(_secret_name)


class ProviderInfo(ProviderFields):
    id: str

    _id = field_validator("id")(_slug)


class ServiceFields(BaseModel):
    """What a service is, without its id (a proposal defines these under the id it names)."""

    title: str = ""
    charge: Literal["hour", "unit"]
    unit: str | None = None
    per: int = Field(default=1, ge=1)
    price: float | None = None
    key: str | None = None
    provider: str | None = None
    gpu: GpuSpec | None = None
    sites: list[str] = []

    @field_validator("sites")
    @classmethod
    def _sites(cls, v: list[str]) -> list[str]:
        if len(v) > MAX_SITES:
            raise ValueError(f"at most {MAX_SITES} sites")
        if len(set(v)) != len(v):
            raise ValueError("sites must be unique")
        for pattern in v:
            problem = site_problem(pattern)
            if problem is not None:
                raise ValueError(problem)
        return v

    @field_validator("price")
    @classmethod
    def _price(cls, v: float | None) -> float | None:
        if v is not None and (not math.isfinite(v) or v < 0):
            raise ValueError("price must be a finite number, 0 or more")
        return v

    _key = field_validator("key")(_secret_name)

    @model_validator(mode="after")
    def _unit(self) -> Self:
        if self.charge == "unit" and not self.unit:
            raise ValueError("unit is required when charge is 'unit'")
        if self.charge == "hour" and self.unit is not None:
            raise ValueError("unit is only for charge 'unit'")
        if self.provider is not None and self.key is not None:
            raise ValueError("a service under a provider uses the provider's key: leave key out")
        if self.gpu is not None and self.provider is None:
            raise ValueError("gpu is only for a RunPod service")
        return self

    @property
    def priced(self) -> bool:
        return self.price is not None


class ServiceInfo(ServiceFields):
    id: str

    _id = field_validator("id")(_slug)


def provider_problem(service: ServiceFields, provider: ProviderFields | None) -> str | None:
    """What is wrong with the service under the provider it names, given both files; None if fine."""
    if service.provider is None:
        return None
    if provider is None:
        return f"unknown provider {service.provider!r}"
    if provider.kind == "runpod":
        if service.charge != "hour":
            return "a RunPod service is charged by the hour"
        if service.gpu is None:
            return "a RunPod service needs gpu: {type, count}"
    elif service.gpu is not None:
        return "gpu is only for a RunPod service"
    return None


def _section(data: dict, name: str) -> dict:
    section = data.get(name) or {}
    if not isinstance(section, dict):
        raise ValueError(f"{name} must be a mapping")
    return section


def _load(path: Path) -> tuple[dict[str, ProviderInfo], dict[str, ServiceInfo]]:
    """One file's providers and services; provider references are checked by the catalog, over both files."""
    data = yaml.safe_load(Path(path).read_text())
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("top level must be a mapping")
    providers, services = _section(data, "providers"), _section(data, "services")
    return (
        {str(pid): ProviderInfo(id=str(pid), **(cfg or {})) for pid, cfg in providers.items()},
        {str(sid): ServiceInfo(id=str(sid), **(cfg or {})) for sid, cfg in services.items()},
    )


class ServiceCatalog:
    def __init__(self, shared: Path, local: Path) -> None:
        self.services: dict[str, ServiceInfo] = {}
        self.providers: dict[str, ProviderInfo] = {}
        self.errors: list[str] = []
        self._source: dict[str, Source] = {}
        self._provider_source: dict[str, Source] = {}
        names: dict[Source, str] = {}
        for source, path in (("shared", shared), ("local", local)):
            if not Path(path).exists():
                continue
            names[source] = Path(path).name
            try:
                providers, services = _load(Path(path))
            except Exception as err:  # a bad file contributes nothing
                detail = " ".join(str(err).split())[:300] or type(err).__name__
                self.errors.append(f"{Path(path).name}: {detail}")
                continue
            for pid, pinfo in providers.items():
                self.providers[pid] = pinfo
                self._provider_source[pid] = source
            for sid, info in services.items():
                self.services[sid] = info
                self._source[sid] = source
        # A service may name a provider from either file, so references are checked once both are read.
        for sid, info in list(self.services.items()):
            problem = provider_problem(info, self.providers.get(info.provider or ""))
            if problem is not None:
                self.errors.append(f"{names[self._source[sid]]}: service {sid}: {problem}")
                del self.services[sid]
                del self._source[sid]

    def source(self, id: str) -> Source | None:
        return self._source.get(id)

    def provider_source(self, id: str) -> Source | None:
        return self._provider_source.get(id)

    def find(self, id: str) -> ServiceInfo | None:
        return self.services.get(id)

    def provider_of(self, service_id: str) -> ProviderInfo | None:
        s = self.find(service_id)
        return self.providers.get(s.provider) if s is not None and s.provider is not None else None

    def key_of(self, service_id: str) -> str | None:
        """The secret name of the service's key: its provider's, else its own."""
        s = self.find(service_id)
        if s is None:
            return None
        p = self.provider_of(service_id)
        return p.key if p is not None else s.key

    def sites_of(self, service_ids: Iterable[str]) -> list[str]:
        """The sites of these services, sorted and unique; an unknown id adds none."""
        found: set[str] = set()
        for sid in service_ids:
            s = self.find(sid)
            if s is not None:
                found.update(s.sites)
        return sorted(found)

    def cost(self, id: str, quantity: float) -> float:
        s = self.find(id)
        if s is None or s.price is None:
            return 0.0
        return quantity * s.price / s.per

    def replace_with(self, other: ServiceCatalog) -> None:
        self.services = other.services
        self.providers = other.providers
        self.errors = other.errors
        self._source = other._source
        self._provider_source = other._provider_source
