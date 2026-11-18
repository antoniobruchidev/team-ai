from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from app.store.secrets import SECRET_NAME

Source = Literal["shared", "local"]

SERVICE_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class ServiceFields(BaseModel):
    """What a service is, without its id (a proposal defines these under the id it names)."""

    title: str = ""
    charge: Literal["hour", "unit"]
    unit: str | None = None
    per: int = Field(default=1, ge=1)
    price: float | None = None
    key: str | None = None

    @field_validator("price")
    @classmethod
    def _price(cls, v: float | None) -> float | None:
        if v is not None and (not math.isfinite(v) or v < 0):
            raise ValueError("price must be a finite number, 0 or more")
        return v

    @field_validator("key")
    @classmethod
    def _key(cls, v: str | None) -> str | None:
        if v is not None and not SECRET_NAME.match(v):
            raise ValueError("key must be a secret name: capital letters, digits and underscores")
        return v

    @model_validator(mode="after")
    def _unit(self) -> Self:
        if self.charge == "unit" and not self.unit:
            raise ValueError("unit is required when charge is 'unit'")
        if self.charge == "hour" and self.unit is not None:
            raise ValueError("unit is only for charge 'unit'")
        return self

    @property
    def priced(self) -> bool:
        return self.price is not None


class ServiceInfo(ServiceFields):
    id: str

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not SERVICE_ID.match(v):
            raise ValueError("id must be a slug: lower-case letters, digits and hyphens")
        return v


def _load(path: Path) -> dict[str, ServiceInfo]:
    data = yaml.safe_load(Path(path).read_text())
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("top level must be a mapping")
    services = data.get("services") or {}
    if not isinstance(services, dict):
        raise ValueError("services must be a mapping")
    return {str(sid): ServiceInfo(id=str(sid), **(cfg or {})) for sid, cfg in services.items()}


class ServiceCatalog:
    def __init__(self, shared: Path, local: Path) -> None:
        self.services: dict[str, ServiceInfo] = {}
        self.errors: list[str] = []
        self._source: dict[str, Source] = {}
        for source, path in (("shared", shared), ("local", local)):
            if not Path(path).exists():
                continue
            try:
                loaded = _load(Path(path))
            except Exception as err:  # a bad file contributes nothing
                detail = " ".join(str(err).split())[:300] or type(err).__name__
                self.errors.append(f"{Path(path).name}: {detail}")
                continue
            for sid, info in loaded.items():
                self.services[sid] = info
                self._source[sid] = source

    def source(self, id: str) -> Source | None:
        return self._source.get(id)

    def find(self, id: str) -> ServiceInfo | None:
        return self.services.get(id)

    def cost(self, id: str, quantity: float) -> float:
        s = self.find(id)
        if s is None or s.price is None:
            return 0.0
        return quantity * s.price / s.per

    def replace_with(self, other: ServiceCatalog) -> None:
        self.services = other.services
        self.errors = other.errors
        self._source = other._source
