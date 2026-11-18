"""A model catalog with the image and video prices, for tests that must not depend on config/models.yaml."""

import os
from pathlib import Path

from app.providers.catalog import Catalog, ModelInfo

MEDIA_MODELS = [
    ModelInfo(id="black-forest-labs/FLUX.1-kontext-pro", provider="together", per_image=0.04),
    ModelInfo(id="black-forest-labs/FLUX.1-kontext-max", provider="together", per_image=0.08),
    ModelInfo(id="black-forest-labs/FLUX.1-kontext-dev", provider="together", per_image=0.025),
    ModelInfo(id="ByteDance/Seedance-2.5", provider="together", per_second={"480p": 0.115, "720p": 0.249}),
    ModelInfo(id="google/nano-banana-2", provider="deepinfra", per_image=0.067, per_input_image=0.067),
    ModelInfo(id="Wan-AI/Wan2.7-I2V", provider="deepinfra", per_second={"720P": 0.10, "1080P": 0.15}),
]


def media_catalog(*models: ModelInfo, drop: tuple[str, ...] = ()) -> Catalog:
    """The media prices; `models` replace entries with the same (provider, id), `drop` removes ids."""
    given = {(m.provider, m.id) for m in models}
    c = Catalog(Path(os.devnull) / "none.yaml")
    c.models = [m for m in MEDIA_MODELS if (m.provider, m.id) not in given and m.id not in drop] + list(models)
    return c


class UsageRecorder:
    """The RunContext's catalog and usage(): records each call and prices it the way the runner does."""

    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self.usages: list[tuple] = []
        self.cost = 0.0

    def usage(self, usage, model, provider):
        self.usages.append((usage, model, provider))
        self.cost += self.catalog.cost(provider, model, usage)
