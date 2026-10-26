from pathlib import Path

from app.config import Settings


def test_tests_never_default_to_the_real_tokens_dir():
    assert Settings().tokens_dir != Path.home() / ".config" / "harness"


def test_tests_never_read_the_real_env_file():
    assert Settings.model_config["env_file"] is None
