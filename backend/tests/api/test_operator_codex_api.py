"""The Codex Operator through the API: an app-server and a remote pane per Start, both as
harness-operator through the sudo rule; resume, stop and boot cleanup.

The fake in tests/operator/fake_codex.py stands in for `codex`; no real agent runs."""

import contextlib
import json
import os
import signal
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.operator.launcher import Launcher
from app.operator.service import OperatorService
from op_user import as_operator_user

HERE = Path(__file__).resolve().parent
FAKE_CODEX = HERE.parent / "operator" / "fake_codex.py"
SIGN_IN = ("Codex isn't signed in: run sudo -iu harness-operator "
           "/var/lib/harness-operator/.local/bin/codex login --device-auth")
VERSION = ("Codex 0.170.0 is not supported: install @openai/codex@0.169 "
           "(sudo scripts/setup-operator-user.sh --codex PATH).")
SANDBOX = "Codex's sandbox does not work on this machine: use edit mode or another agent."


@pytest.fixture
def fake_log(tmp_path, monkeypatch):
    log = tmp_path / "codex.log"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    # The fake keeps its threads under $HOME/.codex; the fake sudo keeps HOME.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return log


def make_settings(tmp_path, monkeypatch, **extra):
    s = Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
        tokens_dir=tmp_path / "tokens", tickets_dir=tmp_path / "tickets",
        operator_hosts=["127.0.0.1", "::1", "testclient"],
        claude_sessions_dir=tmp_path / "sessions", codex_start_timeout_s=8.0, **extra,
    )
    return as_operator_user(s, tmp_path, monkeypatch, codex=FAKE_CODEX)


def _app(settings, mode="edit"):
    c = TestClient(create_app(settings))
    c.__enter__()
    c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
    r = c.put("/api/workflows/wf/operator/agent", json={"agent": "codex", "model": ""})
    assert r.status_code == 200, r.text
    r = c.put("/api/workflows/wf/operator/mode", json={"mode": mode})
    assert r.status_code == 200, r.text
    return c


@pytest.fixture
def settings(tmp_path, fake_log, monkeypatch):
    return make_settings(tmp_path, monkeypatch)


@pytest.fixture
def client_codex(settings):
    c = _app(settings)
    yield c
    c.__exit__(None, None, None)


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


def _entries(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def pid_alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


def started_by_this_test(log: Path) -> list[int]:
    """Live processes whose env carries this test's fake log: its fake servers, panes and sudos."""
    mark = f"FAKE_CODEX_LOG={log}".encode()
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


def _with_server(c) -> list[dict]:
    return c.portal.call(c.app.state.run_store.operator_sessions_with_server)


def _refused(c, fake_log, text):
    r = c.post("/api/workflows/wf/operator/start")
    assert r.status_code == 409 and text in r.json()["detail"], r.text
    assert _status(c)["state"] == "stopped"
    assert _with_server(c) == []
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=5)


def test_codex_start_runs_server_and_pane_through_sudo(client_codex, fake_log, settings):
    body = _start(client_codex)
    tid = body["session_id"]
    _wait(lambda: (st := _status(client_codex))["state"] == "idle" and st["agent"] == "codex")
    live = client_codex.app.state.operator.session_for("wf")
    token = live.launched.state.token
    argv = next(e["argv"] for e in _entries(fake_log) if "argv" in e)
    assert argv[0] == "app-server" and "--ws-token-sha256" in argv
    assert token not in fake_log.read_text() and token not in " ".join(argv)
    out = _wait(lambda: (b := client_codex.app.state.operator.scrollback("wf")) and tid.encode() in b and b)
    assert b"pane: ws://127.0.0.1:" in out
    cx = settings.operator_dir / "wf" / "codex"
    assert cx.stat().st_mode & 0o7777 == 0o2770
    assert (cx / "server.log").stat().st_mode & 0o777 == 0o640
    assert token not in (cx / "server.log").read_text()
    skill = cx / "skills" / "operator" / "SKILL.md"
    assert all(d.stat().st_mode & 0o7777 == 0o2750 for d in (cx / "skills", skill.parent))
    assert skill.stat().st_mode & 0o777 == 0o640 and "operator" in skill.read_text()
    calls = [e["method"] for e in _entries(fake_log) if "method" in e]
    assert calls.index("skills/extraRoots/set") < calls.index("thread/start")
    roots = next(e["params"] for e in _entries(fake_log) if e.get("method") == "skills/extraRoots/set")
    assert roots == {"extraRoots": [str(cx / "skills")]}
    start = next(e["params"] for e in _entries(fake_log) if e.get("method") == "thread/start")
    assert 'load the "operator" skill' in start["developerInstructions"]
    client_codex.post("/api/workflows/wf/operator/stop")
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=5)


def test_codex_start_refuses_when_signed_out(client_codex, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
    _refused(client_codex, fake_log, SIGN_IN)


def test_codex_start_refuses_another_minor_version(client_codex, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_VERSION", "0.170.0")
    _refused(client_codex, fake_log, VERSION)


def test_codex_monitor_refuses_without_sandbox(tmp_path, fake_log, monkeypatch):
    s = make_settings(tmp_path, monkeypatch, codex_sandbox_ok=False)
    c = _app(s, mode="monitor")
    try:
        _refused(c, fake_log, SANDBOX)
        assert not fake_log.exists()  # refused before any spawn
        c.put("/api/workflows/wf/operator/mode", json={"mode": "edit"})
        _start(c)
        _wait(lambda: _status(c)["state"] == "idle")
        argv = next(e["argv"] for e in _entries(fake_log) if "argv" in e)
        assert 'sandbox_mode="danger-full-access"' in argv
        c.post("/api/workflows/wf/operator/stop")
        _wait(lambda: started_by_this_test(fake_log) == [], timeout=5)
    finally:
        c.__exit__(None, None, None)


def test_server_that_exits_fails_start_cleanly(client_codex, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_EXIT_AT_START", "1")
    _refused(client_codex, fake_log, "Codex server exited: fatal: bad config")


def test_start_resumes_the_last_thread(client_codex, fake_log):
    first = _start(client_codex)["session_id"]
    client_codex.post("/api/workflows/wf/operator/stop")
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=5)
    assert _start(client_codex)["session_id"] == first
    resumed = [e["params"] for e in _entries(fake_log) if e.get("method") == "thread/resume"]
    assert resumed and resumed[-1]["threadId"] == first
    _wait(lambda: first.encode() in client_codex.app.state.operator.scrollback("wf"))  # the pane resumes it
    client_codex.post("/api/workflows/wf/operator/stop")
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=5)


def test_start_with_an_unknown_thread_starts_a_new_one(client_codex, fake_log, tmp_path):
    first = _start(client_codex)["session_id"]
    client_codex.post("/api/workflows/wf/operator/stop")
    (tmp_path / "home" / ".codex" / "fake-threads.json").unlink()  # the server forgot it
    fresh = _start(client_codex)["session_id"]
    assert fresh != first
    client_codex.post("/api/workflows/wf/operator/stop")
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=5)


@pytest.fixture
def client_monitor_sudo(settings, monkeypatch):
    monkeypatch.setenv("FAKE_SUDO_MONITOR", "1")  # a root pty monitor between sudo and codex, as sudo-rs runs it
    c = _app(settings)
    pids: list[int] = []
    c.seen_pids = pids
    yield c
    c.__exit__(None, None, None)
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def codex_pids(c):
    s = c.app.state.operator.session_for("wf")
    # The pane's sudo forks its child a moment after the spawn.
    real = _wait(lambda: len(pids := s.agent.kill_pids(s.launched, None)) == 2 and pids)
    for pid in real:  # codex itself, never a sudo process or its monitor
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
        assert b"codex" in cmd and b"fake_sudo" not in cmd
    sudo = [s.launched.proc.pid, s.launched.state.server.pid]
    c.seen_pids.extend(real + sudo)
    return real, sudo


def test_stop_kills_server_and_pane(client_monitor_sudo, fake_log):
    c = client_monitor_sudo
    _start(c)
    real, sudo = codex_pids(c)
    assert not set(real) & set(sudo) and all(pid_alive(p) for p in real)
    assert c.post("/api/workflows/wf/operator/stop").status_code == 202
    _wait(lambda: not any(pid_alive(p) for p in real + sudo), timeout=5)
    assert _status(c)["state"] == "stopped"
    assert _with_server(c) == []
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=5)


def _row(c, row_id):
    async def get():
        async with c.app.state.run_store.db.execute("SELECT * FROM operator_sessions WHERE id = ?", (row_id,)) as cur:
            return dict(await cur.fetchone())
    return c.portal.call(get)


def test_boot_kills_a_leftover_codex_server(client_monitor_sudo, fake_log, caplog):
    c = client_monitor_sudo
    _start(c)
    real, _sudo = codex_pids(c)
    svc = c.app.state.operator
    live = svc.session_for("wf")
    assert _row(c, live.row_id)["server_pid"] == live.launched.state.server.pid
    # As a kill -9 of the backend leaves it: the session forgotten, its processes running.
    live.launched.state.closed = True
    live.launched.state.events.cancel()
    if live.pusher is not None:
        live.pusher.cancel()
    svc._sessions.pop("wf")
    new = OperatorService(svc.settings, c.app.state.tokens, c.app.state.run_store, Launcher())
    with caplog.at_level("WARNING"):
        c.portal.call(new.clear_leftovers)
    _wait(lambda: not pid_alive(real[0]) and not pid_alive(live.launched.state.server.pid), timeout=5)
    assert _row(c, live.row_id)["server_pid"] is None
    assert "stopping the Codex server pid" in caplog.text


def test_a_server_that_stalls_fails_start_cleanly(tmp_path, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_STALL", "thread/start")
    c = _app(make_settings(tmp_path, monkeypatch).model_copy(update={"codex_start_timeout_s": 1.5}))
    try:
        started = time.monotonic()
        _refused(c, fake_log, "Codex server did not answer thread/start")
        assert time.monotonic() - started < 10
    finally:
        c.__exit__(None, None, None)


def test_an_invalid_recorded_thread_id_never_reaches_the_server(client_codex, fake_log):
    store = client_codex.app.state.run_store
    row = client_codex.portal.call(store.operator_session_start, "wf", 1, "edit", "owner", "harness-operator", "codex")
    client_codex.portal.call(store.operator_session_set_session_id, row, "not-a-uuid")
    client_codex.portal.call(store.operator_session_set_resumable, row, True)
    client_codex.portal.call(store.operator_session_stop, row)
    _start(client_codex)
    calls = [e["method"] for e in _entries(fake_log) if "method" in e]
    assert "thread/start" in calls and "thread/resume" not in calls
    client_codex.post("/api/workflows/wf/operator/stop")
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=5)


def test_an_unreadable_skill_is_a_409_naming_it(client_codex, fake_log, monkeypatch, tmp_path):
    from app.operator.agents import codex

    missing = tmp_path / "no-skill" / "SKILL.md"
    monkeypatch.setattr(codex, "SKILL", missing)
    _refused(client_codex, fake_log, str(missing))
    assert not fake_log.exists()  # refused before any spawn
