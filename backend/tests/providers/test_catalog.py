from app.config import Settings
from app.providers.catalog import Catalog


def test_cost_opus():
    c = Catalog(Settings().models_yaml)
    assert c.cost("claude-opus-5-5", 1_000_000, 1_000_000) == 24.0


def test_unknown_model_cost_zero():
    assert Catalog(Settings().models_yaml).cost("nope", 10, 10) == 0.0
