import pytest

from app.providers.base import Usage
from app.providers.catalog import ModelInfo, Catalog


def _cat(tmp_path, **prices):
    m = ModelInfo(id="m", provider="p", **prices)
    c = Catalog(tmp_path / "none.yaml")
    c.models = [m]
    return c


def test_cost_images_and_input_images(tmp_path):
    c = _cat(tmp_path, per_image=0.067, per_input_image=0.067)
    assert c.cost("p", "m", Usage(images=1, input_images=2)) == pytest.approx(0.201)


def test_cost_seconds_by_resolution(tmp_path):
    c = _cat(tmp_path, per_second={"480p": 0.115, "720p": 0.249})
    assert c.cost("p", "m", Usage(seconds=5, resolution="720p")) == pytest.approx(1.245)


def test_cost_seconds_flat_number(tmp_path):
    c = _cat(tmp_path, per_second=0.1)
    assert c.cost("p", "m", Usage(seconds=5)) == pytest.approx(0.5)
    assert c.cost("p", "m", Usage(seconds=5, resolution="720p")) == pytest.approx(0.5)


def test_cost_missing_resolution_is_zero(tmp_path):
    c = _cat(tmp_path, per_second={"480p": 0.115})
    assert c.cost("p", "m", Usage(seconds=5, resolution="1080p")) == 0
    assert c.cost("p", "m", Usage(seconds=5)) == 0


def test_reported_cost_wins(tmp_path):
    c = _cat(tmp_path, input_per_m=1, per_image=1)
    assert c.cost("p", "m", Usage(input_tokens=1_000_000, images=3, reported_cost=0.42)) == 0.42
    assert c.cost("p", "m", Usage(reported_cost=0.0)) == 0.0


def test_priced_true_with_media_only():
    assert ModelInfo(id="m", provider="p", per_image=0.05).priced
    assert ModelInfo(id="m", provider="p", per_second={"720p": 0.2}).priced
    assert not ModelInfo(id="m", provider="p").priced
    assert not ModelInfo(id="m", provider="p", per_image=0.05).token_priced


def test_media_flag():
    assert ModelInfo(id="m", provider="p", per_image=0.05).media
    assert ModelInfo(id="m", provider="p", per_input_image=0.05).media
    assert ModelInfo(id="m", provider="p", per_second={"720p": 0.2}).media
    assert not ModelInfo(id="m", provider="p", input_per_m=1).media
    assert not ModelInfo(id="m", provider="p").media
