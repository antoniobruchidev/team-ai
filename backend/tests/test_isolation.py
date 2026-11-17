from pathlib import Path

from app.config import Settings


def test_tests_never_default_to_the_real_tokens_dir():
    assert Settings().tokens_dir != Path.home() / ".config" / "harness"


def test_tests_never_read_the_real_env_file():
    assert Settings.model_config["env_file"] is None


def test_default_tickets_dir_is_not_the_real_one():
    assert Settings().tickets_dir != Path.home() / ".local" / "share" / "harness" / "tickets"


def test_default_local_models_yaml_is_not_the_real_one():
    from app.config import REPO

    assert Settings().local_models_yaml != REPO / "config" / "local-models.yaml"


def test_default_models_yaml_is_a_copy_not_the_real_one():
    from app.config import REPO

    real = REPO / "config" / "models.yaml"
    assert Settings().models_yaml != real
    assert Settings().models_yaml.read_text() == real.read_text()
