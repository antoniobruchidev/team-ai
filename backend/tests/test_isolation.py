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


def test_a_closed_app_is_freed_after_its_test(settings, request):
    """FastAPI keeps every endpoint and dependency it classified in module-level caches (4096
    entries each): each app's closures and bound methods hold the whole app alive, and a full
    run grew past the 3 GB cap. The autouse fixture empties them after every test."""
    import gc
    import weakref

    from fastapi.testclient import TestClient

    from app.main import create_app
    from fastapi_caches import free_closed_apps

    assert "_free_closed_apps" in request.fixturenames
    with TestClient(create_app(settings)) as c:
        assert c.get("/healthz").status_code == 200
        ref = weakref.ref(c.app)
    del c
    free_closed_apps()
    gc.collect()
    assert ref() is None
