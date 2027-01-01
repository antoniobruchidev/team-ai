"""A browser's sign-in has two halves, and another port of the host can get one of them only."""
import importlib
import json
import os
import pkgutil
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import app.api
from app.api.identity import MEDIA_PATHS
from app.browser_sessions import MAX_AGE_S, MOST, MOST_KEYS, BrowserSessions
from app.main import create_app
from app.tokens import TokenStore, main
from conftest import REMOTE_HEADERS, RemoteClient, browser_sign_in, signed_in_by

# Without any sign-in, each with its own reason (main.py and the routes say it).
OPEN = {"/healthz", "/login", "/api/login/pair", "/", "/{path}"}
OWN_CHECK = re.compile(r"/hooks/|/package-health/|/api/tv/")  # a signature or a TV token


@pytest.fixture
def browser(client):
    """A signed-in browser: {"key", "media", "cookie"}; the client itself sends nothing any more."""
    page = browser_sign_in(client)
    page["cookie"] = client.cookies["teamai_session"]
    client.cookies.clear()
    del client.headers["X-TeamAI-Key"]
    return page


def _get(client, path="/api/devices", *, cookie=None, key=None, bearer=None, media=None, method="GET"):
    headers = {k: v for k, v in (("Cookie", cookie and f"teamai_session={cookie}"), ("X-TeamAI-Key", key),
                                 ("Authorization", bearer and f"Bearer {bearer}")) if v}
    return client.request(method, path, headers=headers, params={"media": media} if media else None).status_code


def _ws(client, path="/ws/workflows/flow", *, cookie=None, protocols=None, token=None):
    """The code it is closed with, or the subprotocol it is answered with."""
    try:
        with client.websocket_connect(path + (f"?token={token}" if token else ""), protocols,
                                      headers={"Cookie": f"teamai_session={cookie}"} if cookie else {}) as ws:
            ws.send_text("ping")
            ws.receive_text()
            return ws.accepted_subprotocol
    except WebSocketDisconnect as closed:
        return closed.code


def test_both_halves_sign_in_and_neither_alone(client, browser):
    other = browser_sign_in(TestClient(client.app), client.app.state.tokens.owner_token())
    cookie, key = browser["cookie"], browser["key"]
    assert _get(client, cookie=cookie, key=key) == 200
    for wrong in ({"cookie": cookie}, {"key": key}, {"cookie": cookie, "key": other["key"]}, {"cookie": key, "key": cookie},
                  {"cookie": cookie, "key": browser["media"]}, {"bearer": cookie}, {"bearer": key},
                  {"bearer": browser["media"]}, {"cookie": cookie, "media": browser["media"]}, {}):
        assert _get(client, **wrong) == 401, wrong


def test_sockets_need_both_halves_and_never_say_the_key(client, browser):
    assert client.post("/api/workflows", json={"name": "Flow"}, headers={
        "Cookie": f"teamai_session={browser['cookie']}", "X-TeamAI-Key": browser["key"]}).status_code == 201
    offer = ["teamai", f"teamai-key.{browser['key']}"]
    assert _ws(client, cookie=browser["cookie"], protocols=offer) == "teamai"
    for wrong in ({"cookie": browser["cookie"]}, {"protocols": offer}, {"token": browser["cookie"]}, {"token": browser["key"]},
                  {"cookie": browser["cookie"], "token": browser["key"]},
                  {"cookie": browser["cookie"], "protocols": ["teamai", f"teamai-key.{browser['media']}"]}):
        assert _ws(client, **wrong) == 4401, wrong
    assert _ws(client, token=client.app.state.tokens.owner_token()) is None  # the phone app: no subprotocol, as before


def _api_routers():
    for found in pkgutil.iter_modules(app.api.__path__, "app.api."):
        for value in vars(importlib.import_module(found.name)).values():
            if isinstance(value, APIRouter):
                yield from value.routes


def test_no_route_serves_a_browser_that_shows_only_its_cookie(client, browser):
    """Also a route added later. With the media key only the file routes get past the sign-in."""
    paths = client.app.openapi()["paths"]
    assert len(paths) > 150
    passed = set()
    for path, methods in paths.items():
        if path in OPEN or OWN_CHECK.match(path):
            continue
        url = re.sub(r"\{[^}]+\}", "1", path)
        for method in methods:
            assert _get(client, url, cookie=browser["cookie"], method=method.upper()) == 401, (method, path)
            if _get(client, url, cookie=browser["cookie"], media=browser["media"], method=method.upper()) != 401:
                passed.add((method, path))
            assert _get(client, url, media=browser["media"], method=method.upper()) == 401, (method, path)
    hidden = {(m, r.path) for r in _api_routers() if not getattr(r, "include_in_schema", True)
              for m in r.methods if r.path not in OPEN and not OWN_CHECK.search(r.path)}
    for method, path in hidden:  # not in the list above
        url = re.sub(r"\{[^}]+\}", "1", path)
        for where in (url, f"/api{url}"):
            assert _get(client, where, cookie=browser["cookie"], method=method) in (401, 404, 405), (method, path)
    assert passed == {("get", "/api/workflows/{slug}/storage/{node_id}/files/{path}"),
                      ("get", "/api/workflows/{slug}/storage/{node_id}/thumbs/{path}"),
                      ("get", "/api/workflows/{slug}/files/{file_id}"),
                      ("get", "/api/packages/{slug}/{version}/archive")}


def test_no_socket_serves_a_browser_that_shows_only_its_cookie(client, browser):
    sockets = {r.path for r in _api_routers() if type(r).__name__ == "APIWebSocketRoute"}
    assert len(sockets) == 10
    for path in sockets - {"/ws/tv"}:  # a TV token is its own sign-in
        url = re.sub(r"\{[^}]+\}", "flow", path)
        assert _ws(client, url, cookie=browser["cookie"]) == 4401, path
        assert _ws(client, url, cookie=browser["cookie"], protocols=["teamai"]) == 4401, path


@pytest.mark.parametrize("path", ["/api/workflows/a/files", "/api/workflows/a/storage/n/files", "/api/packages",
                                  "/api/workflows/a/storage/n/volume", "/x/api/workflows/a/files/1", "/api/workflows/a/files/1/x"])
def test_the_media_key_opens_files_only(path):
    assert not MEDIA_PATHS.fullmatch(path)


def test_the_sign_in_page_keeps_the_key_out_of_the_address_and_every_cache(client):
    token = client.app.state.tokens.owner_token()
    r = client.get("/login", params={"token": token, "workflow": "flow"})
    page = signed_in_by(r)
    assert page["to"] == "/?workflow=flow" and token not in r.text
    assert page["key"] not in r.headers["set-cookie"] and r.cookies["teamai_session"] not in r.text
    assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
    nonce = re.search(r'<script nonce="([^"]+)">', r.text)[1]
    assert f"script-src 'nonce-{nonce}'" in r.headers["content-security-policy"]
    assert "HttpOnly" in r.headers["set-cookie"] and "Secure" not in r.headers["set-cookie"]


def test_two_ports_of_this_host_are_both_signed_in(client):
    """A browser has one cookie for 7440 and 7441, and a page key for each."""
    token = client.app.state.tokens.owner_token()
    del client.headers["Authorization"]
    first = browser_sign_in(client, token)
    second = browser_sign_in(client, token)
    assert first["key"] != second["key"]
    for page in (first, second):
        assert client.get("/api/devices", headers={"X-TeamAI-Key": page["key"]}).status_code == 200


def test_a_phone_sign_in_never_joins_a_local_one(client):
    local = browser_sign_in(client)
    browser_sign_in(client, client.app.state.tokens.remote_token())
    assert client.get("/api/devices", headers={"X-TeamAI-Key": local["key"]}).status_code == 401


def test_the_old_cookie_is_ignored_and_deleted(client):
    token = client.app.state.tokens.owner_token()
    del client.headers["Authorization"]
    r = client.get("/api/devices", headers={"Cookie": f"harness_owner={token}"})
    assert r.status_code == 401
    assert r.headers["set-cookie"].startswith("harness_owner=; Max-Age=0")
    assert "set-cookie" not in client.get("/healthz").headers


def test_sign_out_of_all_browsers_replaces_the_token_and_closes_sockets(client, browser):
    old = client.app.state.tokens.owner_token()
    me = {"Cookie": f"teamai_session={browser['cookie']}", "X-TeamAI-Key": browser["key"]}
    client.post("/api/workflows", json={"name": "Flow"}, headers=me)
    with client.websocket_connect("/ws/workflows/flow", ["teamai", f"teamai-key.{browser['key']}"], headers=me) as ws:
        assert client.post("/api/devices/sign-out-browsers", headers=me).status_code == 204
        with pytest.raises(WebSocketDisconnect) as closed:
            while True:
                ws.receive_text()
        assert closed.value.code == 4401
    assert client.app.state.tokens.owner_token() != old
    assert _get(client, bearer=old) == 401 and _get(client, cookie=browser["cookie"], key=browser["key"]) == 401


def test_another_device_needs_the_shell_password_to_sign_everybody_out(settings):
    settings.shell_handoff = True
    with TestClient(create_app(settings)) as c:
        devices = c.app.state.devices
        device, _ = devices.seen(None, "x", None, quiet=True)
        devices.allow(device, "Phone")
        r = RemoteClient(c, device).post("/api/devices/sign-out-browsers")
        assert r.status_code == 403 and r.json()["detail"] == {"error": "shell_locked"}


def test_rotate_signs_out_the_other_phones_and_no_local_browser(client, browser):
    devices = client.app.state.devices
    phones = []
    for name in "ab":
        device, _ = devices.seen(None, name, None, quiet=True)
        devices.allow(device, name)
        phones.append(RemoteClient(client, device, headers={"User-Agent": name}))
    assert phones[0].post("/api/devices/rotate").status_code == 200
    assert [p.get("/api/workflows").status_code for p in phones] == [200, 401]
    assert _get(client, cookie=browser["cookie"], key=browser["key"]) == 200


def test_a_sign_in_from_another_device_tells_the_owner_at_once(client):
    told = []
    client.app.state.devices.on_waiting = told.append
    r = client.get("/login", params={"token": client.app.state.tokens.remote_token()}, headers=REMOTE_HEADERS)
    device = r.cookies["harness_device"]
    assert [d["id"] for d in told] == [device] and client.app.state.devices.get(device)["status"] == "pending"
    sessions = client.app.state.browser_sessions
    assert sessions.find(r.cookies["teamai_session"], signed_in_by(r)["key"])
    client.app.state.devices.forget(device)  # no request was made in between: the sign-in is the device's already
    assert sessions.find(r.cookies["teamai_session"], signed_in_by(r)["key"]) is None


def test_a_cookie_over_https_is_secure(client):
    device = client.post("/api/devices/pair-code", json={"base": "https://box.example"}).json()["code"]
    r = client.get("/login", params={"token": client.app.state.tokens.remote_token(), "pair": device},
                   headers={**REMOTE_HEADERS, "X-Forwarded-Proto": "https"})
    cookies = r.headers.get_list("set-cookie")
    assert len(cookies) == 2 and all("Secure" in c and "HttpOnly" in c for c in cookies)


# --- the store ---

def test_the_file_holds_no_value_and_only_its_owner_reads_it(tmp_path):
    s = BrowserSessions(tmp_path)
    new = s.sign_in("local", device="a-device-cookie")
    text = s.path.read_text()
    assert not any(v in text for v in (new.cookie, new.key, new.media, "a-device-cookie"))
    assert stat.S_IMODE(s.path.stat().st_mode) == 0o600
    again = BrowserSessions(tmp_path)  # a restart signs nobody out
    assert again.find(new.cookie, new.key).via == "local" and again.find(new.cookie, new.media, "media")


def test_a_session_ends_after_thirty_days(tmp_path):
    now = [1000.0]
    s = BrowserSessions(tmp_path, clock=lambda: now[0])
    new = s.sign_in("local")
    now[0] += MAX_AGE_S - 1
    assert s.find(new.cookie, new.key)
    now[0] += 1
    assert s.find(new.cookie, new.key) is None
    assert s.sign_in("local", new.cookie).cookie != new.cookie


def test_the_phone_token_alone_never_signs_out_the_computer(tmp_path):
    now = [1000.0]
    s = BrowserSessions(tmp_path, clock=lambda: now[0])
    desk, phone = s.sign_in("local"), s.sign_in("remote")
    for _ in range(MOST):
        now[0] += 1
        s.sign_in("remote")
    assert s.find(desk.cookie, desk.key) and s.find(phone.cookie, phone.key) is None


def test_what_is_open_closes_when_another_program_ends_the_session(tmp_path):
    s, other = BrowserSessions(tmp_path), BrowserSessions(tmp_path)
    new = s.sign_in("local")
    event = s.watch(s.find(new.cookie, new.key).id)
    other.end_all()
    assert s.find("another", "request") is None and event.is_set()


def test_a_device_noted_late_does_not_bring_ended_sessions_back(tmp_path):
    s, other = BrowserSessions(tmp_path), BrowserSessions(tmp_path)
    new = s.sign_in("remote")
    session = s.find(new.cookie, new.key).id
    other.end_all()
    s.bind(session, "a-device")
    assert BrowserSessions(tmp_path).find(new.cookie, new.key) is None


def test_the_oldest_sessions_and_keys_go_first(tmp_path):
    now = [1000.0]
    s = BrowserSessions(tmp_path, clock=lambda: now[0])
    made = []
    for _ in range(MOST + 1):
        now[0] += 1
        made.append(s.sign_in("local"))
    assert [bool(s.find(m.cookie, m.key)) for m in made] == [False] + [True] * MOST
    last = made[-1]
    for _ in range(MOST_KEYS):
        s.sign_in("local", last.cookie)
    assert s.find(last.cookie, last.key) is None


@pytest.mark.parametrize("text", ["", "{", "{}", '[1, {"id": "x"}]', '[{"id": "x", "via": "local", "made": true, "keys": [], "device": null}]'])
def test_a_broken_file_signs_everybody_out_and_works_again(tmp_path, text):
    (tmp_path / "browser-sign-ins.json").write_text(text)
    s = BrowserSessions(tmp_path)
    assert s.find("x", "x") is None
    new = s.sign_in("local")
    assert s.find(new.cookie, new.key)


# --- the owner token ---

def test_the_first_start_after_0_5_0_replaces_the_owner_token_once(settings):
    settings.tokens_dir.mkdir()
    (settings.tokens_dir / "owner_token").write_text("from-0.5.0")
    (settings.tokens_dir / "remote_token").write_text("the-phone")
    with TestClient(create_app(settings)) as c:
        new = c.app.state.tokens.owner_token()
        assert new != "from-0.5.0" and c.app.state.tokens.remote_token() == "the-phone"
    with TestClient(create_app(settings)) as c:
        assert c.app.state.tokens.owner_token() == new


def test_a_link_made_before_the_very_first_start_works(settings, capsys):
    main(["url"], settings)
    link = capsys.readouterr().out.strip()
    with TestClient(create_app(settings)) as c:
        assert c.get("/login?" + link.split("?")[1]).status_code == 200


def test_the_command_line_leaves_the_replacement_to_the_first_start(settings, capsys):
    """0.5.0 may still run: its browsers keep the token in their cookie until 0.5.1 starts."""
    settings.tokens_dir.mkdir()
    (settings.tokens_dir / "owner_token").write_text("from-0.5.0")

    def old_backend(*_):
        raise OSError

    main(["url"], settings)
    assert "token=from-0.5.0" in capsys.readouterr().out
    create_app(settings)  # made, not started
    assert (settings.tokens_dir / "owner_token").read_text() == "from-0.5.0"
    main(["rotate-owner"], settings, ask=old_backend)
    rotated = TokenStore(settings.tokens_dir).owner_token()
    with TestClient(create_app(settings)) as c:
        assert c.app.state.tokens.owner_token() not in ("from-0.5.0", rotated)


def test_importing_the_app_touches_nothing_of_the_owner(tmp_path):
    """The tests import app.main: on the owner's computer that once replaced the token of their live TeamAI."""
    folder = tmp_path / ".config" / "harness"
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    (folder / "owner_token").write_text("live")
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    env = {k: v for k, v in os.environ.items() if not k.startswith("HARNESS_")} | {"HOME": str(tmp_path)}
    code = "import app.main, app.tokens, app.config; print(app.config.Settings.model_fields['tokens_dir'].default)"
    out = subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(app.api.__file__).parents[2], env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.stdout.strip() == str(folder), out.stderr
    assert sorted(str(p) for p in tmp_path.rglob("*")) == before
    assert (folder / "owner_token").read_text() == "live" and stat.S_IMODE(folder.stat().st_mode) == 0o755


def test_the_name_that_uvicorn_asks_for_is_one_app(settings):
    import app.main as module
    with pytest.raises(AttributeError):
        module.no_such_name
    assert module.app is module.app and module.app.state.settings.tokens_dir != Path.home() / ".config/harness"


def test_rotate_owner_from_the_command_line(settings, capsys):
    """Without the backend the files change; a backend that could not be asked sees it."""
    with TestClient(create_app(settings)) as c:
        old = browser_sign_in(c)
        token = c.app.state.tokens.owner_token()

        def not_running(*_):
            raise OSError

        main(["rotate-owner"], settings, ask=not_running)
        assert TokenStore(settings.tokens_dir).owner_token() != token
        assert c.get("/api/devices", headers={"X-TeamAI-Key": old["key"]}).status_code == 401
        assert json.loads((settings.tokens_dir / "browser-sign-ins.json").read_text()) == []
    asked = []
    main(["rotate-owner"], settings, ask=lambda url, token, body: asked.append(url) or {})
    assert asked == [f"http://127.0.0.1:{settings.port}/api/devices/sign-out-browsers"]
    assert "signed out" in capsys.readouterr().out
