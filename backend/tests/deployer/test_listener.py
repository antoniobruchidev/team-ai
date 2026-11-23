"""The listener for servers: a second HTTP server on 0.0.0.0:<port> that serves only the two signed
routes, off by default, bound and unbound from the Deployed tab without a restart; and the rotation
grace that keeps a rotated TeamAI webhook secret valid until every deployment posting to it is pushed."""

import json
import socket
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from app.deployer import listener as L
from app.deployer.listener import ServerListener, sub_app
from app.deployer.settings import DeployerSettings
from app.hooks_common import signed
from app.main import create_app
from app.store.webhook_secrets import WebhookSecrets
from app.webhooks import WEBHOOK_MAX_BYTES, sign
from fastapi.testclient import TestClient
from tests.api.runs_helpers import save
from tests.api.test_package_health_api import _beat, _instance
from tests.deployer.test_ops import _build, _deploy, _forget, _manifest, env  # noqa: F401 - env is a fixture

HOOK = {"id": "hook", "type": "webhook_input", "config": {}}


@pytest.fixture(autouse=True)
def _loopback(monkeypatch):
    """Tests never open a public port: the listener binds loopback here."""
    monkeypatch.setattr(L, "BIND_HOST", "127.0.0.1")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _closed_within(sock: socket.socket, seconds: float) -> float | None:
    """Seconds until the server closed `sock` (reading and dropping what it sent), None if it did not."""
    start = time.monotonic()
    sock.settimeout(0.1)
    while time.monotonic() - start < seconds:
        try:
            if sock.recv(65536) == b"":
                return time.monotonic() - start
        except TimeoutError:
            continue
        except OSError:  # reset by the server
            return time.monotonic() - start
    return None


def _signed(secret: str, raw: bytes) -> dict:
    ts = str(int(time.time()))
    return {"X-TeamAI-Timestamp": ts, "X-TeamAI-Signature": sign(secret, ts, raw),
            "Content-Type": "application/json"}


def _hook(client, name="orders") -> str:
    save(client, "Flow", [HOOK], [])
    r = client.put(f"/api/webhooks/{name}", json={"slug": "flow", "enabled": True})
    assert r.status_code == 200, r.text
    return r.json()["secret"]


def _on(client, port: int, enabled: bool = True):
    return client.put("/api/deployer/listener", json={"enabled": enabled, "port": port})


def _refused(port: int) -> bool:
    try:
        httpx.get(f"http://127.0.0.1:{port}/", timeout=2)
    except httpx.ConnectError:
        return True
    return False


# --------------------------------------------------------------------------------------- the sub-app

def test_only_two_routes():
    app = sub_app(SimpleNamespace())
    from app.api import hooks, package_health

    assert [r.original_router for r in app.routes] == [hooks.router, package_health.router]
    paths = {(r.path, tuple(sorted(r.methods))) for inc in app.routes for r in inc.original_router.routes}
    assert paths == {("/hooks/{name}", ("POST",)), ("/package-health/{name}", ("POST",))}
    assert app.openapi_url is None and app.docs_url is None and app.redoc_url is None


def test_off_by_default(client):
    assert client.get("/api/deployer/listener").json() == {"enabled": False, "port": None, "running": False}
    assert client.app.state.server_listener.running is False


# ---------------------------------------------------------------------------------- a real listener

def test_listener_takes_a_signed_hook_post(client):
    secret = _hook(client)
    port = _free_port()
    r = _on(client, port)
    assert r.status_code == 200, r.text
    assert r.json() == {"enabled": True, "port": port, "running": True}
    base = f"http://127.0.0.1:{port}"
    raw = json.dumps({"order": 7}).encode()
    r = httpx.post(f"{base}/hooks/orders", content=raw, headers=_signed(secret, raw))
    assert r.status_code == 202, r.text
    assert "run_id" in r.json()
    assert "server" not in r.headers
    gone = httpx.get(f"{base}/")
    assert gone.status_code == 404
    assert httpx.get(f"{base}/api/workflows").status_code == 404
    _on(client, port, False)


def test_every_other_path_is_the_same_tiny_404(client):
    _hook(client)
    port = _free_port()
    assert _on(client, port).status_code == 200
    base = f"http://127.0.0.1:{port}"
    owner = {"Authorization": client.headers["Authorization"]}
    first = httpx.get(f"{base}/")
    assert first.status_code == 404 and len(first.content) < 40
    for method, path in [("GET", "/"), ("GET", "/api/workflows"), ("GET", "/api/deployer/listener"),
                         ("PUT", "/api/deployer/listener"), ("GET", "/docs"), ("GET", "/openapi.json"),
                         ("GET", "/redoc"), ("GET", "/healthz"), ("GET", "/assets/index.js"),
                         ("GET", "/index.html"), ("GET", "/login"), ("POST", "/login"), ("GET", "/ws"),
                         ("GET", "/hooks/orders"), ("PUT", "/hooks/orders"), ("DELETE", "/hooks/orders"),
                         ("OPTIONS", "/hooks/orders"), ("HEAD", "/package-health/x"),
                         ("POST", "/hooks/orders/extra"), ("POST", "/hooks/"), ("POST", "/hooks"),
                         ("POST", "/api/webhooks/orders/rotate"), ("POST", "//hooks/orders"),
                         ("POST", "/package-health"), ("POST", "/HOOKS/orders")]:
        r = httpx.request(method, base + path, headers=owner, cookies={"harness_session": "x"})
        assert r.status_code == 404, (method, path, r.status_code)
        if method != "HEAD":
            assert r.content == first.content, (method, path)
        assert "set-cookie" not in r.headers
    _on(client, port, False)


def test_owner_token_and_cookies_do_not_sign_a_post(client):
    _hook(client)
    port = _free_port()
    assert _on(client, port).status_code == 200
    r = httpx.post(f"http://127.0.0.1:{port}/hooks/orders", content=b"{}",
                   headers={"Authorization": client.headers["Authorization"], "Content-Type": "application/json"},
                   cookies={"harness_session": "x"})
    assert r.status_code == 401
    r = httpx.post(f"http://127.0.0.1:{port}/package-health/nobody", content=b"{}",
                   headers={"Authorization": client.headers["Authorization"]})
    assert r.status_code == 401
    _on(client, port, False)


def test_an_unknown_name_answers_as_a_bad_signature_on_the_listener(client):
    secret = _hook(client)
    port = _free_port()
    assert _on(client, port).status_code == 200
    base = f"http://127.0.0.1:{port}"
    raw = b"{}"
    bad = httpx.post(f"{base}/hooks/orders", content=raw, headers=_signed("wrong", raw))
    assert bad.status_code == 401
    for path in ("/hooks/nobody", "/package-health/nobody", "/package-health/Bad_Name"):
        r = httpx.post(base + path, content=raw, headers=_signed(secret, raw))
        assert (r.status_code, r.content) == (401, bad.content), path
    saved = client.headers.pop("Authorization")
    try:  # the main app keeps its 404: only the listener faces the internet
        assert client.post("/hooks/nobody", content=raw, headers=_signed(secret, raw)).status_code == 404
    finally:
        client.headers["Authorization"] = saved
    _on(client, port, False)


def test_oversized_headers_close_the_connection(client):
    port = _free_port()
    assert _on(client, port).status_code == 200
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        try:
            s.sendall(b"POST /hooks/orders HTTP/1.1\r\nHost: a\r\nX-Big: " + b"a" * (200 * 1024))
        except OSError:
            pass  # closed while we were still sending
        assert _closed_within(s, 5) is not None
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        try:
            s.sendall(b"GET / HTTP/1.1\r\nHost: a\r\n" + b"X-H: y\r\n" * 4000)
        except OSError:
            pass
        assert _closed_within(s, 5) is not None
    assert httpx.get(f"http://127.0.0.1:{port}/").status_code == 404  # still serving
    assert client.get("/healthz").status_code == 200  # and so is TeamAI
    _on(client, port, False)


def test_an_idle_connection_is_closed_at_the_deadline(client, monkeypatch):
    monkeypatch.setattr(L, "REQUEST_DEADLINE_S", 0.5)
    port = _free_port()
    assert _on(client, port).status_code == 200
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        took = _closed_within(s, 5)
    assert took is not None and took < 2
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:  # headers half sent
        s.sendall(b"POST /hooks/orders HTTP/1.1\r\nHost: a\r\n")
        took = _closed_within(s, 5)
    assert took is not None and took < 2
    _on(client, port, False)


def test_a_trickled_body_is_cut_off(client, monkeypatch):
    monkeypatch.setattr(L, "REQUEST_DEADLINE_S", 0.5)
    secret = _hook(client)
    port = _free_port()
    assert _on(client, port).status_code == 200
    raw = b"x" * 40
    head = "".join(f"{k}: {v}\r\n" for k, v in _signed(secret, raw).items())
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(f"POST /hooks/orders HTTP/1.1\r\nHost: a\r\nContent-Length: {len(raw)}\r\n{head}\r\n".encode())
        start = time.monotonic()
        closed = False
        for i in range(len(raw)):
            try:
                s.sendall(raw[i:i + 1])
            except OSError:
                closed = True
                break
            time.sleep(0.1)
        took = time.monotonic() - start
        assert closed or _closed_within(s, 1) is not None
        assert took < 3  # cut long before the 4 s the body would take
    assert client.get("/api/webhooks").json()["webhooks"][0]["posts"] == []  # nothing started
    _on(client, port, False)


def _beat_from(port, inst, source="127.0.0.1"):
    raw = _beat(id=f"hb-{time.monotonic_ns()}")
    ts = str(int(time.time()))
    with httpx.Client(transport=httpx.HTTPTransport(local_address=source), timeout=5) as c:
        return c.post(f"http://127.0.0.1:{port}/package-health/{inst['name']}", content=raw,
                      headers={"X-TeamAI-Timestamp": ts, "X-TeamAI-Signature": sign(inst["secret"], ts, raw),
                               "Content-Type": "application/json"})


def _connect(port, source):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind((source, 0))
    s.settimeout(5)
    s.connect(("127.0.0.1", port))
    return s


def test_a_heartbeat_gets_through_past_the_connection_cap(client, monkeypatch):
    monkeypatch.setattr(L, "HEAD_DEADLINE_S", 1.0)
    inst = _instance(client)
    port = _free_port()
    assert _on(client, port).status_code == 200
    # 16 addresses x 4 fill the global cap
    idle = [_connect(port, f"127.0.0.{10 + i // 4}") for i in range(L.MAX_CONNECTIONS)]
    try:
        time.sleep(0.2)
        # past the cap, a new connection is closed at once, not answered 503
        with _connect(port, "127.0.0.3") as extra:
            assert _closed_within(extra, 0.5) is not None
        # the idle ones are closed by the deadline: the bounded close frees the slots
        assert all(_closed_within(s, 3) is not None for s in idle)
        r = _beat_from(port, inst, "127.0.0.2")
        assert r.status_code == 202, r.text
    finally:
        for s in idle:
            s.close()
    _on(client, port, False)


def test_one_address_reconnecting_cannot_crowd_out_a_heartbeat(client):
    inst = _instance(client)
    port = _free_port()
    assert _on(client, port).status_code == 200
    stop = threading.Event()

    def flood():  # four idle sockets from 127.0.0.2, each replaced the moment it is closed
        socks = []
        while not stop.is_set():
            socks = [s for s in socks if s.fileno() != -1]
            while len(socks) < 6:
                try:
                    socks.append(_connect(port, "127.0.0.2"))
                except OSError:
                    break
            for s in list(socks):
                s.setblocking(False)
                try:
                    if s.recv(1) == b"":
                        s.close()
                except BlockingIOError:
                    pass
                except OSError:
                    s.close()
            time.sleep(0.02)
        for s in socks:
            s.close()

    t = threading.Thread(target=flood, daemon=True)
    t.start()
    try:
        time.sleep(0.3)
        # its fifth socket and on are closed at once
        with _connect(port, "127.0.0.2") as extra:
            assert _closed_within(extra, 0.5) is not None
        ok = sum(_beat_from(port, inst).status_code == 202 for _ in range(10))
        assert ok == 10
    finally:
        stop.set()
        t.join(5)
    _on(client, port, False)


def test_a_keep_alive_client_is_closed_after_one_response(client):
    port = _free_port()
    assert _on(client, port).status_code == 200
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(b"GET / HTTP/1.1\r\nHost: a\r\nConnection: keep-alive\r\n\r\n"
                  b"GET / HTTP/1.1\r\nHost: a\r\n\r\n")
        got = b""
        s.settimeout(3)
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            got += chunk
    assert got.count(b"HTTP/1.1 404") == 1
    assert b"connection: close" in got.lower()
    r = httpx.get(f"http://127.0.0.1:{port}/")
    assert r.headers["connection"] == "close"
    _on(client, port, False)


def test_headers_trickled_past_the_head_deadline_are_cut(client, monkeypatch):
    monkeypatch.setattr(L, "HEAD_DEADLINE_S", 0.5)
    port = _free_port()
    assert _on(client, port).status_code == 200
    head = b"POST /hooks/orders HTTP/1.1\r\nHost: a\r\nX-Slow: " + b"a" * 60
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        start = time.monotonic()
        closed = False
        for i in range(len(head)):
            try:
                s.sendall(head[i:i + 1])
            except OSError:
                closed = True
                break
            time.sleep(0.05)
        assert closed or _closed_within(s, 1) is not None
        assert time.monotonic() - start < 2.5  # cut long before the 3+ s the headers would take
    _on(client, port, False)


def test_a_body_past_the_cap_is_refused_before_it_is_read(client):
    secret = _hook(client)
    port = _free_port()
    assert _on(client, port).status_code == 200
    base = f"http://127.0.0.1:{port}"
    raw = b"[" + b"1," * (WEBHOOK_MAX_BYTES // 2) + b"1]"
    r = httpx.post(f"{base}/hooks/orders", content=raw, headers=_signed(secret, raw))
    assert r.status_code == 413
    # a claimed length past the cap is answered from the header alone
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(b"POST /package-health/x HTTP/1.1\r\nHost: a\r\nContent-Length: 999999999\r\n\r\n")
        head = s.recv(200)
    assert head.startswith(b"HTTP/1.1 413")
    # a POST with no length (a chunked body) is refused before routing: known and unknown names alike
    def chunks():
        yield b"{}"

    known = httpx.post(f"{base}/hooks/orders", content=chunks(), headers=_signed(secret, b"{}"))
    unknown = httpx.post(f"{base}/hooks/nobody", content=chunks(), headers=_signed(secret, b"{}"))
    assert known.status_code == 413
    assert (unknown.status_code, unknown.content) == (413, known.content)
    assert client.get("/api/webhooks").json()["webhooks"][0]["posts"] == []
    _on(client, port, False)


def test_off_closes_the_socket_and_a_new_port_rebinds(client):
    secret = _hook(client)
    port, other = _free_port(), _free_port()
    assert _on(client, port).status_code == 200
    assert not _refused(port)
    r = _on(client, port, False)
    assert r.status_code == 200 and r.json() == {"enabled": False, "port": port, "running": False}
    assert _refused(port)
    assert _on(client, port).status_code == 200
    r = _on(client, other)
    assert r.status_code == 200 and r.json()["port"] == other
    assert _refused(port)
    raw = b"{}"
    assert httpx.post(f"http://127.0.0.1:{other}/hooks/orders", content=raw,
                      headers=_signed(secret, raw)).status_code == 202
    assert DeployerSettings(client.app.state.settings.tokens_dir / "deployer.json").listener() == {
        "enabled": True, "port": other}
    _on(client, other, False)


def test_port_in_use_409(client):
    port = _free_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", port))
        holder.listen()
        r = _on(client, port)
        assert r.status_code == 409
        assert r.json()["detail"] == f"port {port} is in use"
        assert client.get("/healthz").status_code == 200  # TeamAI keeps running
        assert client.get("/api/deployer/listener").json() == {"enabled": False, "port": None, "running": False}


def test_a_busy_new_port_keeps_the_old_one(client):
    port, busy = _free_port(), _free_port()
    assert _on(client, port).status_code == 200
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", busy))
        holder.listen()
        assert _on(client, busy).status_code == 409
    assert not _refused(port)
    assert client.get("/api/deployer/listener").json() == {"enabled": True, "port": port, "running": True}
    _on(client, port, False)


@pytest.mark.parametrize("body", [{"enabled": True, "port": 80}, {"enabled": True, "port": 70000},
                                  {"enabled": True, "port": None}, {"enabled": True, "port": 7440}])
def test_bad_ports_are_refused(client, body):
    client.app.state.settings.port = 7440
    r = client.put("/api/deployer/listener", json=body)
    assert r.status_code == 422, r.text
    assert client.app.state.server_listener.running is False


def test_only_the_owner_sets_it(client, operator):
    assert operator.put("/api/deployer/listener", json={"enabled": True, "port": _free_port()}).status_code == 403
    assert client.app.state.server_listener.running is False


def test_setting_restored_on_start(settings):
    port = _free_port()
    DeployerSettings(settings.tokens_dir / "deployer.json").set_listener(True, port)
    with TestClient(create_app(settings)) as c:
        assert c.app.state.server_listener.running is True
        assert httpx.get(f"http://127.0.0.1:{port}/").status_code == 404
    assert _refused(port)  # stopped with TeamAI


def test_a_busy_port_at_start_does_not_stop_teamai(settings):
    port = _free_port()
    DeployerSettings(settings.tokens_dir / "deployer.json").set_listener(True, port)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", port))
        holder.listen()
        with TestClient(create_app(settings)) as c:
            c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
            assert c.get("/healthz").status_code == 200
            assert c.get("/api/deployer/listener").json() == {"enabled": True, "port": port, "running": False}


@pytest.mark.parametrize("text", ["not json", json.dumps({"listener": {"enabled": True, "port": "x"}}),
                                  json.dumps({"listener": {"enabled": True, "port": 80}})])
def test_a_corrupt_setting_starts_nothing(settings, text):
    settings.tokens_dir.mkdir(parents=True, exist_ok=True)
    (settings.tokens_dir / "deployer.json").write_text(text)
    with TestClient(create_app(settings)) as c:
        assert c.app.state.server_listener.running is False


async def test_listener_stop_when_never_started_is_harmless():
    listener = ServerListener(SimpleNamespace())
    await listener.stop()
    assert listener.running is False


# ------------------------------------------------------------------------------------ rotation grace

def _accepts(secrets: WebhookSecrets, name: str, secret: str) -> bool:
    raw = b"{}"
    request = SimpleNamespace(headers={k.lower(): v for k, v in _signed(secret, raw).items()})
    return signed(lambda: secrets.accepted(name), request, raw)


def test_rotation_without_deployments_has_no_grace(tmp_path):
    secrets = WebhookSecrets(tmp_path / "webhook-secrets.json")
    secrets.set("orders", "old-secret-1")
    new = secrets.rotate("orders", [])
    assert new != "old-secret-1"
    assert _accepts(secrets, "orders", new) and not _accepts(secrets, "orders", "old-secret-1")


def test_rotating_twice_keeps_what_each_deployment_holds(tmp_path):
    secrets = WebhookSecrets(tmp_path / "webhook-secrets.json")
    secrets.set("orders", "s1")
    secrets.landed("box/a", [("orders", "s1")])
    secrets.landed("box/b", [("orders", "s1")])
    s2 = secrets.rotate("orders", ["box/a", "box/b"])
    secrets.landed("box/a", [("orders", s2)])  # box/a got s2; box/b still holds s1
    s3 = secrets.rotate("orders", ["box/a", "box/b"])
    assert secrets.accepted("orders")[0] == s3
    assert _accepts(secrets, "orders", s2) and _accepts(secrets, "orders", "s1")
    secrets.landed("box/b", [("orders", s3)])
    assert not _accepts(secrets, "orders", "s1") and _accepts(secrets, "orders", s2)
    secrets.landed("box/a", [("orders", s3)])
    assert secrets.accepted("orders") == [s3]


def test_rotate_records_the_secret_a_deployment_was_sent(tmp_path):
    secrets = WebhookSecrets(tmp_path / "webhook-secrets.json")
    secrets.set("orders", "s1")
    secrets.landed("box/a", [("orders", "s1")])
    s2 = secrets.rotate("orders", ["box/a"])
    secrets.landed("box/a", [("orders", "s1")])  # pushed the stale secret: still held
    s3 = secrets.rotate("orders", ["box/a"])
    assert secrets.accepted("orders") == [s3, "s1"]  # what box/a holds, not s2
    assert not _accepts(secrets, "orders", s2)
    secrets.landed("box/b", [("orders", "never-this-webhooks")])  # a secret it never accepted is not held
    secrets.rotate("orders", ["box/b"])
    assert "never-this-webhooks" not in secrets.accepted("orders")


def test_a_deployment_sent_the_stale_secret_during_the_grace_holds_it_too(tmp_path):
    secrets = WebhookSecrets(tmp_path / "webhook-secrets.json")
    secrets.set("orders", "s1")
    s2 = secrets.rotate("orders", ["box/a"])
    secrets.landed("box/b", [("orders", "s1")])  # deployed meanwhile, its destination not yet updated
    secrets.landed("box/a", [("orders", s2)])
    assert _accepts(secrets, "orders", "s1")  # box/b still posts with it
    secrets.landed("box/b", [("orders", s2)])
    assert secrets.accepted("orders") == [s2]


def test_a_destination_left_out_of_a_write_ends_its_grace(tmp_path):
    secrets = WebhookSecrets(tmp_path / "webhook-secrets.json")
    secrets.set("orders", "s1")
    secrets.set("other", "o1")
    secrets.landed("box/a", [("orders", "s1"), ("other", "o1")])
    secrets.rotate("orders", ["box/a"])
    secrets.rotate("other", ["box/a"])
    secrets.landed("box/a", [("other", "o1")])  # its destinations no longer post to orders
    assert not _accepts(secrets, "orders", "s1") and _accepts(secrets, "other", "o1")
    secrets.rotate("orders", ["box/a"])  # nothing recorded for orders: it holds the current one at most
    assert len(secrets.accepted("orders")) == 2


def test_rotate_ignores_a_recorded_secret_no_longer_accepted(tmp_path):
    secrets = WebhookSecrets(tmp_path / "webhook-secrets.json")
    secrets.set("orders", "s1")
    secrets.landed("box/a", [("orders", "s1")])
    secrets.set("orders", "s2")  # replaced outside a rotation: s1 is no longer this webhook's
    s3 = secrets.rotate("orders", ["box/a"])
    assert secrets.accepted("orders") == [s3, "s2"]


def test_a_write_that_raced_a_rotation_keeps_its_grace(tmp_path):
    secrets = WebhookSecrets(tmp_path / "webhook-secrets.json")
    secrets.set("orders", "s1")
    secrets.landed("box/a", [("orders", "s1")])
    secrets.rotate("orders", ["box/a"])  # while the push carrying s1 was on its way
    secrets.landed("box/a", [("orders", "s1")])
    assert _accepts(secrets, "orders", "s1")


def test_deleting_a_webhook_drops_its_grace(tmp_path):
    secrets = WebhookSecrets(tmp_path / "webhook-secrets.json")
    secrets.set("orders", "s1")
    secrets.rotate("orders", ["box/a"])
    secrets.delete("orders")
    assert secrets.accepted("orders") == []
    secrets.set("orders", "s9")
    assert secrets.accepted("orders") == ["s9"]


async def test_rotated_secret_valid_until_pushed(env):
    hooks = env.state.webhook_secrets
    hooks.set("orders", "old-orders-secret")
    env.state.destinations.put("back", "http://127.0.0.1:7440/hooks/orders", "old-orders-secret")
    await _build(env, _manifest(destinations=["back"]))
    assert (await _deploy(env))["state"] == "deployed"
    _forget(env)
    from app.deployer.proposals import users

    new = hooks.rotate("orders", await users(env.state, webhook="orders"))
    assert _accepts(hooks, "orders", new) and _accepts(hooks, "orders", "old-orders-secret")
    await env.deployer.push("box", "app", keys={}, destinations=True, rotate_hook=False)
    await env.deployer.settle()
    assert _accepts(hooks, "orders", "old-orders-secret")  # the push carried the stale destination secret
    env.state.destinations.put("back", "http://127.0.0.1:7440/hooks/orders", new)
    await env.deployer.push("box", "app", keys={"provider:openai": "sk-new-key-1"}, destinations=False,
                            rotate_hook=False)
    await env.deployer.settle()
    assert _accepts(hooks, "orders", "old-orders-secret")  # a push without destinations sent nothing new
    await env.deployer.push("box", "app", keys={}, destinations=True, rotate_hook=False)
    await env.deployer.settle()
    sent = json.loads(env.host.stdin("settings")[-1])["destinations"]["back"]["secret"]
    assert sent == new
    assert _accepts(hooks, "orders", new) and not _accepts(hooks, "orders", "old-orders-secret")


async def test_a_failed_push_keeps_the_grace(env):
    hooks = env.state.webhook_secrets
    hooks.set("orders", "old-orders-secret")
    env.state.destinations.put("back", "http://127.0.0.1:7440/hooks/orders", "old-orders-secret")
    await _build(env, _manifest(destinations=["back"]))
    await _deploy(env)
    hooks.rotate("orders", ["box/app"])

    async def fail(verb, stdin):
        return {"error": "disk full"}

    env.host.on["settings"] = fail
    env.state.destinations.put("back", "http://127.0.0.1:7440/hooks/orders", hooks.get("orders"))
    await env.deployer.push("box", "app", keys={}, destinations=True, rotate_hook=False)
    await env.deployer.settle()
    assert _accepts(hooks, "orders", "old-orders-secret")


async def test_a_retried_deploy_sending_the_new_secret_ends_the_grace(env):
    hooks = env.state.webhook_secrets
    hooks.set("orders", "old-orders-secret")
    env.state.destinations.put("back", "http://127.0.0.1:7440/hooks/orders", "old-orders-secret")
    await _build(env, _manifest(destinations=["back"]))
    env.host.beat = False
    assert (await _deploy(env))["state"] == "failed"  # its settings went out with the old secret
    new = hooks.rotate("orders", ["box/app"])
    assert _accepts(hooks, "orders", "old-orders-secret")
    env.state.destinations.put("back", "http://127.0.0.1:7440/hooks/orders", new)
    env.host.beat = True
    assert (await _deploy(env))["state"] == "deployed"
    assert not _accepts(hooks, "orders", "old-orders-secret") and _accepts(hooks, "orders", new)


async def test_a_push_racing_a_rotation_keeps_the_grace(env):
    hooks = env.state.webhook_secrets
    hooks.set("orders", "old-orders-secret")
    env.state.destinations.put("back", "http://127.0.0.1:7440/hooks/orders", "old-orders-secret")
    await _build(env, _manifest(destinations=["back"]))
    await _deploy(env)

    async def rotate_meanwhile(verb, stdin):
        hooks.rotate("orders", ["box/app"])  # the owner rotates while the old secret is on its way
        return None

    env.host.on["settings"] = rotate_meanwhile
    await env.deployer.push("box", "app", keys={}, destinations=True, rotate_hook=False)
    await env.deployer.settle()
    assert _accepts(hooks, "orders", "old-orders-secret")


async def test_removing_the_deployment_ends_its_grace(env):
    hooks = env.state.webhook_secrets
    hooks.set("orders", "old-orders-secret")
    env.state.destinations.put("back", "http://127.0.0.1:7440/hooks/orders", "old-orders-secret")
    await _build(env, _manifest(destinations=["back"]))
    await _deploy(env)
    hooks.rotate("orders", ["box/app"])
    await env.deployer.remove("box", "app")
    await env.deployer.settle()
    assert not _accepts(hooks, "orders", "old-orders-secret")


def test_rotate_route_keeps_the_old_secret_for_a_deployment(client):
    old = _hook(client)
    state = client.app.state
    # a deployment whose package posts to the webhook through a destination
    async def seed():
        await state.run_store.package_add(SimpleNamespace(
            slug="app", version=1, revision=1, built_at=1.0, size=1,
            manifest={"slug": "app", "package_version": 1, "destinations": ["back"]}))
        await state.run_store.deploy_server_put({"name": "box", "address": "192.0.2.10", "port": 22,
                                                 "state": "connected", "created_at": 1.0})
        await state.run_store.deployment_put({"server": "box", "slug": "app", "version": 1, "state": "deployed"})

    state.destinations.put("back", "http://127.0.0.1:7440/hooks/orders", old)
    client.portal.call(seed)
    r = client.post("/api/webhooks/orders/rotate")
    assert r.status_code == 200, r.text
    new = r.json()["secret"]
    assert r.json()["held_by"] == ["box/app"]
    saved = client.headers.pop("Authorization")
    try:
        for secret in (old, new):
            raw = b"{}"
            assert client.post("/hooks/orders", content=raw, headers=_signed(secret, raw)).status_code == 202
    finally:
        client.headers["Authorization"] = saved
