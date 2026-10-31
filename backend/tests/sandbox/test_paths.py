from pathlib import Path

import pytest

from app.config import Settings
from app.sandbox.paths import managed_dir, refused_reason


@pytest.fixture
def settings(tmp_path):
    return Settings(tokens_dir=tmp_path / "tokens", data_dir=tmp_path / "data")


def test_folder_refused(settings, tmp_path):
    settings.tokens_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(settings.tokens_dir)
    for p in [Path.home(), Path("/"), Path("/etc"), settings.tokens_dir, settings.tokens_dir / "x",
              settings.data_dir, link, Path.home().parent, Path("/var/lib/harness"), Path("/usr/lib")]:
        assert refused_reason(p, settings) is not None, p


def test_repo_refused(settings):
    from app.config import REPO
    for p in [REPO, REPO / ".env", REPO.parent, REPO / "backend"]:
        assert refused_reason(p, settings) is not None, p


def test_folder_allowed(settings, tmp_path):
    assert refused_reason(tmp_path / "media", settings) is None
    assert refused_reason(Path.home() / "Music", settings) is None


def test_operator_home_refused(settings, monkeypatch, tmp_path):
    import pwd
    from types import SimpleNamespace
    monkeypatch.setattr(pwd, "getpwnam", lambda n: SimpleNamespace(pw_dir=str(tmp_path / "op")))
    s = settings.model_copy(update={"operator_os_user": "op"})
    assert refused_reason(tmp_path / "op", s) is not None
    assert refused_reason(tmp_path / "op" / "x", s) is not None


def test_managed_dir(settings):
    assert managed_dir(settings, "wf", "n1") == settings.data_dir / "storage" / "wf" / "n1"


def test_folder_holding_relocated_data_dir_refused(tmp_path):
    s = Settings(tokens_dir=tmp_path / "t", data_dir=tmp_path / "zz" / "data")
    assert refused_reason(tmp_path / "zz", s) is not None
    assert refused_reason(tmp_path / "zz" / "data" / "x", s) is not None


def test_relative_path_refused(settings):
    for p in ["media", "~/Music", "../x", "."]:
        assert "absolute" in refused_reason(Path(p), settings)


@pytest.mark.parametrize("field", ["operator_dir", "env_file", "user_workflows_dir", "tickets_dir"])
def test_configured_secret_locations_refused(settings, tmp_path, field):
    """Each one set outside the repo and the data folder: refused itself, inside and around."""
    place = tmp_path / "elsewhere" / field
    s = settings.model_copy(update={field: place})
    for p in [place, place / "x", place.parent]:
        assert refused_reason(p, s) is not None, (field, p)
    assert refused_reason(tmp_path / "media", s) is None
