import stat

import pytest


SECRET = "sk-ant-SECRETVALUE123"
GH = "ghp_SECRETGH456"
FIXED = "github_token must be a string"
GONE = "TeamAI no longer keeps a Claude token"


class FakeGitHub:
    async def status(self):
        return {"configured": True}


@pytest.fixture(autouse=True)
def github(client):
    fake = FakeGitHub()
    client.app.state.github = fake
    return fake


def test_put_stores_owner_only_and_never_echoes(client, settings):
    r = client.put("/api/codespaces/config", json={"github_token": GH})
    assert r.status_code == 200
    assert r.json() == {"separate_github_token": True}
    assert GH not in r.text
    f = settings.tokens_dir / "codespaces_token"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert f.read_text() == GH
    assert client.get("/api/codespaces/config").json() == {"separate_github_token": True}


def test_get_defaults_unset(client):
    assert client.get("/api/codespaces/config").json() == {"separate_github_token": False}


@pytest.mark.parametrize("body", [{"github_token": 5}, {"github_token": [SECRET]}, [SECRET], {"github_token": None}])
def test_put_bad_body_fixed_422(client, body):
    r = client.put("/api/codespaces/config", json=body)
    assert r.status_code == 422
    assert r.json()["detail"] == FIXED


def test_put_non_json_fixed_422(client):
    r = client.put("/api/codespaces/config", content=SECRET, headers={"Content-Type": "application/json"})
    assert r.status_code == 422
    assert r.json()["detail"] == FIXED and SECRET not in r.text


def test_put_invalid_characters_422_without_echo(client, settings):
    r = client.put("/api/codespaces/config", json={"github_token": "bad tokené"})
    assert r.status_code == 422
    assert "bad token" not in r.text
    assert client.get("/api/codespaces/config").json() == {"separate_github_token": False}
    assert not (settings.tokens_dir / "codespaces_token").exists()


@pytest.mark.parametrize("value", [SECRET, "bad tokené", 5, None])
def test_a_claude_token_is_refused_and_nothing_is_saved(client, settings, value):
    r = client.put("/api/codespaces/config", json={"claude_token": value, "github_token": GH})
    assert r.status_code == 422 and r.json()["detail"] == GONE
    assert SECRET not in r.text and GH not in r.text
    assert not (settings.tokens_dir / "codespace_claude_token").exists()
    assert not (settings.tokens_dir / "codespaces_token").exists()


def test_operator_forbidden(client, operator):
    assert operator.get("/api/codespaces/config").status_code == 403
    assert operator.put("/api/codespaces/config", json={"github_token": GH}).status_code == 403
    assert operator.delete("/api/codespaces/config/github_token").status_code == 403


def test_delete(client):
    client.put("/api/codespaces/config", json={"github_token": GH})
    assert client.delete("/api/codespaces/config/github_token").status_code == 204
    assert client.get("/api/codespaces/config").json() == {"separate_github_token": False}
    assert client.delete("/api/codespaces/config/github_token").status_code == 204
