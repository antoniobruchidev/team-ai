"""Dogs out at boot: wired into the pager and the super-operator, and a failing startup never stops the backend."""

from fastapi.testclient import TestClient

from app.main import create_app
from app.superop.reviews import Reviews


def test_the_backend_starts_when_the_startup_release_fails(settings, monkeypatch):
    calls = []

    async def boom(self):
        calls.append(1)
        raise RuntimeError("store down")

    monkeypatch.setattr(Reviews, "startup", boom)
    with TestClient(create_app(settings)) as c:
        reviews = c.app.state.reviews
        assert calls == [1]
        assert c.app.state.escalations.take == reviews.take
        assert c.app.state.superop.on_stopped is not None
        assert reviews.on is False
