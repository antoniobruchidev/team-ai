import httpx
import pytest

from conftest import OperatorClient

TOKEN = "ghp_SECRETTOKEN123"


@pytest.fixture
def gh(client):
    svc = client.app.state.github
    svc._transport = httpx.MockTransport(lambda r: httpx.Response(200, json={}))
    client.app.state.settings.operator_os_user = "harness-operator"  # GitHub is refused otherwise

    async def git(args):
        return 0, "git@github.com:acme/widgets.git\n"

    svc._git = git
    return svc


def test_status_put_delete_roundtrip(client, gh, caplog):
    r = client.get("/api/github")
    assert r.json() == {
        "configured": False, "repo": "acme/widgets", "default_auth": "subscription", "error": None, "exposed": False,
    }
    r = client.put("/api/github", json={"token": f"  {TOKEN} ", "default_auth": "api"})
    assert r.status_code == 200
    assert r.json()["configured"] is True and r.json()["default_auth"] == "api"
    assert TOKEN not in r.text and TOKEN not in client.get("/api/github").text
    r = client.put("/api/github", json={"default_auth": "subscription"})
    assert r.status_code == 200 and r.json()["default_auth"] == "subscription" and r.json()["configured"]
    assert client.delete("/api/github").status_code == 204
    assert client.get("/api/github").json()["configured"] is False
    assert TOKEN not in caplog.text


def test_default_auth_without_a_token_is_refused(client, gh):
    r = client.put("/api/github", json={"default_auth": "api"})
    assert r.status_code == 400 and r.json()["detail"]["error"] == "github_rejected"


def test_invalid_default_auth_is_422(client, gh):
    assert client.put("/api/github", json={"token": TOKEN, "default_auth": "x"}).status_code == 422


def test_refused_token_is_a_400(client, gh):
    gh._transport = httpx.MockTransport(lambda r: httpx.Response(401, json={"message": TOKEN}))
    r = client.put("/api/github", json={"token": TOKEN, "default_auth": "api"})
    assert r.status_code == 400
    assert r.json()["detail"] == {"error": "github_rejected", "message": "GitHub refused the token: 401"}
    assert TOKEN not in r.text
    assert client.get("/api/github").json()["configured"] is False


def test_operator_token_is_refused_everywhere(client, gh):
    op = OperatorClient(client, "flow")
    assert op.get("/api/github").status_code == 403
    assert op.put("/api/github", json={"token": TOKEN, "default_auth": "api"}).status_code == 403
    assert op.delete("/api/github").status_code == 403
    assert client.get("/api/github").json()["configured"] is False


def test_non_ascii_token_is_a_400_not_a_500(client, gh, caplog):
    bad = "ghp_SECRET\u201dTOKEN"
    r = client.put("/api/github", json={"token": bad, "default_auth": "api"})
    assert r.status_code == 400
    assert r.json()["detail"] == {"error": "github_rejected", "message": "token has invalid characters"}
    assert "SECRET" not in r.text and "SECRET" not in caplog.text


EXPOSED = "the operator must run as its own OS user: see scripts/setup-operator-user.sh"


def test_a_token_is_refused_while_the_operator_shares_the_owner_user(client, gh):
    client.app.state.settings.operator_os_user = None
    assert client.get("/api/github").json()["exposed"] is True
    r = client.put("/api/github", json={"token": TOKEN, "default_auth": "api"})
    assert r.status_code == 409 and r.json()["detail"] == EXPOSED
    assert client.get("/api/github").json()["configured"] is False
