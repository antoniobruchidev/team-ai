"""A TV page hosted on another origin may call the TV routes, and nothing else, when its origin is listed."""
import pytest

from app.config import TV_PAGE_ORIGIN, Settings

TV = "https://tv.example.com"
PREFLIGHT = {"Origin": TV, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization"}
CORS_HEADERS = ("access-control-allow-origin", "access-control-allow-methods", "access-control-allow-headers",
                "access-control-allow-credentials", "access-control-max-age")


@pytest.fixture
def tv_token(client):
    return client.app.state.tv_tokens.issue("flow")[0]


def _listed(client, *origins):
    client.app.state.settings.tv_origins = list(origins)


def _bare(client):
    client.headers.pop("Authorization", None)
    return client


def _no_cors(r):
    present = [h for h in CORS_HEADERS if h in r.headers]
    assert present == [], present


def test_the_setting_reads_comma_separated_origins(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_TV_ORIGINS", " https://tv.example.com, https://b.example.com/ ,")
    assert Settings(env_file=None, _env_file=None).tv_origins == ["https://tv.example.com", "https://b.example.com"]


def test_every_install_lets_in_the_published_tv_page_without_a_setting(monkeypatch):
    monkeypatch.delenv("HARNESS_TV_ORIGINS", raising=False)
    assert TV_PAGE_ORIGIN == "https://teamai.antoniobruchi.dev"
    assert Settings(env_file=None, _env_file=None).tv_origins == [TV_PAGE_ORIGIN]


def test_an_empty_setting_lets_no_other_site_in(monkeypatch):
    monkeypatch.setenv("HARNESS_TV_ORIGINS", "")
    assert Settings(env_file=None, _env_file=None).tv_origins == []


def test_the_published_tv_page_reads_the_tv_routes_and_nothing_else(client, tv_token, monkeypatch):
    monkeypatch.delenv("HARNESS_TV_ORIGINS", raising=False)
    _listed(client, *Settings(env_file=None, _env_file=None).tv_origins)
    page = {"Origin": TV_PAGE_ORIGIN}
    r = _bare(client).get(f"/api/tv/files/nope?tv={tv_token}", headers=page)
    assert r.headers["access-control-allow-origin"] == TV_PAGE_ORIGIN
    assert client.options("/api/tv/token/renew", headers={**PREFLIGHT, **page}).status_code == 204
    _no_cors(client.get("/api/workflows", headers=page))


@pytest.mark.parametrize("given, kept", [
    ("HTTPS://TV.Example.COM", ["https://tv.example.com"]),
    ("https://tv.example.com:8443", ["https://tv.example.com:8443"]),
    ("http://localhost, http://localhost:7441, http://127.0.0.1:5173", ["http://localhost", "http://localhost:7441",
                                                                       "http://127.0.0.1:5173"]),
    ("null", []),
    ("*", []),
    ("https://*.example.com", []),
    ("http://tv.example.com", []),  # plain http only for a local preview
    ("https://tv.example.com/tv", []),  # an origin has no path
    ("tv.example.com", []),
    ("https://user@tv.example.com", []),
    ("http://localhost.example.com", []),
    ("https://tv.example.com, *, https://b.example.com", ["https://tv.example.com", "https://b.example.com"]),
])
def test_the_setting_keeps_only_exact_origins(monkeypatch, given, kept):
    monkeypatch.setenv("HARNESS_TV_ORIGINS", given)
    assert Settings(env_file=None, _env_file=None).tv_origins == kept


def test_a_dropped_origin_is_logged(monkeypatch, caplog):
    monkeypatch.setenv("HARNESS_TV_ORIGINS", "https://tv.example.com,*,null")
    with caplog.at_level("WARNING"):
        assert Settings(env_file=None, _env_file=None).tv_origins == ["https://tv.example.com"]
    dropped = [r.getMessage() for r in caplog.records if "HARNESS_TV_ORIGINS" in r.getMessage()]
    assert len(dropped) == 2 and any("'*'" in m for m in dropped) and any("'null'" in m for m in dropped)


@pytest.mark.parametrize("origin", [None, TV, "https://evil.example.com"])
def test_every_tv_response_varies_by_origin_once_origins_are_listed(client, tv_token, origin):
    _listed(client, TV)
    headers = {"Origin": origin} if origin else {}
    r = _bare(client).get(f"/api/tv/files/nope?tv={tv_token}", headers=headers)
    assert "Origin" in r.headers.get("vary", "")


def test_no_vary_header_is_added_while_no_origin_is_listed(client, tv_token):
    _listed(client)
    r = _bare(client).get(f"/api/tv/files/nope?tv={tv_token}", headers={"Origin": TV})
    assert "Origin" not in r.headers.get("vary", "")


def test_empty_setting_gives_no_cross_origin_access(client, tv_token):
    _listed(client)
    r = _bare(client).get(f"/api/tv/nodes/n/last-run?tv={tv_token}", headers={"Origin": TV})
    _no_cors(r)
    r = client.options("/api/tv/token/renew", headers=PREFLIGHT)
    _no_cors(r)


def test_a_listed_origin_may_read_the_tv_routes(client, tv_token):
    _listed(client, "https://other.example.com", TV)
    r = _bare(client).get(f"/api/tv/files/nope?tv={tv_token}", headers={"Origin": TV})
    assert r.headers["access-control-allow-origin"] == TV
    assert "Origin" in r.headers["vary"]
    assert "access-control-allow-credentials" not in r.headers
    # a refusal is readable too, so the page can tell a refused token from a network failure
    r = client.post("/api/tv/token/renew", headers={"Origin": TV, "Authorization": "Bearer junk"})
    assert r.status_code == 401 and r.headers["access-control-allow-origin"] == TV


def test_a_listed_origin_gets_a_preflight_without_a_token(client):
    _listed(client, TV)
    r = _bare(client).options("/api/tv/token/renew", headers=PREFLIGHT)
    assert r.status_code in (200, 204)
    assert r.headers["access-control-allow-origin"] == TV
    assert "Origin" in r.headers["vary"]
    assert "POST" in r.headers["access-control-allow-methods"] and "GET" in r.headers["access-control-allow-methods"]
    assert "authorization" in r.headers["access-control-allow-headers"].lower()
    assert r.headers["access-control-max-age"] == "600"
    assert "access-control-allow-credentials" not in r.headers


def test_the_route_still_wants_a_tv_token_after_the_preflight(client, tv_token):
    _listed(client, TV)
    owner = client.app.state.tokens.owner_token()
    assert client.options("/api/tv/token/renew", headers=PREFLIGHT).status_code in (200, 204)
    r = _bare(client).post("/api/tv/token/renew", headers={"Origin": TV, "Authorization": f"Bearer {owner}"})
    assert r.status_code == 401
    r = client.post("/api/tv/token/renew", headers={"Origin": TV, "Authorization": f"Bearer {tv_token}"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == TV


def test_an_unlisted_origin_gets_nothing(client, tv_token):
    _listed(client, TV)
    evil = "https://evil.example.com"
    _no_cors(_bare(client).get(f"/api/tv/files/nope?tv={tv_token}", headers={"Origin": evil}))
    _no_cors(client.options("/api/tv/token/renew", headers={**PREFLIGHT, "Origin": evil}))
    _no_cors(client.options("/api/tv/token/renew", headers={**PREFLIGHT, "Origin": TV + ".evil.example.com"}))


@pytest.mark.parametrize("path", ["/api/cast/token", "/api/workflows", "/api/tvx", "/api/tv"])
def test_a_listed_origin_gets_nothing_outside_the_tv_routes(client, path):
    _listed(client, TV)
    _no_cors(client.get(path, headers={"Origin": TV}))
    _no_cors(client.options(path, headers={**PREFLIGHT, "Origin": TV}))
