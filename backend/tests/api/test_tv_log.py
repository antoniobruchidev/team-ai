"""A TV token rides in `?tv=` (a TV page cannot set a socket header), so uvicorn's request lines would
write it to the log: anyone reading the log could watch that workflow until the token ends."""
import logging

import pytest

SECRET = "8dt5MmaCaXyLef3H-SQfuZ9qr5_ojaAzryosG0k_K3k"


def _http(path: str) -> logging.LogRecord:
    return logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                             ("100.64.0.1:0", "GET", path, "1.1", 200), None)


def _ws(path: str) -> logging.LogRecord:
    return logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, '%s - "WebSocket %s" [accepted]',
                             ("100.64.0.1:0", path), None)


@pytest.mark.parametrize("record", [
    _ws(f"/ws/tv?tv={SECRET}&media=inline"),
    _ws(f"/ws/tv?media=url&tv={SECRET}"),
    _http(f"/api/tv/files/f1?tv={SECRET}"),
    _http(f"/api/tv/storage/n1/thumbs/a%20b.png?tv={SECRET}"),
])
def test_tv_tokens_never_reach_the_log(client, record):
    logger = logging.getLogger(record.name)
    assert logger.filter(record)  # the line is kept, only the token goes
    line = record.getMessage()
    assert SECRET not in line
    assert "tv=…" in line


def test_other_lines_are_left_alone(client):
    record = _http("/api/workflows/janet?view=tv&tvx=1")
    logging.getLogger("uvicorn.access").filter(record)
    assert record.getMessage() == '100.64.0.1:0 - "GET /api/workflows/janet?view=tv&tvx=1 HTTP/1.1" 200'


def test_the_token_filter_is_installed_once(client):
    from app.main import create_app

    create_app(client.app.state.settings)
    for name in ("uvicorn.access", "uvicorn.error"):
        assert sum(type(f).__name__ == "HideTvTokens" for f in logging.getLogger(name).filters) == 1
