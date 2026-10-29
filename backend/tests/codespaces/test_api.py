import stat

import pytest

from app.github.service import EXPOSED

SECRET = "sk-ant-SECRETVALUE123"
GH = "ghp_SECRETGH456"
FIXED = "claude_token and github_token must be strings"


class FakeGitHub:
    exposed = False

    async def status(self):
        return {"configured": True, "exposed": self.exposed}


@pytest.fixture(autouse=True)
def github(client):
    fake = FakeGitHub()
    client.app.state.github = fake
    return fake


def test_put_stores_owner_only_and_never_echoes(client, settings):
    r = client.put("/api/codespaces/config", json={"claude_token": SECRET, "github_token": GH})
    assert r.status_code == 200
    assert r.json() == {"claude_token": True, "separate_github_token": True}
    assert SECRET not in r.text and GH not in r.text
    for name, value in (("codespace_claude_token", SECRET), ("codespaces_token", GH)):
        f = settings.tokens_dir / name
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
        assert f.read_text() == value
    assert client.get("/api/codespaces/config").json() == {"claude_token": True, "separate_github_token": True}


def test_get_defaults_unset(client):
    assert client.get("/api/codespaces/config").json() == {"claude_token": False, "separate_github_token": False}


@pytest.mark.parametrize("body", [{"claude_token": 5}, {"github_token": [SECRET]}, [SECRET], {"claude_token": None}])
def test_put_bad_body_fixed_422(client, body):
    r = client.put("/api/codespaces/config", json=body)
    assert r.status_code == 422
    assert r.json()["detail"] == FIXED


def test_put_non_json_fixed_422(client):
    r = client.put("/api/codespaces/config", content=SECRET, headers={"Content-Type": "application/json"})
    assert r.status_code == 422
    assert r.json()["detail"] == FIXED and SECRET not in r.text


def test_put_invalid_characters_422_without_echo(client):
    r = client.put("/api/codespaces/config", json={"claude_token": "bad tokené"})
    assert r.status_code == 422
    assert "bad token" not in r.text
    assert client.get("/api/codespaces/config").json()["claude_token"] is False


def test_operator_forbidden(client, operator):
    assert operator.get("/api/codespaces/config").status_code == 403
    assert operator.put("/api/codespaces/config", json={"claude_token": SECRET}).status_code == 403
    assert operator.delete("/api/codespaces/config/claude_token").status_code == 403
    assert operator.delete("/api/codespaces/config/github_token").status_code == 403


def test_exposed_refuses_put(client, github):
    github.exposed = True
    r = client.put("/api/codespaces/config", json={"claude_token": SECRET})
    assert r.status_code == 409
    assert r.json()["detail"] == EXPOSED
    assert client.get("/api/codespaces/config").json()["claude_token"] is False


def test_delete_each(client):
    client.put("/api/codespaces/config", json={"claude_token": SECRET, "github_token": GH})
    assert client.delete("/api/codespaces/config/claude_token").status_code == 204
    assert client.get("/api/codespaces/config").json() == {"claude_token": False, "separate_github_token": True}
    assert client.delete("/api/codespaces/config/github_token").status_code == 204
    assert client.get("/api/codespaces/config").json() == {"claude_token": False, "separate_github_token": False}
    assert client.delete("/api/codespaces/config/claude_token").status_code == 204


def test_put_with_one_bad_token_saves_neither(client, settings):
    r = client.put("/api/codespaces/config", json={"claude_token": SECRET, "github_token": "bad tokené"})
    assert r.status_code == 422 and SECRET not in r.text
    assert not (settings.tokens_dir / "codespace_claude_token").exists()
    assert not (settings.tokens_dir / "codespaces_token").exists()
