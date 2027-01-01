"""Device approval (spec Part 4): an owner sign-in from another device must be allowed once."""

import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.devices import public_id
from app.main import create_app
from app.webhooks import sign
from conftest import REMOTE_HEADERS, OperatorClient, RemoteClient
from fake_telegram import FakeTelegram
from runs_helpers import save

SOCKETS = ("/ws/workflows/flow", "/ws/runs/x", "/ws/operator/flow/terminal")


def _bounded(call, timeout=5):
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(call).result(timeout=timeout)
    finally:
        pool.shutdown(wait=False)


def _close_code(remote, url):
    with remote.websocket_connect(url) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            _bounded(ws.receive_text)
    return exc.value.code


def test_remote_first_visit_is_pending_with_device_cookie(client):
    remote = RemoteClient(client)
    r = remote.get("/api/workflows")
    assert r.status_code == 403 and r.json()["detail"] == {"error": "device_pending"}
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("harness_device=") and "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert "Path=/" in cookie and f"Max-Age={400 * 24 * 3600}" in cookie
    assert remote.device
    # The cookie is kept: the next call is the same pending device, not a new one.
    assert remote.get("/api/workflows").json()["detail"] == {"error": "device_pending"}
    [row] = client.get("/api/devices").json()
    assert row["id"] == public_id(remote.device) and row["status"] == "pending"
    assert row["user_agent"] == REMOTE_HEADERS["User-Agent"]


def test_tailscale_login_is_recorded(client):
    remote = RemoteClient(client, headers={"Tailscale-User-Login": "owner@example.com"})
    remote.get("/api/workflows")
    assert client.get("/api/devices").json()[0]["tailscale_login"] == "owner@example.com"


def test_pending_device_is_refused_on_every_socket(client):
    save(client, "flow", [], [])
    remote = RemoteClient(client)
    for url in SOCKETS:  # with no device cookie at all
        assert _close_code(remote, url) == 4409, url
    assert remote.get("/api/workflows").status_code == 403  # now it has a pending device cookie
    for url in SOCKETS:
        assert _close_code(remote, url) == 4409, url
    # The token in the query string is no way around it either.
    with client.websocket_connect(f"/ws/workflows/flow?token={remote.token}",
                                  headers={"Authorization": "", **REMOTE_HEADERS,
                                           "Cookie": f"harness_device={remote.device}"}) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            _bounded(ws.receive_text)
    assert exc.value.code == 4409


def test_allowed_device_gets_through(client, allowed_remote):
    save(client, "flow", [], [])
    assert allowed_remote.get("/api/workflows").status_code == 200
    with allowed_remote.websocket_connect("/ws/workflows/flow") as ws:
        ws.send_text("ping")
        assert _bounded(ws.receive_text) == "pong"


def test_owner_allows_a_pending_device(client):
    remote = RemoteClient(client)
    remote.get("/api/workflows")
    r = client.post(f"/api/devices/{public_id(remote.device)}/allow", json={"name": "Phone"})
    assert r.status_code == 200
    assert remote.get("/api/workflows").status_code == 200
    assert client.post(f"/api/devices/{public_id(remote.device)}/rename", json={"name": "My phone"}).status_code == 200
    assert client.get("/api/devices").json()[0]["name"] == "My phone"
    assert client.post("/api/devices/nope/allow", json={"name": "x"}).status_code == 404


def test_denied_device_stays_out(client):
    save(client, "flow", [], [])
    remote = RemoteClient(client)
    remote.get("/api/workflows")
    assert client.post(f"/api/devices/{public_id(remote.device)}/deny").status_code == 200
    r = remote.get("/api/workflows")
    assert r.status_code == 403 and r.json()["detail"] == {"error": "device_denied"}
    for url in SOCKETS:
        assert _close_code(remote, url) == 4409, url


def test_deny_closes_an_open_socket(client, allowed_remote):
    save(client, "flow", [], [])
    with allowed_remote.websocket_connect("/ws/workflows/flow") as ws:
        ws.send_text("ping")
        assert _bounded(ws.receive_text) == "pong"
        assert client.post(f"/api/devices/{public_id(allowed_remote.device)}/deny").status_code == 200
        with pytest.raises(WebSocketDisconnect) as exc:
            _bounded(ws.receive_text)
    assert exc.value.code == 4409


def test_forget_closes_an_open_socket_with_4410(client, allowed_remote):
    save(client, "flow", [], [])
    for url in ("/ws/workflows/flow", "/ws/operator/flow/terminal"):
        with allowed_remote.websocket_connect(url) as ws:
            if url == "/ws/workflows/flow":
                ws.send_text("ping")
                assert _bounded(ws.receive_text) == "pong"
            assert client.delete(f"/api/devices/{public_id(allowed_remote.device)}").status_code == 204
            with pytest.raises(WebSocketDisconnect) as exc:
                while True:  # the terminal sends its backlog first
                    _bounded(ws.receive_bytes if url.endswith("terminal") else ws.receive_text)
            assert exc.value.code == 4410, url
        # Forgotten: the device must be approved again.
        r = allowed_remote.get("/api/workflows")
        assert r.json()["detail"] == {"error": "device_pending"}
        client.post(f"/api/devices/{public_id(allowed_remote.device)}/allow", json={"name": "Phone"})


def test_this_machine_never_asks(client):
    assert client.get("/api/workflows").status_code == 200
    remote_token = client.app.state.tokens.remote_token()
    r = client.get("/api/workflows", headers={"Authorization": f"Bearer {remote_token}"})
    assert r.status_code == 200 and "harness_device" not in r.headers.get("set-cookie", "")
    assert client.get("/api/devices").json() == []


def test_pair_code_login_allows_the_device_once(client):
    remote_token = client.app.state.tokens.remote_token()
    r = client.post("/api/devices/pair-code", json={"base": "https://phone.example.ts.net/"})
    assert r.status_code == 200
    code = r.json()["code"]
    assert r.json()["url"] == f"https://phone.example.ts.net/login?token={remote_token}&pair={code}"
    phone = RemoteClient(client)
    r = phone.get(f"/login?token={remote_token}&pair={code}", follow_redirects=False)
    assert r.status_code == 303 and phone.device
    assert phone.get("/api/workflows").status_code == 200
    [row] = client.get("/api/devices").json()
    assert row["name"] == "Paired phone" and row["status"] == "allowed"
    other = RemoteClient(client, headers={"User-Agent": "OtherPhone/2.0"})
    assert other.get(f"/login?token={remote_token}&pair={code}", follow_redirects=False).status_code == 303
    assert other.get("/api/workflows").json()["detail"] == {"error": "device_pending"}


def test_pair_code_base_comes_from_the_forwarded_host(client, allowed_remote):
    r = allowed_remote.post("/api/devices/pair-code", json={},
                            headers={"X-Forwarded-Host": "box.example.ts.net", "X-Forwarded-Proto": "https"})
    assert r.status_code == 200
    assert r.json()["url"].startswith("https://box.example.ts.net/login?token=")


def test_rotate_forgets_other_remote_devices_and_keeps_the_caller(client, allowed_remote):
    devices = client.app.state.devices
    other_id, _ = devices.seen(None, "OtherPhone/2.0", None, quiet=True)
    devices.allow(other_id, "Tablet")
    other = RemoteClient(client, other_id, headers={"User-Agent": "OtherPhone/2.0"})
    old = client.app.state.tokens.remote_token()
    r = allowed_remote.post("/api/devices/rotate")
    assert r.status_code == 200
    new = r.json()["remote_token"]
    assert new != old and new == client.app.state.tokens.remote_token()
    assert [d["id"] for d in client.get("/api/devices").json()] == [public_id(allowed_remote.device)]
    assert other.get("/api/workflows").status_code == 401  # the old remote token
    assert allowed_remote.token == new  # its cookie was replaced, so the caller stays signed in
    assert allowed_remote.get("/api/workflows").status_code == 200


def test_device_routes_are_owner_only(client):
    op = OperatorClient(client, "flow")
    assert op.get("/api/devices").status_code == 403
    assert op.post("/api/devices/pair-code", json={}).status_code == 403
    assert op.post("/api/devices/rotate").status_code == 403


def test_device_approval_false_skips_the_gate(settings):
    settings.device_approval = False
    with TestClient(create_app(settings)) as c:
        remote = RemoteClient(c)
        assert remote.get("/api/workflows").status_code == 200
        assert remote.device is None


def test_hooks_and_package_health_are_not_gated(client):
    save(client, "flow", [{"id": "hook", "type": "webhook_input", "config": {}}], [])
    r = client.put("/api/webhooks/orders", json={"slug": "flow", "enabled": True})
    secret = r.json()["secret"]
    raw = json.dumps({"order": 1}).encode()
    ts = str(int(time.time()))
    headers = {"X-TeamAI-Timestamp": ts, "X-TeamAI-Signature": sign(secret, ts, raw),
               "Content-Type": "application/json", "Authorization": "", **REMOTE_HEADERS}
    assert client.post("/hooks/orders", content=raw, headers=headers).status_code == 202
    # Unsigned, a health post is refused for its signature, not for a device.
    r = client.post("/package-health/box-1", content=b"{}", headers={"Authorization": "", **REMOTE_HEADERS})
    assert r.status_code in (401, 404) and "device" not in r.text


@pytest.fixture
def paired_fake(client):
    f = FakeTelegram()
    svc = client.app.state.telegram
    svc._api_factory = f.factory()
    svc._autostart = False
    svc._backoff_s = 0.001
    assert client.put("/api/telegram", json={"bot_token": "123:abc"}).status_code == 200
    f.push_message(chat_id=42, text=f"/pair {svc.status()['pairing_code']}")
    client.portal.call(f.drain, svc)
    f.sent.clear()
    return f


def _device_lines(fake):
    return [t for _, t in fake.sent if "device" in t]


def test_telegram_line_once_per_pending_device(client, paired_fake):
    ua = "PhoneBrowser/1.0 " + "x" * 200
    remote = RemoteClient(client, headers={"User-Agent": ua})
    remote.get("/api/workflows")
    deadline = time.time() + 5
    while not _device_lines(paired_fake) and time.time() < deadline:
        time.sleep(0.02)
    assert _device_lines(paired_fake) == [
        f"[TeamAI] A new device is waiting for approval in Settings → Devices: {ua[:80]}"]
    remote.get("/api/workflows")
    remote.get("/api/workflows")
    time.sleep(0.2)
    assert len(_device_lines(paired_fake)) == 1


def test_two_cookie_less_clients_with_one_ua_and_ip_are_two_devices(client):
    first, second = RemoteClient(client), RemoteClient(client)
    first.get("/api/workflows")
    second.get("/api/workflows")
    assert first.device and second.device and first.device != second.device
    assert client.post(f"/api/devices/{public_id(first.device)}/allow", json={"name": "Phone"}).status_code == 200
    assert first.get("/api/workflows").status_code == 200
    assert second.get("/api/workflows").json()["detail"] == {"error": "device_pending"}


def test_pair_code_login_mints_a_fresh_id_for_a_cookie_less_client(client):
    remote_token = client.app.state.tokens.remote_token()
    waiting = RemoteClient(client)  # same UA and IP, already pending
    waiting.get("/api/workflows")
    code = client.post("/api/devices/pair-code", json={"base": "https://phone.example.ts.net"}).json()["code"]
    phone = RemoteClient(client)
    assert phone.get(f"/login?token={remote_token}&pair={code}", follow_redirects=False).status_code == 303
    assert phone.device and phone.device != waiting.device
    assert phone.get("/api/workflows").status_code == 200
    assert waiting.get("/api/workflows").json()["detail"] == {"error": "device_pending"}
    statuses = {d["id"]: d["status"] for d in client.get("/api/devices").json()}
    assert statuses == {public_id(phone.device): "allowed", public_id(waiting.device): "pending"}


def test_the_recorded_ip_is_the_last_forwarded_hop(client):
    remote = RemoteClient(client, headers={"X-Forwarded-For": "198.51.100.7, 192.0.2.10"})
    remote.get("/api/workflows")
    assert client.get("/api/devices").json()[0]["ip"] == "192.0.2.10"


# Connect phone from this machine (final review item 2): never a localhost link in the QR code.

def test_pair_code_from_a_loopback_page_says_so(client):
    r = client.post("/api/devices/pair-code", json={"base": "http://localhost:7441"})
    assert r.status_code == 200
    assert r.json()["loopback"] is True and r.json()["public_url"] is None


def test_pair_code_uses_the_public_url_over_the_pages_base(client):
    client.app.state.settings.public_url = "https://box.example.ts.net/"
    r = client.post("/api/devices/pair-code", json={"base": "http://127.0.0.1:7440"})
    body = r.json()
    assert body["url"].startswith("https://box.example.ts.net/login?token=")
    assert body["loopback"] is False and body["public_url"] == "https://box.example.ts.net/"


def test_a_typed_base_wins_over_the_public_url(client):
    client.app.state.settings.public_url = "http://localhost:7440"
    r = client.post("/api/devices/pair-code", json={"base": "https://typed.example.ts.net", "typed": True})
    assert r.json()["url"].startswith("https://typed.example.ts.net/login?token=")
    assert r.json()["loopback"] is False


@pytest.mark.parametrize("base", ["http://localhost", "http://127.0.0.2:7440", "http://[::1]:7440",
                                  "http://app.localhost:7441", "http://0.0.0.0:7440"])
def test_loopback_bases(client, base):
    assert client.post("/api/devices/pair-code", json={"base": base}).json()["loopback"] is True


def test_public_url_comes_from_the_environment(monkeypatch, tmp_path):
    from app.config import Settings
    monkeypatch.setenv("HARNESS_PUBLIC_URL", "https://box.example.ts.net")
    assert Settings(env_file=tmp_path / ".env").public_url == "https://box.example.ts.net"


# Owner's live check: a dropped port, a malformed HARNESS_PUBLIC_URL, a sign-in lost on browser close.

def test_a_forwarded_host_without_its_port_takes_the_port_from_the_page(client, allowed_remote):
    r = allowed_remote.post("/api/devices/pair-code", json={"base": "https://box.example.ts.net:7443"},
                            headers={"X-Forwarded-Host": "box.example.ts.net", "X-Forwarded-Proto": "https"})
    assert r.json()["url"].startswith("https://box.example.ts.net:7443/login?token=")


def test_a_forwarded_host_is_not_replaced_by_a_page_on_another_host(client, allowed_remote):
    r = allowed_remote.post("/api/devices/pair-code", json={"base": "https://evil.example.com:7443"},
                            headers={"X-Forwarded-Host": "box.example.ts.net", "X-Forwarded-Proto": "https"})
    assert r.json()["url"].startswith("https://box.example.ts.net/login?token=")


def test_a_public_url_without_a_scheme_is_named_in_the_error(client):
    client.app.state.settings.public_url = "box.example.ts.net"
    r = client.post("/api/devices/pair-code", json={"base": "http://127.0.0.1:7440"})
    assert r.status_code == 400
    assert "HARNESS_PUBLIC_URL" in r.json()["detail"] and "https://" in r.json()["detail"]


def test_the_sign_in_cookie_lasts_thirty_days(client):
    token = client.app.state.tokens.owner_token()
    r = client.get(f"/login?token={token}", follow_redirects=False)
    cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith("harness_owner="))
    assert f"Max-Age={30 * 24 * 3600}" in cookie


def test_startup_warns_about_a_public_url_without_a_scheme(settings, caplog):
    import logging
    from fastapi.testclient import TestClient
    from app.main import create_app
    settings.public_url = "box.example.ts.net"
    with caplog.at_level(logging.WARNING):
        with TestClient(create_app(settings)):
            pass
    assert any("HARNESS_PUBLIC_URL" in r.getMessage() for r in caplog.records)


# POST /api/login/pair: the app's way into the Connect phone link (Bearer only).
def _code(client):
    return client.post("/api/devices/pair-code", json={"base": "https://phone.example.ts.net"}).json()["code"]


def _pair(client, pair, token=None, device=None, headers=None):
    token = token or client.app.state.tokens.remote_token()
    cookie = {"Cookie": f"harness_device={device}"} if device else {}
    return client.post("/api/login/pair", json={"pair": pair},
                       headers={**REMOTE_HEADERS, **cookie, "Authorization": f"Bearer {token}", **(headers or {})})


def test_pair_with_a_good_code_allows_the_device_and_returns_its_id(client):
    r = _pair(client, _code(client))
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "allowed" and body["device"]
    assert "token" not in json.dumps(body)
    [row] = client.get("/api/devices").json()
    assert row["id"] == public_id(body["device"]) and row["name"] == "Paired phone" and row["status"] == "allowed"


def test_the_returned_id_as_cookie_passes_the_device_gate(client):
    device = _pair(client, _code(client)).json()["device"]
    r = client.get("/api/workflows", headers={**REMOTE_HEADERS, "Authorization": f"Bearer {client.app.state.tokens.remote_token()}",
                                              "Cookie": f"harness_device={device}"})
    assert r.status_code == 200


def test_a_used_code_leaves_a_new_device_pending(client):
    code = _code(client)
    assert _pair(client, code).json()["state"] == "allowed"
    r = _pair(client, code, headers={"User-Agent": "OtherPhone/2.0"})
    assert r.status_code == 200 and r.json()["state"] == "pending" and r.json()["device"]


def _notices(client) -> list[dict]:
    seen: list[dict] = []
    client.app.state.devices.on_waiting = seen.append
    return seen


def test_pairing_with_a_used_code_tells_the_owner_a_device_is_waiting_once(client):
    code = _code(client)
    assert _pair(client, code).json()["state"] == "allowed"
    notices = _notices(client)
    r = _pair(client, code, headers={"User-Agent": "OtherPhone/2.0"})
    assert r.json()["state"] == "pending"
    device = r.json()["device"]
    assert [n["id"] for n in notices] == [device]
    _pair(client, code, device=device, headers={"User-Agent": "OtherPhone/2.0"})  # it tries again
    assert [n["id"] for n in notices] == [device]


def test_pairing_with_no_code_tells_the_owner_a_device_is_waiting(client):
    notices = _notices(client)
    r = _pair(client, "")
    assert r.json()["state"] == "pending"
    assert [n["id"] for n in notices] == [r.json()["device"]]


def test_pairing_with_a_good_code_tells_the_owner_nothing(client):
    notices = _notices(client)
    assert _pair(client, _code(client)).json()["state"] == "allowed"
    assert notices == []


def test_no_code_reports_the_state_of_the_cookie_device(client, allowed_remote):
    r = _pair(client, "", device=allowed_remote.device)
    assert r.json() == {"device": allowed_remote.device, "state": "allowed"}
    assert [d["id"] for d in client.get("/api/devices").json()] == [public_id(allowed_remote.device)]


def test_a_bad_token_is_403_and_keeps_the_code_usable(client):
    code = _code(client)
    r = _pair(client, code, token="nope")
    assert r.status_code == 403 and r.json()["detail"] == "bad token"
    assert _pair(client, code).json()["state"] == "allowed"


def test_an_operator_token_is_403(client, operator):
    code = _code(client)
    token = operator.headers["Authorization"].split()[1]
    assert _pair(client, code, token=token).status_code == 403
    assert client.get("/api/devices").json() == []
    assert _pair(client, code).json()["state"] == "allowed"


def test_with_device_approval_off_there_is_no_device(client):
    client.app.state.settings.device_approval = False
    assert _pair(client, _code(client)).json() == {"device": None, "state": "allowed"}


def test_the_owner_cookie_alone_is_not_accepted(client):
    code = _code(client)
    token = client.app.state.tokens.remote_token()
    r = client.post("/api/login/pair", json={"pair": code},
                    headers={**REMOTE_HEADERS, "Authorization": "", "Cookie": f"harness_owner={token}"})
    assert r.status_code == 403 and r.json()["detail"] == "bad token"
    assert _pair(client, code).json()["state"] == "allowed"


def test_a_good_code_does_not_re_allow_a_denied_device(client, allowed_remote):
    client.app.state.devices.deny(allowed_remote.device)
    code = _code(client)
    r = _pair(client, code, device=allowed_remote.device)
    assert r.json() == {"device": allowed_remote.device, "state": "denied"}
    assert client.app.state.devices.get(allowed_remote.device)["status"] == "denied"
    assert _pair(client, code).json()["state"] == "allowed"  # the code was not spent on it
