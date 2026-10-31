from __future__ import annotations

import pytest

from app.config import Settings
from app.sandbox import Limits


def test_parse_defaults():
    assert Limits.parse(None) == Limits()
    assert Limits().is_default()
    assert not Limits(tasks=32).is_default()


@pytest.mark.parametrize("given,key", [
    ({"memory_mb": 8193}, "memory_mb"),
    ({"cpus": 4.5}, "cpus"),
    ({"tasks": 0}, "tasks"),
    ({"scratch_mb": -1}, "scratch_mb"),
    ({"disk": 1}, "disk"),
])
def test_parse_rejects_over_bound(given, key):
    with pytest.raises(ValueError, match=key):
        Limits.parse(given)


def test_parse_takes_known_keys():
    assert Limits.parse({"memory_mb": 8192, "cpus": 4.0, "tasks": 256, "scratch_mb": 4096}) == Limits(8192, 4.0, 256, 4096)


def test_limit_text():
    assert Limits().text() == "memory_mb=1024,cpus=1.0,tasks=64,scratch_mb=512"


def test_memory_max_setting_is_validated():
    assert Settings(sandbox_memory_max="256M").sandbox_memory_max == "256M"
    with pytest.raises(ValueError, match="sandbox_memory_max"):
        Settings(sandbox_memory_max="12GB")


def test_limits_coerce_so_the_approved_text_is_stable():
    assert Limits(cpus=2).text() == Limits.parse({"cpus": 2}).text() == "memory_mb=1024,cpus=2.0,tasks=64,scratch_mb=512"
    assert Limits(memory_mb=2048.0).memory_mb == 2048 and isinstance(Limits(memory_mb=2048.0).memory_mb, int)
