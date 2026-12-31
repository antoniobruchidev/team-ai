"""A Claude token saved by TeamAI 0.4.0 or older: deleted at the first start, and the owner is told once."""
from contextlib import contextmanager

from fastapi.testclient import TestClient

from app.main import create_app

NOTICE = "/api/codespaces/token-notice"
NAME = "codespace_claude_token"


@contextmanager
def start(settings):
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        yield c


def saved(settings):
    settings.tokens_dir.mkdir(parents=True, exist_ok=True)
    file = settings.tokens_dir / NAME
    file.write_text("sk-ant-oat01-SECRET")
    return file


def test_a_saved_token_is_deleted_at_start_and_the_notice_is_due_until_closed(settings, caplog):
    file = saved(settings)
    with start(settings) as c:
        assert not file.exists()
        assert c.get(NOTICE).json() == {"due": True}
    with start(settings) as c:  # still due after a restart
        assert c.get(NOTICE).json() == {"due": True}
        assert c.delete(NOTICE).status_code == 204
        assert c.delete(NOTICE).status_code == 204
        assert c.get(NOTICE).json() == {"due": False}
    with start(settings) as c:
        assert c.get(NOTICE).json() == {"due": False}
    assert "SECRET" not in caplog.text


def test_every_teamai_on_the_same_tokens_folder_tells_the_owner(settings, tmp_path):
    saved(settings)
    with start(settings.model_copy(update={"data_dir": tmp_path / "other-checkout"})):
        pass
    with start(settings) as c:
        assert c.get(NOTICE).json() == {"due": True}


def test_no_saved_token_no_notice(client):
    assert client.get(NOTICE).json() == {"due": False}


def test_a_token_that_cannot_be_deleted_does_not_stop_the_start(settings, caplog):
    (settings.tokens_dir / NAME).mkdir(parents=True)  # unlink fails on a folder
    with start(settings) as c:
        assert c.get(NOTICE).json() == {"due": False}
    assert "old Claude token not deleted" in caplog.text


def test_the_token_goes_at_a_later_start_when_it_could_not_before(settings):
    folder = settings.tokens_dir / NAME
    folder.mkdir(parents=True)
    with start(settings):
        pass
    folder.rmdir()
    file = saved(settings)
    with start(settings) as c:
        assert not file.exists() and c.get(NOTICE).json() == {"due": True}


def test_the_operator_cannot_read_or_close_the_notice(client, operator):
    assert operator.get(NOTICE).status_code == 403
    assert operator.delete(NOTICE).status_code == 403
