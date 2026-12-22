import os

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_a_relative_data_dir_becomes_absolute(tmp_path, monkeypatch):
    """dev.sh starts with HARNESS_DATA_DIR=../data; sandboxed runs start elsewhere, so the path must not depend on it."""
    monkeypatch.chdir(tmp_path)
    s = Settings(data_dir="../data")
    assert s.data_dir.is_absolute()
    assert s.data_dir == (tmp_path / ".." / "data").resolve()
    os.chdir("/")
    assert s.data_dir == (tmp_path.parent / "data").resolve()


def test_the_default_operator_agent_is_read_from_the_environment(monkeypatch):
    assert Settings().default_operator_agent == "claude_code"
    monkeypatch.setenv("HARNESS_DEFAULT_OPERATOR_AGENT", "codex")
    assert Settings().default_operator_agent == "codex"


def test_an_unknown_default_operator_agent_is_refused(monkeypatch):
    monkeypatch.setenv("HARNESS_DEFAULT_OPERATOR_AGENT", "gemini")
    with pytest.raises(ValidationError):
        Settings()
