"""The shell lock over HTTP (spec Part 3, the lock): unlock, lock, state, clear-lockout, and the gate
on Allow, Connect phone and Rotate from a remote device while the shell is on."""

import logging

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocket

from app.api.identity import Principal
from app.devices import public_id
from app.main import create_app
from app.shell.lock import ShellLock, shell_allowed
from conftest import REMOTE_HEADERS, RemoteClient

PW = "correct horse"


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def wall():
    return Clock(1_000_000.0)


@pytest.fixture
def shell(settings, wall):
    """An app with the shell on, a password set and an injected clock."""
    settings.shell_handoff = True
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        c.app.state.shell_lock = ShellLock(settings.tokens_dir, clock=wall, mono=Clock(100.0))
        c.app.state.shell_lock.set_password(PW)
        yield c


def _remote(client, ua="PhoneBrowser/1.0"):
    devices = client.app.state.devices
    device, _ = devices.seen(None, ua, None, quiet=True)
    devices.allow(device, "Phone")
    return RemoteClient(client, device, headers={"User-Agent": ua})


def _unlock(remote, pw=PW):
    return remote.post("/api/shell/unlock", json={"password": pw})


def test_wrong_password_is_403_and_counts(shell):
    phone = _remote(shell)
    r = _unlock(phone, "wrong password")
    assert r.status_code == 403 and r.json()["detail"] == {"error": "shell_wrong"}
    r = _unlock(phone)
    assert r.status_code == 200 and r.json()["unlock"]


def test_fifth_wrong_locks_out_with_423(shell):
    phone = _remote(shell)
    for _ in range(4):
        assert _unlock(phone, "wrong password").status_code == 403
    r = _unlock(phone, "wrong password")
    assert r.status_code == 423 and r.json()["detail"] == {"error": "shell_locked_out"}
    assert _unlock(phone).status_code == 423


def test_host_limit_across_fresh_devices_then_ages_out(shell, wall):
    for i in range(21):
        assert _unlock(_remote(shell, f"Phone/{i}"), "wrong password").status_code == 403
    late = _remote(shell, "Phone/22")
    r = _unlock(late)
    assert r.status_code == 429 and r.json()["detail"] == {"error": "shell_host_limit"}
    wall.t += 3601
    assert _unlock(late).status_code == 200


def test_no_password_is_409(shell):
    shell.app.state.shell_lock.clear_password()
    r = _unlock(_remote(shell))
    assert r.status_code == 409 and r.json()["detail"] == {"error": "shell_no_password"}


def test_shell_off_is_409(client, allowed_remote):
    r = _unlock(allowed_remote)
    assert r.status_code == 409 and r.json()["detail"] == {"error": "shell_off"}
    assert client.get("/api/shell/state").json()["on"] is False


def test_this_machine_is_allowed_without_unlocking(shell):
    assert shell.get("/api/shell/state").json() == {
        "on": True, "local": True, "unlocked": True, "has_password": True}
    assert shell.post("/api/devices/pair-code", json={"base": "https://box.example.ts.net"}).status_code == 200


def test_remote_state_unlock_and_lock(shell):
    phone = _remote(shell)
    assert phone.get("/api/shell/state").json() == {
        "on": True, "local": False, "unlocked": False, "has_password": True}
    token = _unlock(phone).json()["unlock"]
    hdr = {"X-Shell-Unlock": token}
    assert phone.get("/api/shell/state", headers=hdr).json()["unlocked"] is True
    assert phone.post("/api/shell/lock", headers=hdr).status_code == 204
    assert phone.get("/api/shell/state", headers=hdr).json()["unlocked"] is False


def test_gates_on_allow_pair_code_and_rotate(shell):
    phone = _remote(shell)
    pending, _ = shell.app.state.devices.seen(None, "Other/1.0", None, quiet=True)
    locked = {"error": "shell_locked"}
    r = phone.post(f"/api/devices/{public_id(pending)}/allow", json={"name": "x"})
    assert r.status_code == 403 and r.json()["detail"] == locked
    r = phone.post("/api/devices/pair-code", json={"base": "https://box.example.ts.net"})
    assert r.status_code == 403 and r.json()["detail"] == locked
    r = phone.post("/api/devices/rotate")
    assert r.status_code == 403 and r.json()["detail"] == locked
    assert shell.app.state.devices.get(pending)["status"] == "pending"

    hdr = {"X-Shell-Unlock": _unlock(phone).json()["unlock"]}
    assert phone.post(f"/api/devices/{public_id(pending)}/allow", json={"name": "x"}, headers=hdr).status_code == 200
    assert phone.post("/api/devices/pair-code", json={"base": "https://box.example.ts.net"},
                      headers=hdr).status_code == 200
    # Deny, Rename and Forget only remove access or relabel: never gated.
    assert phone.post(f"/api/devices/{public_id(pending)}/deny").status_code == 200
    assert phone.post("/api/devices/rotate", headers=hdr).status_code == 200


def test_pair_code_from_a_remote_device_needs_the_unlock_when_the_shell_is_on(shell):
    """Task 5's pair-code gate: a locked-out device must not mint pair codes for more tries."""
    phone = _remote(shell)
    for _ in range(5):
        _unlock(phone, "wrong password")
    r = phone.post("/api/devices/pair-code", json={"base": "https://box.example.ts.net"})
    assert r.status_code == 403 and r.json()["detail"] == {"error": "shell_locked"}


def test_gates_stay_open_with_the_shell_off(client, allowed_remote):
    pending, _ = client.app.state.devices.seen(None, "Other/1.0", None, quiet=True)
    assert allowed_remote.post(f"/api/devices/{public_id(pending)}/allow", json={"name": "x"}).status_code == 200
    assert allowed_remote.post("/api/devices/pair-code",
                               json={"base": "https://box.example.ts.net"}).status_code == 200


def test_clear_lockout(shell):
    phone, tablet = _remote(shell), _remote(shell, "Tablet/1.0")
    for _ in range(5):
        _unlock(phone, "wrong password")
    assert _unlock(phone).status_code == 423
    # Locked: a remote device that is not unlocked cannot clear anyone's lockout.
    r = tablet.post(f"/api/devices/{public_id(phone.device)}/clear-lockout")
    assert r.status_code == 403 and r.json()["detail"] == {"error": "shell_locked"}
    # A device cannot clear its own, even when it holds an unlock from before.
    hdr = {"X-Shell-Unlock": _unlock(tablet).json()["unlock"]}
    for _ in range(5):
        _unlock(tablet, "wrong password")
    r = tablet.post(f"/api/devices/{public_id(tablet.device)}/clear-lockout", headers=hdr)
    assert r.status_code == 403
    # Another unlocked device can.
    assert tablet.post(f"/api/devices/{public_id(phone.device)}/clear-lockout", headers=hdr).status_code == 200
    assert _unlock(phone).status_code == 200
    # This machine can clear any.
    assert shell.post(f"/api/devices/{public_id(tablet.device)}/clear-lockout").status_code == 200
    assert _unlock(tablet).status_code == 200


def test_forget_ends_the_unlock(shell):
    phone = _remote(shell)
    token = _unlock(phone).json()["unlock"]
    lock = shell.app.state.shell_lock
    assert lock.check(phone.device, token)
    assert shell.delete(f"/api/devices/{public_id(phone.device)}").status_code == 204
    assert not lock.check(phone.device, token)


def _ws(app, device, query=b"", forwarded=True):
    headers = [(b"x-forwarded-for", b"192.0.2.10")] if forwarded else []
    scope = {"type": "websocket", "app": app, "headers": headers, "query_string": query,
             "client": ("127.0.0.1", 5000), "path": "/ws/x", "scheme": "ws", "server": ("t", 80)}
    return WebSocket(scope, receive=None, send=None)


def test_shell_allowed_reads_the_ws_unlock_query(shell):
    app, lock = shell.app, shell.app.state.shell_lock
    token = lock.unlock("dev-a", PW)
    owner = Principal(kind="owner", via="remote", device="dev-a")
    assert shell_allowed(_ws(app, "dev-a", f"unlock={token}".encode()), owner, lock)
    assert not shell_allowed(_ws(app, "dev-a", b"unlock=nope"), owner, lock)
    assert not shell_allowed(_ws(app, "dev-a"), owner, lock)
    assert not shell_allowed(_ws(app, "dev-a", f"unlock={token}".encode()),
                             Principal(kind="owner", via="remote"), lock)  # no device: no unlock
    assert shell_allowed(_ws(app, None, forwarded=False), Principal(kind="owner"), lock)


def test_startup_warns_when_the_shell_is_on(settings, caplog):
    settings.shell_handoff = True
    with caplog.at_level(logging.WARNING):
        with TestClient(create_app(settings)):
            pass
    lines = [r.getMessage() for r in caplog.records if "Shell handoffs" in r.getMessage()
             or "shell password" in r.getMessage().lower()]
    assert lines[0] == ("Shell handoffs are on: the Operator can hand you commands that run as you. "
                        "Remote devices need the shell password (scripts/shell-password.sh).")
    assert len(lines) == 2  # no password yet: a second line says so


def test_no_warning_when_the_shell_is_off(settings, caplog):
    with caplog.at_level(logging.WARNING):
        with TestClient(create_app(settings)):
            pass
    assert not [r for r in caplog.records if "Shell handoffs" in r.getMessage()]


def test_rotate_ends_the_forgotten_devices_unlocks(shell):
    phone, tablet = _remote(shell), _remote(shell, "Tablet/1.0")
    lock = shell.app.state.shell_lock
    mine, theirs = _unlock(phone).json()["unlock"], _unlock(tablet).json()["unlock"]
    assert phone.post("/api/devices/rotate", headers={"X-Shell-Unlock": mine}).status_code == 200
    assert lock.check(phone.device, mine) and not lock.check(tablet.device, theirs)


def test_without_device_approval_a_remote_cannot_unlock(settings):
    settings.shell_handoff, settings.device_approval = True, False
    with TestClient(create_app(settings)) as c:
        c.app.state.shell_lock.set_password(PW)
        r = _unlock(RemoteClient(c))
        assert r.status_code == 409 and r.json()["detail"] == {"error": "shell_no_device"}


def test_corrupt_counters_have_their_own_detail(shell, settings):
    (settings.tokens_dir / "shell_unlock_failures.json").write_text("{not json")
    r = _unlock(_remote(shell))
    assert r.status_code == 409 and r.json()["detail"] == {"error": "shell_counters_corrupt"}


def test_deny_ends_the_unlock(shell):
    phone = _remote(shell)
    token = _unlock(phone).json()["unlock"]
    lock = shell.app.state.shell_lock
    assert shell.post(f"/api/devices/{public_id(phone.device)}/deny").status_code == 200
    assert not lock.check(phone.device, token)


# Several tabs on one device (final review item 3).

def test_lock_ends_only_the_tab_that_sent_it(shell):
    phone = _remote(shell)
    lock = shell.app.state.shell_lock
    a, b = _unlock(phone).json()["unlock"], _unlock(phone).json()["unlock"]
    assert phone.get("/api/shell/state", headers={"X-Shell-Unlock": a}).json()["unlocked"] is True
    assert phone.get("/api/shell/state", headers={"X-Shell-Unlock": b}).json()["unlocked"] is True
    assert phone.post("/api/shell/lock", headers={"X-Shell-Unlock": a}).status_code == 204
    assert not lock.check(phone.device, a) and lock.check(phone.device, b)


def test_lock_without_a_token_ends_nothing(shell):
    phone = _remote(shell)
    a = _unlock(phone).json()["unlock"]
    r = phone.post("/api/shell/lock")
    assert r.status_code == 204
    assert shell.app.state.shell_lock.check(phone.device, a)


def test_lock_by_beacon_reads_the_query(shell):
    """sendBeacon on pagehide cannot set headers: the token rides in ?unlock=."""
    phone = _remote(shell)
    a, b = _unlock(phone).json()["unlock"], _unlock(phone).json()["unlock"]
    assert phone.post(f"/api/shell/lock?unlock={a}").status_code == 204
    lock = shell.app.state.shell_lock
    assert not lock.check(phone.device, a) and lock.check(phone.device, b)


def test_forget_ends_every_tab_of_the_device(shell):
    phone = _remote(shell)
    lock = shell.app.state.shell_lock
    a, b = _unlock(phone).json()["unlock"], _unlock(phone).json()["unlock"]
    assert shell.delete(f"/api/devices/{public_id(phone.device)}").status_code == 204
    assert not lock.check(phone.device, a) and not lock.check(phone.device, b)
