"""The OpenCode Operator through the API: a server and a pane per Start, resume, stop as its OS user.

The fake in tests/operator/fake_opencode.py stands in for `opencode`; no real agent runs."""

import asyncio
import contextlib
import json
import os
import re
import signal
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.operator.launcher import Launcher
from app.operator.service import OperatorService
from conftest import OperatorClient
from op_user import as_operator_user

HERE = Path(__file__).resolve().parent
FAKE_OPENCODE = HERE.parent / "operator" / "fake_opencode.py"
FAKE_CLAUDE = (
    "import sys\nprint('argv:' + ' '.join(sys.argv[1:]), flush=True)\n"
    "for line in sys.stdin: sys.stdout.write('echo:' + line); sys.stdout.flush()"
)
MODEL = "openai/gpt-5.4-mini"
S9 = "5e1f0c2a-9b7d-4c3e-8a10-0123456789ab"


@pytest.fixture
def fake_log(tmp_path, monkeypatch):
    log = tmp_path / "opencode.log"
    monkeypatch.setenv("FAKE_OPENCODE_LOG", str(log))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)  # only .env may supply it
    return log


def _plain_settings(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OPENAI_API_KEY=sk-test\n")
    return Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=env,
        tokens_dir=tmp_path / "tokens", tickets_dir=tmp_path / "tickets",
        operator_hosts=["127.0.0.1", "::1", "testclient"],
        claude_sessions_dir=tmp_path / "sessions",
        opencode_poll_s=0.05, opencode_wake_retry_s=0.2,
    )


@pytest.fixture(autouse=True)
def read_often(monkeypatch):
    """Messages are set behind the adapter's back here, so an idle session is read at every poll."""
    monkeypatch.setattr("app.operator.agents.opencode.IDLE_READ_S", 0.0)
    monkeypatch.setattr("app.operator.agents.opencode.UNREADABLE_RETRY_S", 0.0)


def make_settings(tmp_path, monkeypatch):
    return as_operator_user(_plain_settings(tmp_path), tmp_path, monkeypatch,
                            claude=FAKE_CLAUDE, opencode=FAKE_OPENCODE)


@pytest.fixture
def settings(tmp_path, fake_log, monkeypatch):
    return make_settings(tmp_path, monkeypatch)


def _app(settings, cap=None):
    c = TestClient(create_app(settings))
    c.__enter__()
    c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
    r = c.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": MODEL, "cap_usd": cap})
    assert r.status_code == 200, r.text
    return c


@pytest.fixture
def client(settings):
    c = _app(settings)
    yield c
    c.__exit__(None, None, None)


@pytest.fixture
def client_no_key(settings):
    settings.env_file.write_text("OTHER=1\n")
    c = _app(settings)
    yield c
    c.__exit__(None, None, None)


class RecordingLauncher(Launcher):
    def __init__(self):
        self.specs = []

    def spawn(self, spec):
        self.specs.append(spec)
        return super().spawn(spec)


@pytest.fixture
def captured_spawns(client):
    rec = RecordingLauncher()
    client.app.state.operator.launcher = rec  # the agent factory passes the service's launcher
    return rec.specs


def _status(c):
    r = c.get("/api/workflows/wf/operator")
    assert r.status_code == 200, r.text
    return r.json()


def _start(c):
    r = c.post("/api/workflows/wf/operator/start")
    assert r.status_code == 202, r.text
    return r.json()


def _wait(pred, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := pred():
            return value
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def first_env_line(log: Path) -> dict:
    for line in log.read_text().splitlines():
        entry = json.loads(line)
        if "env" in entry:
            return entry["env"]
    raise AssertionError("the fake server logged no env")


def pid_alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


def _cmdline(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return ""


def started_by_this_test(log: Path) -> list[int]:
    """Live processes whose env carries this test's fake log: its fake servers, panes and sudos."""
    mark = f"FAKE_OPENCODE_LOG={log}".encode()
    found = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit() or int(d.name) == os.getpid():
            continue
        try:
            if mark in (d / "environ").read_bytes().split(b"\0") and pid_alive(int(d.name)):
                found.append(int(d.name))
        except OSError:
            continue
    return found


def test_opencode_start_runs_server_and_pane(client, fake_log, settings):
    body = _start(client)
    assert body["agent"] == "opencode" and body["session_id"].startswith("ses_")
    st = _status(client)
    assert st["agent"] == "opencode" and st["session_id"].startswith("ses_")
    env = first_env_line(fake_log)
    assert env["API_KEY_NAMES"] == [] and "sk-test" not in fake_log.read_text()
    assert "sk-test" not in env["OPENCODE_CONFIG_CONTENT"]
    cfg = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    harness = cfg["mcp"]["servers"]["harness"]["environment"]
    assert harness["HARNESS_AGENT"] == "opencode" and harness["HARNESS_SLUG"] == "wf"
    assert {k for k in harness if k.startswith("HARNESS_")} == {
        "HARNESS_API", "HARNESS_OPERATOR_TOKEN", "HARNESS_SLUG", "HARNESS_AGENT"}
    oc = settings.operator_dir / "wf" / "opencode"
    assert env["XDG_DATA_HOME"] == str(oc / "data")
    assert (oc / "server.log").stat().st_mode & 0o777 == 0o640
    # The operator user's group gets in through the setgid dirs; nobody else does.
    assert all((oc / d).stat().st_mode & 0o7777 == 0o2770 for d in ("", "config", "data", "state", "cache"))
    prompt = settings.operator_dir / "wf" / "operator-prompt.md"
    assert 'load the "operator" skill' in prompt.read_text() and prompt.stat().st_mode & 0o777 == 0o640
    assert cfg["instructions"] == [str(prompt)]
    mem = settings.operator_dir / "wf" / "memory"
    assert mem.is_dir() and mem.stat().st_mode & 0o7777 == 0o2770
    assert f"live in {mem}:" in prompt.read_text()
    assert b"fake-opencode tui " + body["session_id"].encode() in _wait(
        lambda: client.app.state.operator.scrollback("wf"))
    live = client.app.state.operator.session_for("wf")
    # The OS user's processes below each sudo; the pane's sudo forks its child a moment after the spawn.
    server, pane = _wait(lambda: len(pids := live.agent.kill_pids(live.launched, None)) == 2 and pids)
    assert all(pid_alive(p) for p in (server, pane))
    client.post("/api/workflows/wf/operator/stop")
    assert _status(client)["state"] == "stopped"
    _wait(lambda: not pid_alive(server) and not pid_alive(pane), timeout=3)
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=3)


def test_a_start_failing_after_launch_leaves_nothing_running(client, fake_log, settings, monkeypatch):
    store = client.app.state.run_store

    async def broken(*a, **kw):
        raise RuntimeError("the session row could not be written")

    # The row is made when the server spawns; the pane's pid is written after the launch.
    monkeypatch.setattr(store, "operator_session_set_pid", broken)
    r = client.post("/api/workflows/wf/operator/start")
    assert r.status_code == 409 and "could not be written" in r.text
    assert first_env_line(fake_log)  # the server did start
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=3)
    assert _status(client)["state"] == "stopped"
    assert not (settings.tokens_dir / "operators" / "wf").exists()


def test_opencode_pane_argv_has_no_key(client, captured_spawns, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-the-shell")  # the backend's own env never passes one on
    _start(client)
    pane = captured_spawns[-1]
    assert pane.argv[pane.argv.index("--server") + 1].startswith("http://127.0.0.1:")
    assert pane.argv[pane.argv.index("--session") + 1].startswith("ses_")
    assert all("sk-" not in a for a in pane.argv) and "OPENAI_API_KEY" not in pane.env
    assert "OPENCODE_CONFIG_CONTENT" not in pane.env and pane.env["OPENCODE_PASSWORD"]
    assert not any(k.startswith("HARNESS_") for k in pane.env)
    client.post("/api/workflows/wf/operator/stop")


def test_start_refused_without_provider_key(client_no_key):
    r = client_no_key.post("/api/workflows/wf/operator/start")
    assert r.status_code == 409 and "add a key for openai in Settings → Models" in r.text
    assert _status(client_no_key)["state"] == "stopped"


def test_start_refused_for_unknown_provider(client):
    client.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": "nope/x"})
    r = client.post("/api/workflows/wf/operator/start")
    assert r.status_code == 409 and "nope is not in config/models.yaml" in r.text


def test_start_refused_without_a_model(client, fake_log):
    client.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": ""})
    r = client.post("/api/workflows/wf/operator/start")
    assert r.status_code == 409 and "choose a model for OpenCode (provider/model)" in r.text
    assert _status(client)["state"] == "stopped"
    assert not fake_log.exists()  # no server was started


def test_an_opencode_that_cannot_be_spawned_is_a_409(settings, tmp_path, fake_log):
    s = settings.model_copy(update={"operator_sudo": [str(tmp_path / "no-such-sudo")]})
    c = _app(s)
    try:
        r = c.post("/api/workflows/wf/operator/start")
        assert r.status_code == 409, r.text
        assert "opencode not found: install @opencode/cli@2.3.0 as the Operator's OS user" in r.text
        assert _status(c)["state"] == "stopped"
        assert started_by_this_test(fake_log) == []
    finally:
        c.__exit__(None, None, None)


def test_status_names_the_configured_os_user_while_stopped(settings, client):
    st = _status(client)
    assert st["state"] == "stopped" and st["os_user"] is None
    assert st["runs_as"] == "harness-operator"  # the 2b key warning shows before any Start
    c = _app(settings.model_copy(update={"operator_os_user": None}))
    try:
        assert _status(c)["runs_as"] is None
    finally:
        c.__exit__(None, None, None)


def test_status_reports_the_running_agent_and_model(client):
    _start(client)
    # The stored settings change under a live session (only the route refuses this).
    client.portal.call(client.app.state.run_store.set_operator_agent, "wf", "claude_code", "", "owner")
    st = _status(client)
    assert st["agent"] == "opencode" and st["model"] == MODEL and st["has_menus"] is False
    client.post("/api/workflows/wf/operator/stop")
    st = _status(client)
    assert st["agent"] == "claude_code" and st["model"] == ""


def test_agent_change_waits_for_a_start_in_progress(client, monkeypatch):
    import threading

    store = client.app.state.run_store
    real = store.operator_session_start

    async def slow(*a, **kw):  # the agent has launched; Start still holds the lock
        await asyncio.sleep(1.0)
        return await real(*a, **kw)

    monkeypatch.setattr(store, "operator_session_start", slow)
    started = threading.Thread(target=lambda: client.post("/api/workflows/wf/operator/start"))
    started.start()
    try:
        _wait(lambda: client.app.state.operator.lock("wf").locked(), timeout=5)
        r = client.put("/api/workflows/wf/operator/agent", json={"agent": "claude_code", "model": ""})
        assert r.status_code == 409 and "stop the Operator first" in r.text
        assert _status(client)["agent"] == "opencode"
    finally:
        started.join(10)
        client.post("/api/workflows/wf/operator/stop")
    assert client.portal.call(store.get_workflow_settings, "wf")["operator_agent"] == "opencode"


NEVER_SERVES = "import os, sys, time\nopen(os.environ['FAKE_NEVER_PID'], 'w').write(str(os.getpid()))\ntime.sleep(60)\n"


def test_a_server_that_never_gets_healthy_is_stopped_and_refused(settings, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_NEVER_PID", str(tmp_path / "never.pid"))
    never = tmp_path / "never_serves.py"
    never.write_text(NEVER_SERVES)
    s = as_operator_user(settings, tmp_path, monkeypatch, opencode=never)
    s = s.model_copy(update={"opencode_start_timeout_s": 1.0})
    c = _app(s)
    try:
        r = c.post("/api/workflows/wf/operator/start")
        assert r.status_code == 409 and "OpenCode server did not start" in r.text
        assert _status(c)["state"] == "stopped"
        assert not pid_alive(int((tmp_path / "never.pid").read_text()))
    finally:
        c.__exit__(None, None, None)


def test_opencode_resumes_after_stop(client, captured_spawns, settings):
    _start(client)
    sid = _status(client)["session_id"]
    client.post("/api/workflows/wf/operator/stop")
    _start(client)
    assert _status(client)["session_id"] == sid
    pane = captured_spawns[-1]
    assert pane.argv[pane.argv.index("--session") + 1] == sid
    client.post("/api/workflows/wf/operator/stop")
    # Its data gone (the dir deleted), the recorded id is unknown to the server: a fresh session.
    (settings.operator_dir / "wf" / "opencode" / "data" / "fake-opencode-sessions.json").unlink()
    _start(client)
    fresh = _status(client)["session_id"]
    assert fresh.startswith("ses_") and fresh != sid
    client.post("/api/workflows/wf/operator/stop")


def _claude_argv(c):
    out = _wait(lambda: (b := c.app.state.operator.scrollback("wf")) and b"argv:" in b and b)
    return out.split(b"argv:", 1)[1].split(b"\r\n", 1)[0].decode().split(" ")


def start_claude_with_reported_session(c):
    c.put("/api/workflows/wf/operator/agent", json={"agent": "claude_code", "model": ""})
    _start(c)
    _claude_argv(c)
    with OperatorClient(c, "wf").websocket_connect("/ws/operator/wf/channel") as ws:
        ws.send_text(json.dumps({"type": "session", "pid": 1, "session_id": S9, "status": "idle",
                                 "resumable": True}))
        _wait(lambda: _status(c)["session_id"] == S9)
    return S9


def start_claude_capture_argv(c):
    _start(c)
    return _claude_argv(c)


def _model_switches(fake_log, sid):
    out = []
    for line in fake_log.read_text().splitlines():
        e = json.loads(line)
        if e.get("path") == f"/api/session/{sid}/model" and e.get("method") == "POST":
            out.append((e["body"], e["status"]))
    return out


def test_resumed_session_switches_to_the_chosen_model(client, fake_log, settings):
    # OpenCode keeps the model a session last used: a session resumed after the owner changed the
    # model would go on asking for the old one, which enabled_providers now makes unavailable.
    settings.env_file.write_text("OPENAI_API_KEY=sk-test\nDEEPINFRA_API_KEY=di-test\n")
    _start(client)
    sid = _status(client)["session_id"]
    assert _model_switches(fake_log, sid) == [({"model": {"providerID": "openai", "id": "gpt-5.4-mini"}}, 204)]
    client.post("/api/workflows/wf/operator/stop")
    r = client.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": "deepinfra/nvidia/x", "cap_usd": None})
    assert r.status_code == 200, r.text
    _start(client)
    assert _status(client)["session_id"] == sid
    assert _model_switches(fake_log, sid)[-1] == ({"model": {"providerID": "deepinfra", "id": "nvidia/x"}}, 204)
    client.post("/api/workflows/wf/operator/stop")


def test_switch_back_resumes_each_agents_own_session(client):
    claude_sid = start_claude_with_reported_session(client)
    client.post("/api/workflows/wf/operator/stop")
    client.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": MODEL, "cap_usd": None})
    _start(client)
    oc_sid = _status(client)["session_id"]
    assert oc_sid.startswith("ses_") and oc_sid != claude_sid
    client.post("/api/workflows/wf/operator/stop")
    client.put("/api/workflows/wf/operator/agent", json={"agent": "claude_code", "model": ""})
    argv = start_claude_capture_argv(client)
    assert argv[argv.index("--resume") + 1] == claude_sid
    client.post("/api/workflows/wf/operator/stop")


@pytest.fixture(params=[False, True], ids=["sudo", "sudo-rs-monitor"])
def client_2b_stubborn(request, settings, tmp_path, monkeypatch):
    from app.operator.agents import server_proc

    monkeypatch.setattr(server_proc, "STOP_GRACE_S", 0.5)
    monkeypatch.setenv("FAKE_OPENCODE_STUBBORN", "1")
    if request.param:  # a root pty monitor between sudo and the command, as sudo-rs runs it
        monkeypatch.setenv("FAKE_SUDO_MONITOR", "1")
    s = settings  # already the harness-operator's, through the fake sudo
    c = _app(s)
    pids: list[int] = []
    c.seen_pids = pids
    yield c
    c.__exit__(None, None, None)
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def opencode_pids(c):
    s = c.app.state.operator.session_for("wf")
    # The pane's sudo forks its child a moment after the spawn.
    real = _wait(lambda: len(pids := s.agent.kill_pids(s.launched, None)) == 2 and pids)
    for pid in real:  # opencode itself, never a sudo process or its monitor
        assert "opencode" in _cmdline(pid) and "fake_sudo" not in _cmdline(pid)
    sudo = [s.launched.proc.pid, s.launched.state.server.pid]
    c.seen_pids.extend(real + sudo)
    return real, sudo


def test_opencode_stop_kills_both_under_fake_sudo(client_2b_stubborn, fake_log, tmp_path):
    c = client_2b_stubborn
    _start(c)
    real, sudo = opencode_pids(c)
    assert not set(real) & set(sudo)  # the children, not the sudo processes
    assert all(pid_alive(p) for p in real)
    env = first_env_line(fake_log)  # what crossed the sudo env reset
    assert env["API_KEY_NAMES"] == [] and env["OPENCODE_CONFIG_CONTENT"]
    assert (tmp_path / "opfiles" / "wf" / "opencode" / "server.log").stat().st_mode & 0o777 == 0o640
    started = time.monotonic()
    assert c.post("/api/workflows/wf/operator/stop").status_code == 202
    assert time.monotonic() - started < 5.0
    _wait(lambda: not any(pid_alive(p) for p in real + sudo), timeout=3)
    assert _status(c)["state"] == "stopped"
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=3)  # the monitors too


# --- Pushed wakes, status, replies and stray permission requests ----------------------------


@pytest.fixture
def slow_turns(monkeypatch):
    monkeypatch.setenv("FAKE_OPENCODE_TURN_S", "3")


@pytest.fixture
def client_down_2s(settings, monkeypatch):
    monkeypatch.setenv("FAKE_OPENCODE_DOWN_FOR_S", "2")  # /synthetic answers 503 for its first 2 s
    c = _app(settings)
    yield c
    c.__exit__(None, None, None)


def _enqueue(c, slug, port, value):
    return c.portal.call(c.app.state.wake.enqueue, slug, "r-1", port, None, value, "edit")


@pytest.fixture
def enqueue_wake(request):
    """enqueue_wake(slug, port=, value=) on whichever client fixture the test uses."""
    c = request.getfixturevalue("client_down_2s" if "client_down_2s" in request.fixturenames else "client")
    return lambda slug, port, value: _enqueue(c, slug, port, value)


def wake_delivered(c, wid):
    row = c.portal.call(c.app.state.run_store.wake_get, wid)
    return row is not None and row["delivered"] is not None


def _requests(log: Path, path_end: str, status: int | None = None) -> list[dict]:
    out = []
    for line in log.read_text().splitlines() if log.exists() else []:
        entry = json.loads(line)
        if entry.get("path", "").endswith(path_end) and (status is None or entry.get("status") == status):
            out.append(entry)
    return out


def wait_for_requests(log, path_end, n, status=None, timeout=8.0):
    return _wait(lambda: len(r := _requests(log, path_end, status)) >= n and r, timeout)


def wait_for_request(log, path_end, status=None, timeout=8.0):
    return wait_for_requests(log, path_end, 1, status, timeout)[0]


def wait_state(c, state, timeout=8.0):
    return _wait(lambda: _status(c)["state"] == state, timeout)


def wait_replies(c, n, timeout=8.0):
    def got():
        r = c.get("/api/workflows/wf/operator/replies")
        assert r.status_code == 200, r.text
        return len(r.json()) >= n and r.json()
    return _wait(got, timeout)


def _fake_http(c):
    """A client straight to this session's fake server, as the pane would talk to it."""
    st = c.app.state.operator.session_for("wf").launched.state
    return httpx.Client(base_url=st.client._http.base_url, auth=("opencode", st.password), timeout=5)


@pytest.fixture
def fake_prompt_direct(client):
    def send(text):
        sid = _status(client)["session_id"]
        with _fake_http(client) as h:
            assert h.post(f"/api/session/{sid}/prompt", json={"text": text}).status_code == 200
    return send


@pytest.fixture
def fake_add_permission(client):
    def add():
        sid = _status(client)["session_id"]
        with _fake_http(client) as h:
            r = h.post("/test/permission", json={"session": sid})
            assert r.status_code == 200, r.text
            return r.json()["data"]["id"]
    return add


TICKET = {"id": 26, "event": "live", "pr_title": "x", "commit": "abc"}


def test_wake_pushed_as_synthetic_and_marked_delivered(client, fake_log, enqueue_wake):
    _start(client)
    wid = enqueue_wake("wf", port="ticket", value=TICKET)
    req = wait_for_request(fake_log, "/synthetic")
    assert req["body"]["delivery"] == "queue" and req["body"]["metadata"]["wake_id"] == str(wid)
    assert req["body"]["metadata"]["port"] == "ticket"
    assert req["body"]["description"].startswith("harness wake: Ticket 26 is live")
    assert req["body"]["text"].startswith("[harness wake] Ticket 26 is live")
    _wait(lambda: wake_delivered(client, wid))
    client.post("/api/workflows/wf/operator/stop")


def test_open_wakes_replayed_on_start(client, fake_log, enqueue_wake):
    wid = enqueue_wake("wf", port="ticket", value={"id": 1, "event": "live", "pr_title": "x", "commit": "c"})
    _start(client)
    req = wait_for_request(fake_log, "/synthetic")
    assert req["body"]["metadata"]["wake_id"] == str(wid)
    assert req["body"]["text"].startswith("[harness wake] ")
    client.post("/api/workflows/wf/operator/stop")


def test_wake_while_busy_is_steered(slow_turns, client, fake_log, enqueue_wake):
    _start(client)
    enqueue_wake("wf", port="ticket", value={"id": 1, "event": "live", "pr_title": "x", "commit": "c"})
    wait_state(client, "busy")
    enqueue_wake("wf", port="ticket", value={"id": 2, "event": "live", "pr_title": "y", "commit": "d"})
    reqs = wait_for_requests(fake_log, "/synthetic", 2)
    assert [r["body"]["delivery"] for r in reqs] == ["queue", "steer"]
    client.post("/api/workflows/wf/operator/stop")


def test_push_retries_until_server_accepts(client_down_2s, fake_log, enqueue_wake):
    c = client_down_2s
    _start(c)
    wid = enqueue_wake("wf", port="ticket", value={"id": 3, "event": "live", "pr_title": "x", "commit": "c"})
    first = enqueue_wake("wf", port="ticket", value={"id": 4, "event": "live", "pr_title": "y", "commit": "d"})
    time.sleep(0.8)  # well inside the 2 s the server is down; several 0.2 s retries
    assert not wake_delivered(c, wid)
    assert len(_requests(fake_log, "/synthetic", 503)) >= 2  # retried, and only the first wake
    assert {r["body"]["metadata"]["wake_id"] for r in _requests(fake_log, "/synthetic")} == {str(wid)}
    ok = wait_for_requests(fake_log, "/synthetic", 2, status=200, timeout=8)
    assert [r["body"]["metadata"]["wake_id"] for r in ok] == [str(wid), str(first)]  # in order
    _wait(lambda: wake_delivered(c, wid) and wake_delivered(c, first))
    c.post("/api/workflows/wf/operator/stop")


def test_reply_recorded_with_wake_cause(client, enqueue_wake):
    _start(client)
    enqueue_wake("wf", port="ticket", value=TICKET)
    replies = wait_replies(client, 1)
    assert replies[0]["text"].startswith("reply to: [harness wake] ")
    assert "ticket_live" in replies[0]["causes"]
    client.post("/api/workflows/wf/operator/stop")


def test_reply_without_wake_has_owner_cause(client, fake_prompt_direct):
    _start(client)
    wait_state(client, "idle")
    fake_prompt_direct("hello")  # as if typed in the pane
    replies = wait_replies(client, 1)
    assert replies[0]["text"] == "reply to: hello" and replies[0]["causes"] == ["owner"]
    time.sleep(0.3)  # several more polls: the same message is not recorded again
    assert len(wait_replies(client, 1)) == 1
    client.post("/api/workflows/wf/operator/stop")


def test_stray_permission_request_rejected(client, fake_log, fake_add_permission):
    _start(client)
    rid = fake_add_permission()
    req = wait_for_request(fake_log, f"/permission/{rid}/reply")
    assert req["body"] == {"decision": "reject"}
    client.post("/api/workflows/wf/operator/stop")


def test_status_starting_then_idle(client):
    assert _start(client)["state"] in ("starting", "idle")
    wait_state(client, "idle")
    client.post("/api/workflows/wf/operator/stop")


def test_status_disconnected_when_server_gone(client):
    _start(client)
    wait_state(client, "idle")
    live = client.app.state.operator.session_for("wf")
    server = live.agent.kill_pids(live.launched, None)[0]  # opencode itself, not the sudo around it
    os.kill(server, signal.SIGKILL)
    wait_state(client, "disconnected")
    client.post("/api/workflows/wf/operator/stop")


def test_push_survives_a_failed_replay(client, fake_log, enqueue_wake, monkeypatch):
    wake = client.app.state.wake
    real, calls = wake.replay, []

    async def flaky(slug):
        calls.append(slug)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        return await real(slug)

    monkeypatch.setattr(wake, "replay", flaky)
    wid = enqueue_wake("wf", port="ticket", value=TICKET)  # open before Start: only a replay sends it
    _start(client)
    _wait(lambda: wake_delivered(client, wid))
    assert len(calls) >= 2
    assert [r["body"]["metadata"]["wake_id"] for r in _requests(fake_log, "/synthetic")] == [str(wid)]
    client.post("/api/workflows/wf/operator/stop")


def test_wake_held_during_stop(client, fake_log):
    _start(client)
    wait_state(client, "idle")
    proc = client.app.state.operator.session_for("wf").proc
    real, woken = proc.terminate, []

    async def slow_terminate(*a, **kw):  # a wake arrives while the pane is being stopped
        woken.append(await client.app.state.wake.enqueue(
            "wf", "r-1", "ticket", None, TICKET, "edit"))
        await asyncio.sleep(0.6)  # several retry and poll intervals
        return await real(*a, **kw)

    proc.terminate = slow_terminate
    assert client.post("/api/workflows/wf/operator/stop").status_code == 202
    [wid] = woken
    assert not wake_delivered(client, wid)
    assert _requests(fake_log, "/synthetic") == []
    assert [r["id"] for r in client.portal.call(client.app.state.run_store.wakes_open, "wf")] == [wid]


def test_a_session_gone_from_its_server_shows_disconnected_and_keeps_the_wake(client, fake_log, enqueue_wake, caplog):
    _start(client)
    wait_state(client, "idle")
    sid = _status(client)["session_id"]
    with _fake_http(client) as h:
        assert h.delete(f"/api/session/{sid}").status_code == 204
    wid = enqueue_wake("wf", port="ticket", value=TICKET)
    wait_for_request(fake_log, "/synthetic", status=404)
    wait_state(client, "disconnected")
    for _ in range(10):  # several polls and push retries: it stays disconnected
        assert _status(client)["state"] == "disconnected"
        time.sleep(0.05)
    assert not wake_delivered(client, wid)
    assert [r["id"] for r in client.portal.call(client.app.state.run_store.wakes_open, "wf")] == [wid]
    gone = [r for r in caplog.records if r.levelname == "WARNING" and "gone" in r.getMessage()]
    assert len(gone) == 1, [r.getMessage() for r in caplog.records]
    client.post("/api/workflows/wf/operator/stop")


# --- A backend that died without stopping its OpenCode server (kill -9) -----------------------
# The server's pid and start are recorded in the backend's database (the owner's alone), never in
# a file under the operator dir, which harness-operator can write in 2b.


def _crash(c):
    """As a kill -9 of the backend leaves it: the session forgotten, its processes running."""
    svc = c.app.state.operator
    s = svc.session_for("wf")
    s.launched.state.closed = True  # nothing will stop its server now
    s.launched.state.poll.cancel()
    s.launched.state.reader.cancel()
    if s.pusher is not None:
        s.pusher.cancel()
    svc._sessions.pop("wf")
    return s


def _reboot(c, settings=None):
    """A new backend's service over the same database and files, at boot."""
    svc = c.app.state.operator
    new = OperatorService(settings or svc.settings, c.app.state.tokens, c.app.state.run_store, Launcher())
    c.portal.call(new.clear_leftovers)


def _start_time(pid: int) -> int:
    return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])


def _row(c, row_id):
    async def get():
        async with c.app.state.run_store.db.execute("SELECT * FROM operator_sessions WHERE id = ?", (row_id,)) as cur:
            return dict(await cur.fetchone())
    return c.portal.call(get)


def _record(c, pid, start, os_user="harness-operator"):
    """A session row naming a server, as a backend that died would have left it."""
    store = c.app.state.run_store
    row_id = c.portal.call(store.operator_session_start, "wf", 1, "edit", "owner", os_user, "opencode")
    c.portal.call(store.operator_session_set_server, row_id, pid, start)
    return row_id


def _sleeper(new_session: bool):
    import subprocess

    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=new_session)


def test_a_stale_record_kills_nothing(client):
    other = _sleeper(True)
    try:
        reused = _record(client, other.pid, _start_time(other.pid) + 1)  # the pid reused since
        dead = _record(client, 2 ** 22 + 1, 1)
        _reboot(client)
        time.sleep(0.3)
        assert other.poll() is None
        assert _row(client, reused)["server_pid"] is None and _row(client, dead)["server_pid"] is None
    finally:
        other.kill()
        other.wait()


def test_a_record_naming_a_process_that_is_not_our_server_kills_nothing(client):
    plain, leader = _sleeper(False), _sleeper(True)
    try:
        # Neither is a sudo: one a plain child, one leading its own session.
        _record(client, plain.pid, _start_time(plain.pid))
        _record(client, leader.pid, _start_time(leader.pid))
        _reboot(client)
        time.sleep(0.3)
        assert plain.poll() is None and leader.poll() is None
    finally:
        for p in (plain, leader):
            p.kill()
            p.wait()


def test_a_planted_pid_file_in_2b_is_never_read(client, tmp_path):
    # In 2b the work dirs are 2775 on the owner's machine: harness-operator can write this file.
    work = tmp_path / "opfiles" / "wf"
    work.mkdir(parents=True)
    work.chmod(0o2775)
    leader = subprocess_setsid_sleep()
    try:
        for name in ("opencode-server.pid", "opencode/server.pid"):
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(json.dumps({"pid": leader.pid, "start": _start_time(leader.pid), "os_user": None}))
        _reboot(client)
        time.sleep(0.3)
        assert leader.poll() is None
    finally:
        leader.kill()
        leader.wait()


def subprocess_setsid_sleep():
    import shutil
    import subprocess

    setsid = shutil.which("setsid")
    if setsid:
        return subprocess.Popen([setsid, sys.executable, "-c", "import time; time.sleep(30)"])
    return _sleeper(True)


def test_a_2b_server_left_by_a_crash_is_killed_at_boot(client_2b_stubborn, tmp_path):
    c = client_2b_stubborn
    _start(c)
    real, sudo = opencode_pids(c)
    live = c.app.state.operator.session_for("wf")
    assert _row(c, live.row_id)["server_pid"] == live.launched.state.server.pid
    _crash(c)
    server_real = real[0]  # kill_pids lists the server's first, then the pane's
    _reboot(c)  # the stubborn fake ignores SIGTERM: the SIGKILL through the sudo rule ends it
    _wait(lambda: not pid_alive(server_real) and not pid_alive(live.launched.state.server.pid), timeout=5)
    assert _row(c, live.row_id)["server_pid"] is None


def test_symlinks_planted_in_the_shared_dir_are_not_followed(client, settings, tmp_path):
    oc = settings.operator_dir / "wf" / "opencode"
    oc.mkdir(parents=True)
    owner_file, owner_dir = tmp_path / "owner-file", tmp_path / "owner-dir"
    owner_file.write_text("the owner's\n")
    owner_file.chmod(0o644)
    owner_dir.mkdir(mode=0o755)
    owner_dir.chmod(0o755)
    (oc / "server.log").symlink_to(owner_file)
    (oc / "config").symlink_to(owner_dir, target_is_directory=True)
    _start(client)
    try:
        assert owner_file.read_text() == "the owner's\n" and owner_file.stat().st_mode & 0o777 == 0o644
        assert owner_dir.stat().st_mode & 0o7777 == 0o755
        assert not (oc / "server.log").is_symlink() and not (oc / "config").is_symlink()
    finally:
        client.post("/api/workflows/wf/operator/stop")


def test_the_record_stays_when_the_leftover_survives_its_sigkill(client, monkeypatch):
    from app.operator.agents import server_proc

    leader = _sleeper(True)
    sent = _looks_like_our_2b_server(monkeypatch)

    async def never_gone(*a):
        return False

    monkeypatch.setattr(server_proc, "_gone", never_gone)
    try:
        row_id = _record(client, leader.pid, _start_time(leader.pid))
        _reboot(client)
        assert [sig for _, _, sig in sent] == ["TERM", "KILL"]
        assert _row(client, row_id)["server_pid"] == leader.pid  # the next boot tries again
    finally:
        leader.kill()
        leader.wait()


def _looks_like_our_2b_server(monkeypatch):
    """Every process passes the 2b leftover check; the signals sent through the sudo rule are
    recorded, never sent."""
    from app.operator.agents import server_proc

    monkeypatch.setattr(server_proc, "_comm", lambda pid: "sudo")
    monkeypatch.setattr(server_proc, "_pid_uids", lambda pid: (os.getuid(), 0))
    monkeypatch.setattr(server_proc, "user_pids", lambda pid, user: [pid])
    monkeypatch.setattr(server_proc, "STOP_GRACE_S", 0.1)
    monkeypatch.setattr(server_proc, "KILL_WAIT_S", 0.1)
    sent = []

    async def record(settings, user, pid, sig="KILL"):
        sent.append((user, pid, sig))

    monkeypatch.setattr(server_proc.files, "sudo_kill", record)
    return sent


@pytest.mark.parametrize("with_2b", [True, False], ids=["2b", "no-2b"])
def test_boot_cleanup_ignores_a_2a_row(client, monkeypatch, with_2b, caplog):
    """A row an Operator running as the owner left (os_user NULL): its pid is never signalled,
    whatever the settings, and its record is cleared."""
    sent = _looks_like_our_2b_server(monkeypatch)
    leader = _sleeper(True)  # our own uid, leading its own session: what a 2a server looked like
    s = client.app.state.operator.settings
    if not with_2b:
        s = s.model_copy(update={"operator_os_user": None})
    try:
        _record(client, leader.pid, _start_time(leader.pid), os_user=None)
        with caplog.at_level("WARNING", logger="app.operator.service"):
            _reboot(client, s)
        assert any(str(leader.pid) in r.getMessage() and "not signalled" in r.getMessage()
                   for r in caplog.records)  # the owner is told which server to stop by hand
        time.sleep(0.3)
        os.kill(leader.pid, 0)  # the pid still alive
        assert leader.poll() is None and sent == []
        assert client.portal.call(client.app.state.run_store.operator_sessions_with_server) == []  # the record cleared
    finally:
        leader.kill()
        leader.wait()


def test_a_2b_row_at_a_boot_without_2b_is_kept_for_a_later_boot(client, monkeypatch):
    """Without operator_os_user the sudo rule cannot be used: nothing is signalled, and the
    record stays for a boot with setup 2b."""
    sent = _looks_like_our_2b_server(monkeypatch)
    leader = _sleeper(True)
    try:
        row_id = _record(client, leader.pid, _start_time(leader.pid))
        _reboot(client, client.app.state.operator.settings.model_copy(update={"operator_os_user": None}))
        assert leader.poll() is None and sent == []
        assert _row(client, row_id)["server_pid"] == leader.pid
        _reboot(client)
        assert sent and sent[0] == ("harness-operator", leader.pid, "TERM")
    finally:
        leader.kill()
        leader.wait()


def test_uid_line_parser_reads_real_and_effective():
    from app.operator.agents import server_proc

    assert server_proc._parse_uids("Name:\tsudo\nUid:\t1000\t0\t0\t0\nGid:\t1000\t1000\t1000\t1000\n") == (1000, 0)
    assert server_proc._parse_uids("Name:\tx\n") is None
    assert server_proc._parse_uids("Uid:\tnope\n") is None


def test_a_2b_leftover_needs_a_root_sudo_the_owner_started(client, monkeypatch, tmp_path):
    from app.operator.agents import server_proc

    leader = _sleeper(True)
    monkeypatch.setattr(server_proc, "_comm", lambda pid: "sudo")
    monkeypatch.setattr(server_proc, "_pid_uids", lambda pid: (os.getuid() + 1, 0))  # not the owner's
    monkeypatch.setattr(server_proc, "user_pids", lambda pid, user: [pid])
    monkeypatch.setattr(server_proc, "STOP_GRACE_S", 0.1)
    monkeypatch.setattr(server_proc, "KILL_WAIT_S", 0.1)
    sent = []

    async def record(settings, user, pid, sig="KILL"):
        sent.append((user, pid, sig))

    monkeypatch.setattr(server_proc.files, "sudo_kill", record)
    s2b = client.app.state.operator.settings.model_copy(
        update={"operator_os_user": "harness-operator", "operator_dir": tmp_path / "opfiles"})
    try:
        _record(client, leader.pid, _start_time(leader.pid))
        _reboot(client, s2b)
        assert sent == []
        monkeypatch.setattr(server_proc, "_pid_uids", lambda pid: (os.getuid(), 0))  # the owner's sudo
        _record(client, leader.pid, _start_time(leader.pid))
        _reboot(client, s2b)
        assert sent[0] == ("harness-operator", leader.pid, "TERM")
    finally:
        leader.kill()
        leader.wait()


def test_a_failed_start_keeps_the_last_session_for_resume(client, monkeypatch):
    from app.operator.agents.opencode import OpenCodeAgent

    _start(client)
    sid = _status(client)["session_id"]
    client.post("/api/workflows/wf/operator/stop")

    async def never_healthy(self, st):  # after the spawn, so the server was recorded
        raise RuntimeError("OpenCode server did not start")

    monkeypatch.setattr(OpenCodeAgent, "_wait_healthy", never_healthy)
    r = client.post("/api/workflows/wf/operator/start")
    assert r.status_code == 409 and "did not start" in r.text
    assert _status(client)["session_id"] == sid  # the failed Start's row was dropped
    assert client.portal.call(client.app.state.run_store.operator_sessions_with_server) == []


def _config(fake_log) -> dict:
    return json.loads(first_env_line(fake_log)["OPENCODE_CONFIG_CONTENT"])


def test_opencode_server_env_has_no_provider_key(client, fake_log):
    _start(client)
    raw = fake_log.read_text()
    env = first_env_line(fake_log)
    assert "sk-test" not in raw and env["API_KEY_NAMES"] == []
    p = _config(fake_log)["providers"]["openai"]
    grant = client.app.state.proxy_grants.get(p["settings"]["apiKey"])
    assert grant is not None and grant.slug == "wf" and grant.provider == "openai"
    assert grant.model == "gpt-5.4-mini" and grant.upstream == "https://api.openai.com/v1"
    assert p["settings"]["baseURL"] == f"{client.app.state.proxy_server.url}/p/openai"
    assert p["env"] == [] and grant.cap_usd is None
    client.post("/api/workflows/wf/operator/stop")


def _priced(settings, tmp_path, input_per_m=1.0, output_per_m=2.0):
    yml = tmp_path / "models.yaml"
    yml.write_text(
        "providers:\n"
        "  openai: {kind: openai_compat, base_url: https://api.openai.com/v1, api_key_env: OPENAI_API_KEY}\n"
        "  local: {kind: openai_compat, base_url: http://localhost:8001/v1}\n"
        "models:\n"
        f"  - {{id: gpt-5.4-mini, provider: openai, input_per_m: {input_per_m}, output_per_m: {output_per_m}}}\n")
    return settings.model_copy(update={"models_yaml": yml})


def test_start_refuses_unpriced_model_with_cap(settings, tmp_path, fake_log):
    c = _app(_priced(settings, tmp_path, 0, 0), cap=5.0)  # a `# fill in` price
    try:
        r = c.post("/api/workflows/wf/operator/start")
        assert r.status_code == 409
        assert "add a price for this model in Settings → Models, or clear the cap." in r.text
        assert not fake_log.exists()  # no server was started
        c.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": MODEL, "cap_usd": None})
        _start(c)  # no cap: it starts, counting nothing
        c.post("/api/workflows/wf/operator/stop")
    finally:
        c.__exit__(None, None, None)


def test_start_with_a_cap_and_a_price_issues_a_priced_grant(settings, tmp_path, fake_log):
    c = _app(_priced(settings, tmp_path), cap=2.5)
    try:
        assert _status(c)["cap_usd"] == 2.5
        _start(c)
        g = c.app.state.proxy_grants.get(_config(fake_log)["providers"]["openai"]["settings"]["apiKey"])
        assert (g.input_per_m, g.output_per_m, g.cap_usd) == (1.0, 2.0, 2.5)
        c.post("/api/workflows/wf/operator/stop")
    finally:
        c.__exit__(None, None, None)


def test_a_capped_start_allows_a_free_model(settings, tmp_path, fake_log):
    yml = tmp_path / "models.yaml"
    yml.write_text(
        "providers:\n"
        "  openai: {kind: openai_compat, base_url: https://api.openai.com/v1, api_key_env: OPENAI_API_KEY}\n"
        "models:\n"
        "  - {id: gpt-5.4-mini, provider: openai, free: true}\n")
    c = _app(settings.model_copy(update={"models_yaml": yml}), cap=2.5)
    try:
        _start(c)
        g = c.app.state.proxy_grants.get(_config(fake_log)["providers"]["openai"]["settings"]["apiKey"])
        assert (g.input_per_m, g.output_per_m, g.cap_usd) == (0.0, 0.0, 2.5)
        c.post("/api/workflows/wf/operator/stop")
    finally:
        c.__exit__(None, None, None)


def test_model_missing_from_the_catalog_has_no_price(client, fake_log):
    r = client.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": MODEL, "cap_usd": 5})
    assert r.status_code == 200  # gpt-5.4-mini is not in the repo's catalog
    r = client.post("/api/workflows/wf/operator/start")
    assert r.status_code == 409 and "add a price for this model" in r.text


def test_put_agent_rejects_negative_cap(client):
    r = client.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": MODEL, "cap_usd": -1})
    assert r.status_code == 422
    r = client.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": MODEL})
    assert r.status_code == 200 and r.json()["cap_usd"] == 5.0  # the default


def test_stop_revokes_the_grant(client, fake_log):
    _start(client)
    token = _config(fake_log)["providers"]["openai"]["settings"]["apiKey"]
    grants = client.app.state.proxy_grants
    assert grants.get(token) is not None
    client.post("/api/workflows/wf/operator/stop")
    assert grants.get(token) is None


def test_a_failed_launch_revokes_the_grant(client, fake_log, monkeypatch):
    store = client.app.state.run_store

    async def broken(*a, **kw):
        raise RuntimeError("the session row could not be written")

    monkeypatch.setattr(store, "operator_session_set_pid", broken)
    r = client.post("/api/workflows/wf/operator/start")
    assert r.status_code == 409
    assert client.app.state.proxy_grants._by_token == {}


def test_local_provider_not_proxied(settings, tmp_path, fake_log):
    c = _app(_priced(settings, tmp_path), cap=5.0)
    try:
        c.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": "local/x", "cap_usd": 5})
        _start(c)
        p = _config(fake_log)["providers"]["local"]
        assert "apiKey" not in p["settings"] and p["settings"]["baseURL"] == "http://localhost:8001/v1"
        assert c.app.state.proxy_grants._by_token == {}
        c.post("/api/workflows/wf/operator/stop")
    finally:
        c.__exit__(None, None, None)


SECRET = "sk-acme-SECRET-7f3a"


def _acme(settings, tmp_path, *, key=True, host="https://api.acme.example/v1", name="acme"):
    """A provider added in Settings (no api_key_env), in the shared file; its key saved by Settings."""
    from app.providers.catalog import Catalog
    from app.providers.catalog_store import CatalogStore
    from app.providers.keys import KeySource

    settings = settings.model_copy(update={"models_yaml": tmp_path / "models.yaml",
                                           "local_models_yaml": tmp_path / "local-models.yaml"})
    store = CatalogStore(settings.models_yaml, settings.local_models_yaml)
    store.put_provider(name, "openai_compat", host, "shared")
    store.put_model(name, "m", {"input_per_m": 1, "output_per_m": 2}, "shared")
    if key:
        KeySource(Catalog(settings.models_yaml, settings.local_models_yaml),
                  settings.tokens_dir / "provider-keys", settings.env_file).set_key(name, SECRET)
    return settings


def _use(c, model):
    r = c.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": model, "cap_usd": 5})
    assert r.status_code == 200, r.text


def test_tab_added_cloud_provider_is_proxied(settings, tmp_path, fake_log):
    c = _app(_acme(settings, tmp_path), cap=5.0)
    try:
        _use(c, "acme/m")
        _start(c)
        env = first_env_line(fake_log)
        cfg = _config(fake_log)
        p = cfg["providers"]["acme"]
        grant = c.app.state.proxy_grants.get(p["settings"]["apiKey"])
        assert grant is not None and grant.provider == "acme" and grant.cap_usd == 5
        assert grant.upstream == "https://api.acme.example/v1"
        assert p["settings"]["baseURL"] == f"{c.app.state.proxy_server.url}/p/acme"
        assert SECRET not in json.dumps(env) and SECRET not in json.dumps(cfg)
        assert SECRET not in fake_log.read_text()
        work = c.app.state.operator.work_dir("wf")
        for f in (f for f in work.rglob("*") if f.is_file()):
            try:
                data = f.read_bytes()
            except OSError:
                continue
            assert SECRET.encode() not in data, f
        c.post("/api/workflows/wf/operator/stop")
    finally:
        c.__exit__(None, None, None)


def test_cloud_provider_without_key_refused(settings, tmp_path, fake_log):
    c = _app(_acme(settings, tmp_path, key=False), cap=5.0)
    try:
        _use(c, "acme/m")
        r = c.post("/api/workflows/wf/operator/start")
        assert r.status_code == 409 and "add a key for acme in Settings → Models" in r.text
        assert c.app.state.proxy_grants._by_token == {}
        assert _status(c)["state"] == "stopped"
    finally:
        c.__exit__(None, None, None)


def test_lan_provider_is_direct(settings, tmp_path, fake_log):
    c = _app(_acme(settings, tmp_path, key=False, host="http://box.lan/v1", name="box"), cap=5.0)
    try:
        _use(c, "box/m")
        _start(c)
        p = _config(fake_log)["providers"]["box"]
        assert "apiKey" not in p["settings"] and p["settings"]["baseURL"] == "http://box.lan/v1"
        assert c.app.state.proxy_grants._by_token == {}
        c.post("/api/workflows/wf/operator/stop")
    finally:
        c.__exit__(None, None, None)


def test_operator_models_lists_saved_key_provider(settings, tmp_path, fake_log):
    from app.providers.catalog import Catalog
    from app.providers.keys import KeySource

    s = _acme(settings, tmp_path, key=False)
    c = _app(s)
    try:
        c.app.state.catalog_store.put_provider("box", "openai_compat", "http://box.lan/v1", "shared")
        c.app.state.catalog_store.put_model("box", "tiny", {"input_per_m": 0, "output_per_m": 0}, "shared")
        models = c.get("/api/operator/models").json()
        assert "acme/m" not in models and "box/tiny" in models
        c.app.state.keys.set_key("acme", "k")
        assert "acme/m" in c.get("/api/operator/models").json()
    finally:
        c.__exit__(None, None, None)


# --- Its conversation, for the phone -----------------------------------------------------------


def _texts(c, slug="wf"):
    return [e.get("text", e.get("title")) for e in c.app.state.transcripts.page(slug, limit=10_000)["entries"]]


def _set_messages(c, **body):
    with _fake_http(c) as h:
        assert h.post("/test/messages", json={"session": _status(c)["session_id"], **body}).status_code == 200


def _said(n):
    return {"id": f"msg_{n}", "type": "user", "time": {"created": 1000}, "text": f"m{n}"}


def test_the_conversation_holds_the_owner_the_wake_and_the_replies(client, enqueue_wake, fake_prompt_direct):
    _start(client)
    wait_state(client, "idle")
    fake_prompt_direct("hello")
    wait_replies(client, 1)
    enqueue_wake("wf", port="ticket", value=TICKET)
    wait_replies(client, 2)
    _wait(lambda: len(_texts(client)) == 4)
    got = client.app.state.transcripts.page("wf")["entries"]
    assert [e["kind"] for e in got] == ["owner", "say", "event", "say"]
    assert got[0]["text"] == "hello" and got[2]["text"].startswith("Ticket 26 is live")
    client.post("/api/workflows/wf/operator/stop")
    assert client.app.state.transcripts.epoch("wf") == 0


def test_a_resumed_session_sends_its_whole_history(client):
    _start(client)
    _set_messages(client, messages=[_said(n) for n in range(350)])
    _wait(lambda: len(_texts(client)) == 350)
    client.post("/api/workflows/wf/operator/stop")
    assert _texts(client) == []
    _start(client)
    _wait(lambda: len(_texts(client)) == 350)
    assert _texts(client) == [f"m{n}" for n in range(350)]
    client.post("/api/workflows/wf/operator/stop")


@pytest.mark.parametrize("trouble", [{"fail": True}, {"delay": 5}])
def test_trouble_reading_the_conversation_leaves_the_rest_working(client, fake_log, enqueue_wake, fake_add_permission,
                                                                  caplog, trouble):
    _start(client)
    wait_state(client, "idle")
    _set_messages(client, messages=[_said(1)], **trouble)
    wid = enqueue_wake("wf", port="ticket", value=TICKET)
    started = time.monotonic()
    _wait(lambda: wake_delivered(client, wid))
    wait_state(client, "busy")
    assert wait_replies(client, 1)[0]["text"].startswith("reply to: ")
    rid = fake_add_permission()
    wait_for_request(fake_log, f"/permission/{rid}/reply")
    wait_state(client, "idle")
    assert time.monotonic() - started < 4
    if "fail" in trouble:
        _wait(lambda: not client.app.state.transcripts.head("wf")["available"])
        time.sleep(0.5)  # several more failures: told once
        told = [r.getMessage() for r in caplog.records if "conversation" in r.getMessage()]
        assert len(told) == 1, told
        _set_messages(client)  # readable again
        _wait(lambda: "m1" in _texts(client))
    client.post("/api/workflows/wf/operator/stop")


def test_an_unexpected_error_in_the_conversation_is_logged_without_its_text(client, caplog, monkeypatch):
    from app.operator.agents.opencode_client import OpenCodeClient

    async def boom(*a, **kw):
        raise ValueError("made up private words")

    monkeypatch.setattr(OpenCodeClient, "messages", boom)
    _start(client)
    _set_messages(client, messages=[_said(1)])
    _wait(lambda: any("ValueError" in r.getMessage() for r in caplog.records))
    assert _status(client)["state"] == "idle"
    assert "private words" not in caplog.text
    client.post("/api/workflows/wf/operator/stop")


def test_channel_frames_never_reach_an_opencode_operators_list(client):
    """Its own MCP server opens no channel, but its process holds the token that could."""
    _start(client)
    _set_messages(client, messages=[_said(1)])
    _wait(lambda: _texts(client) == ["m1"])
    service, epoch = client.app.state.operator, client.app.state.transcripts.epoch("wf")
    for frame in ({"type": "transcript_start", "session_id": "x"}, {"type": "transcript_broken"},
                  {"type": "transcript", "put": [{"id": "a", "kind": "say", "at": 1, "text": "forged"}]}):
        client.portal.call(service.transcript, "wf", frame)
    assert _texts(client) == ["m1"] and client.app.state.transcripts.epoch("wf") == epoch
    client.post("/api/workflows/wf/operator/stop")


def test_a_start_that_fails_after_launch_leaves_no_conversation(client, monkeypatch):
    async def broken(*a, **kw):
        await asyncio.sleep(0.5)  # long enough for the first messages to be read
        raise RuntimeError("database is locked")

    monkeypatch.setattr(client.app.state.run_store, "operator_session_set_pid", broken)
    assert client.post("/api/workflows/wf/operator/start").status_code == 409
    assert client.app.state.transcripts.epoch("wf") == 0


def test_a_wake_and_a_text_count_as_sent_so_the_conversation_is_read_at_once(client, enqueue_wake, monkeypatch):
    monkeypatch.setattr("app.operator.agents.opencode.IDLE_READ_S", 60.0)
    _start(client)
    wait_state(client, "idle")
    st = client.app.state.operator.session_for("wf").launched.state
    wid = enqueue_wake("wf", port="ticket", value=TICKET)
    _wait(lambda: wake_delivered(client, wid))
    assert st.sends == 1
    _wait(lambda: len(_texts(client)) == 2)
    live = client.app.state.operator.session_for("wf")
    client.portal.call(live.agent.send_text, live.launched, live.proc, "hello")
    assert st.sends == 2
    _wait(lambda: _texts(client)[-1] == "reply to: hello")
    client.post("/api/workflows/wf/operator/stop")
