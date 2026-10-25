from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel


class ProviderConfig(BaseModel):
    name: str
    kind: Literal["anthropic", "openai_compat", "fake"]
    base_url: str | None = None
    api_key_env: str | None = None


class ModelInfo(BaseModel):
    id: str
    provider: str
    input_per_m: float = 0
    output_per_m: float = 0
    context: int | None = None


class Catalog:
    def __init__(self, path: Path) -> None:
        data = yaml.safe_load(Path(path).read_text()) or {}
        self.providers: dict[str, ProviderConfig] = {
            name: ProviderConfig(name=name, **cfg) for name, cfg in (data.get("providers") or {}).items()
        }
        self.models: list[ModelInfo] = [ModelInfo(**m) for m in data.get("models") or []]

    def cost(self, model_id: str, tokens_in: int, tokens_out: int) -> float:
        m = next((m for m in self.models if m.id == model_id), None)
        if m is None:
            return 0.0
        return tokens_in * m.input_per_m / 1e6 + tokens_out * m.output_per_m / 1e6
