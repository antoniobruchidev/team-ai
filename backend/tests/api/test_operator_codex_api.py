"""The Codex Operator through the API: an app-server and a remote pane per Start, both as
harness-operator through the sudo rule; resume, stop and boot cleanup.

The fake in tests/operator/fake_codex.py stands in for `codex`; no real agent runs."""

import asyncio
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
from app.transcript.codex import Conversation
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
        claude_sessions_dir=tmp_path / "sessions", codex_start_timeout_s=8.0, opencode_wake_retry_s=0.2,
        **extra,
    )
    return as_operator_user(s, tmp_path, monkeypatch, codex=FAKE_CODEX)


def _use_codex(c, slug="wf", mode="edit"):
    r = c.put(f"/api/workflows/{slug}/operator/agent", json={"agent": "codex", "model": ""})
    assert r.status_code == 200, r.text
    r = c.put(f"/api/workflows/{slug}/operator/mode", json={"mode": mode})
    assert r.status_code == 200, r.text


def _app(settings, mode="edit"):
    c = TestClient(create_app(settings))
    c.__enter__()
    c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
    _use_codex(c, mode=mode)
    return c


@pytest.fixture
def settings(tmp_path, fake_log, monkeypatch):
    return make_settings(tmp_path, monkeypatch)


@pytest.fixture
def client_codex(settings):
    c = _app(settings)
    yield c
    c.__exit__(None, None, None)


def _status(c, slug="wf"):
    r = c.get(f"/api/workflows/{slug}/operator")
    assert r.status_code == 200, r.text
    return r.json()


def _start(c, slug="wf"):
    r = c.post(f"/api/workflows/{slug}/operator/start")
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
    mem = settings.operator_dir / "wf" / "memory"
    assert mem.is_dir() and mem.stat().st_mode & 0o7777 == 0o2770
    assert f"live in {mem}:" in start["developerInstructions"]
    # Codex's sandbox makes mount points in its workspace, so the thread works in a dir the
    # Operator user can write, never in the repo (which it cannot).
    assert start["cwd"] == str(cx / "workspace")
    assert (cx / "workspace").stat().st_mode & 0o7777 == 0o2770
    client_codex.post("/api/workflows/wf/operator/stop")
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=5)


def test_codex_start_refuses_when_signed_out(client_codex, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
    _refused(client_codex, fake_log, SIGN_IN)


def test_codex_start_refuses_a_provider_prefixed_model(client_codex, fake_log):
    # An OpenCode model left over from a switch would make Codex fail on an unknown model.
    r = client_codex.put("/api/workflows/wf/operator/agent", json={"agent": "codex", "model": "openai/gpt-5.5"})
    assert r.status_code == 200, r.text
    _refused(client_codex, fake_log, "Codex model names have no provider prefix")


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


def test_the_server_logs_last_line_is_never_read_through_a_symlink(tmp_path):
    from app.operator.agents.codex import CodexAgent

    secret, log = tmp_path / "secret", tmp_path / "server.log"
    secret.write_text("a secret line\n")
    log.symlink_to(secret)  # as the OS user could leave it in its own dir
    assert CodexAgent._last_line(log) == ""
    log.unlink()
    log.write_text("one\nfatal: two\n\n")
    assert CodexAgent._last_line(log) == "fatal: two"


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


def test_a_mode_switch_resumes_with_the_new_mode(client_codex, fake_log):
    first = _start(client_codex)["session_id"]
    _wait(lambda: _status(client_codex)["state"] == "idle")
    r = client_codex.put("/api/workflows/wf/operator/mode", json={"mode": "monitor"})  # stops, resumes
    assert r.status_code == 200, r.text
    resumed = _wait(lambda: [e["params"] for e in _entries(fake_log) if e.get("method") == "thread/resume"])
    assert resumed[-1]["threadId"] == first
    assert "Operator mode: monitor" in resumed[-1]["developerInstructions"]
    assert resumed[-1]["cwd"] == next(
        e["params"]["cwd"] for e in _entries(fake_log) if e.get("method") == "thread/start")
    _stop(client_codex, fake_log, "wf")


def test_the_pane_takes_only_its_display_override(tmp_path, fake_log, monkeypatch):
    # Codex 0.169's TUI refuses permission overrides when it resumes a remote thread, so the
    # thread's sandbox and approvals are the server's alone and the pane cannot change them.
    # Its one override turns off Codex's own right-click paste, which reads a desktop clipboard
    # the Operator user cannot open; the terminal's paste does the job.
    c = _app(make_settings(tmp_path, monkeypatch), mode="monitor")
    try:
        _start(c)
        argv = _wait(lambda: [e["pane_argv"] for e in _entries(fake_log) if "pane_argv" in e])[-1]
        values = [argv[i + 1] for i, a in enumerate(argv) if a == "-c"]
        assert values == ['tui.right_click_paste="off"']
        _wait(lambda: b"pane: ws://127.0.0.1:" in c.app.state.operator.scrollback("wf"))
        launched = c.app.state.operator.session_for("wf").launched
        assert argv[-2:] == ["resume", launched.session_id]
        assert launched.state.token not in " ".join(argv)
        _stop(c, fake_log, "wf")
    finally:
        c.__exit__(None, None, None)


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
    first_pane = set(started_by_this_test(fake_log))  # the fake pane outlives its server
    c.seen_pids.extend(first_pane)
    resumes = len(_calls(fake_log, "thread/resume"))
    assert _start(c)["session_id"] == live.launched.session_id  # the thread outlives its server
    assert len(_calls(fake_log, "thread/resume")) == resumes + 1
    c.post("/api/workflows/wf/operator/stop")
    _wait(lambda: set(started_by_this_test(fake_log)) <= first_pane, timeout=5)  # the fixture kills it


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


# --- Wakes as turns and steers, status and replies from the server's events, voice ------------


TICKET = {"id": 26, "event": "live", "pr_title": "x", "commit": "abc"}


def _enqueue(c, value=TICKET, slug="wf"):
    return c.portal.call(c.app.state.wake.enqueue, slug, "r-1", "ticket", None, value, "edit")


def wake_delivered(c, wid):
    row = c.portal.call(c.app.state.run_store.wake_get, wid)
    return row is not None and row["delivered"] is not None


def _calls(log: Path, method: str) -> list[dict]:
    return [e["params"] for e in _entries(log) if e.get("method") == method]


def _input(params: dict) -> str:
    return "".join(p.get("text", "") for p in params.get("input") or [])


def replies(c, slug="wf"):
    r = c.get(f"/api/workflows/{slug}/operator/replies")
    assert r.status_code == 200, r.text
    return r.json()


def wait_replies(c, n, slug="wf", timeout=8.0):
    return _wait(lambda: len(got := replies(c, slug)) >= n and got, timeout)


def _stop(c, fake_log, *slugs):
    for slug in slugs or ("wf",):
        c.post(f"/api/workflows/{slug}/operator/stop")
    _wait(lambda: started_by_this_test(fake_log) == [], timeout=5)


@pytest.fixture
def turns_2s(monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_TURN_S", "2")


@pytest.fixture
def client_voice(client_codex):
    from test_voice_api import FakeTranscriber

    client_codex.app.state.transcriber = FakeTranscriber("hello from the fake transcriber")
    return client_codex


def test_wake_while_idle_starts_a_turn_and_reply_reaches_replies(client_codex, fake_log):
    tid = _start(client_codex)["session_id"]
    _wait(lambda: _status(client_codex)["state"] == "idle")
    wid = _enqueue(client_codex)
    got = wait_replies(client_codex, 1)
    starts = _calls(fake_log, "turn/start")
    assert len(starts) == 1 and starts[0]["threadId"] == tid
    assert _input(starts[0]).startswith("[harness wake] Ticket 26 is live")
    assert not _input(starts[0]).startswith("[harness wake] [harness wake]")
    assert got[0]["text"] == "echo: " + _input(starts[0])  # the final answer, never the commentary
    assert "ticket_live" in got[0]["causes"]
    _wait(lambda: wake_delivered(client_codex, wid))
    _wait(lambda: _status(client_codex)["state"] == "idle")
    _stop(client_codex, fake_log)


def test_wake_while_busy_steers_the_active_turn(turns_2s, client_voice, fake_log):
    c = client_voice
    _start(c)
    assert c.post("/api/workflows/wf/operator/voice", files={"audio": ("a.webm", b"x" * 100, "audio/webm")}).status_code == 200
    _wait(lambda: _status(c)["state"] == "busy")
    turn = c.app.state.operator.session_for("wf").launched.state.active_turn
    wid = _enqueue(c)
    _wait(lambda: wake_delivered(c, wid))
    steers = _calls(fake_log, "turn/steer")
    assert len(steers) == 1 and steers[0]["expectedTurnId"] == turn
    assert _input(steers[0]).startswith("[harness wake] ")
    assert len(_calls(fake_log, "turn/start")) == 1
    got = wait_replies(c, 1)
    assert got[0]["text"] == "echo: hello from the fake transcriber | " + _input(steers[0])
    _stop(c, fake_log)


def test_steer_refused_as_turn_ends_retries_as_turn_start(turns_2s, client_voice, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_STALE_ONCE", "1")
    c = client_voice
    _start(c)
    assert c.post("/api/workflows/wf/operator/voice", files={"audio": ("a.webm", b"x" * 100, "audio/webm")}).status_code == 200
    _wait(lambda: _status(c)["state"] == "busy")
    wid = _enqueue(c)
    _wait(lambda: wake_delivered(c, wid))
    sent = [(e["method"], _input(e["params"])) for e in _entries(fake_log)
            if e.get("method") in ("turn/start", "turn/steer")]
    wake_text = sent[1][1]
    assert wake_text.startswith("[harness wake] ")
    assert sent == [("turn/start", "hello from the fake transcriber"), ("turn/steer", wake_text),
                    ("turn/start", wake_text)]
    got = wait_replies(c, 2, timeout=10)
    assert [r["text"] for r in got] == ["echo: hello from the fake transcriber", "echo: " + wake_text]
    time.sleep(3 * c.app.state.settings.opencode_wake_retry_s)
    assert [m for m, t in ((e.get("method"), _input(e.get("params") or {})) for e in _entries(fake_log))
            if t == wake_text] == ["turn/steer", "turn/start"]  # delivered exactly once
    _stop(c, fake_log)


def test_limit_refusal_counts_the_wake_delivered(client_codex, fake_log, monkeypatch, caplog):
    monkeypatch.setenv("FAKE_CODEX_LIMIT", "1")
    _start(client_codex)
    with caplog.at_level("INFO", logger="app.operator.agents.codex"):
        wid = _enqueue(client_codex)
        _wait(lambda: wake_delivered(client_codex, wid))
        _wait(lambda: "usage limit" in caplog.text)
        time.sleep(3 * client_codex.app.state.settings.opencode_wake_retry_s)
    assert len(_calls(fake_log, "turn/start")) == 1
    assert caplog.text.count("usage limit") == 1
    assert replies(client_codex) == []
    assert client_codex.portal.call(client_codex.app.state.run_store.wakes_open, "wf") == []
    _wait(lambda: _status(client_codex)["state"] == "idle")
    _stop(client_codex, fake_log)


def test_two_workflows_never_see_each_others_replies(client_codex, fake_log):
    c = client_codex
    _use_codex(c, "wf2")
    first, second = _start(c)["session_id"], _start(c, "wf2")["session_id"]
    assert first != second
    _wait(lambda: _status(c)["state"] == "idle" and _status(c, "wf2")["state"] == "idle")
    _enqueue(c, slug="wf2")
    got = wait_replies(c, 1, slug="wf2")
    assert got[0]["text"].startswith("echo: [harness wake] Ticket 26 is live")
    assert [p["threadId"] for p in _calls(fake_log, "turn/start")] == [second]
    time.sleep(0.3)
    assert replies(c) == [] and len(replies(c, "wf2")) == 1
    _stop(c, fake_log, "wf", "wf2")


def test_side_thread_events_are_ignored(client_codex, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_SIDE_THREAD", "1")  # a side thread active after the turn, replying itself
    _start(client_codex)
    _wait(lambda: _status(client_codex)["state"] == "idle")
    _enqueue(client_codex, {"id": 1, "event": "live", "pr_title": "x", "commit": "c"})
    first = wait_replies(client_codex, 1)[0]["text"]
    # The side thread's events come before a second turn's: once its reply is in, they were read.
    # Taken as this thread's, they would leave it busy (the wake never sent) and post "side reply".
    _enqueue(client_codex, {"id": 2, "event": "live", "pr_title": "y", "commit": "d"})
    got = wait_replies(client_codex, 2)
    assert [r["text"] for r in got] == [first, got[1]["text"]]
    assert first.startswith("echo: [harness wake] Ticket 1 is live")
    assert got[1]["text"].startswith("echo: [harness wake] Ticket 2 is live")
    assert len(_calls(fake_log, "turn/start")) == 2 and _calls(fake_log, "turn/steer") == []
    _wait(lambda: _status(client_codex)["state"] == "idle")
    _stop(client_codex, fake_log)


def test_tool_only_turn_posts_nothing(client_codex, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_TOOL_ONLY", "1")  # the first turn only
    _start(client_codex)
    first = _enqueue(client_codex, {"id": 1, "event": "live", "pr_title": "x", "commit": "c"})
    _wait(lambda: wake_delivered(client_codex, first))
    _wait(lambda: len(_calls(fake_log, "turn/start")) == 1 and _status(client_codex)["state"] == "idle")
    time.sleep(0.5)  # the first turn ended (0.3 s): nothing posted for it
    assert replies(client_codex) == []
    _enqueue(client_codex, {"id": 2, "event": "live", "pr_title": "y", "commit": "d"})
    got = wait_replies(client_codex, 1)
    assert got[0]["text"].startswith("echo: [harness wake] Ticket 2 is live")
    time.sleep(0.3)
    assert len(replies(client_codex)) == 1
    _stop(client_codex, fake_log)


def test_codex_send_key_is_409(client_codex, fake_log):
    _start(client_codex)
    r = client_codex.post("/api/workflows/wf/operator/key", json={"key": "1"})
    assert r.status_code == 409 and r.json()["detail"] == "this Operator has no menus"
    _stop(client_codex, fake_log)


def test_status_disconnected_when_server_gone(client_codex, fake_log):
    _start(client_codex)
    _wait(lambda: _status(client_codex)["state"] == "idle")
    live = client_codex.app.state.operator.session_for("wf")
    server = _wait(lambda: (pids := live.agent.kill_pids(live.launched, None)) and pids[0])  # codex, not sudo
    os.kill(server, signal.SIGKILL)
    _wait(lambda: _status(client_codex)["state"] == "disconnected")
    _stop(client_codex, fake_log)


def test_a_malformed_event_does_not_end_the_event_task(client_codex, fake_log, caplog):
    tid = _start(client_codex)["session_id"]
    _wait(lambda: _status(client_codex)["state"] == "idle")
    st = client_codex.app.state.operator.session_for("wf").launched.state
    for bad in ({"method": "turn/completed", "params": {"threadId": tid, "turn": "garbage"}},
                {"method": "item/completed", "params": {"threadId": tid, "item": ["not", "a", "dict"]}},
                {"method": "thread/status/changed", "params": {"threadId": tid, "status": None}},
                {"method": "error", "params": {"threadId": tid, "error": 3}},
                {"params": None}):
        client_codex.portal.call(st.client.events().put, bad)
    _enqueue(client_codex)
    assert wait_replies(client_codex, 1)[0]["text"].startswith("echo: [harness wake] ")
    assert not st.events.done()
    _stop(client_codex, fake_log)


VOICE = {"audio": ("a.webm", b"x" * 100, "audio/webm")}


@pytest.fixture
def client_stalled(tmp_path, fake_log, monkeypatch):
    from test_voice_api import FakeTranscriber

    monkeypatch.setenv("FAKE_CODEX_STALL", "turn/start")  # logged, never answered
    c = _app(make_settings(tmp_path, monkeypatch, codex_rpc_timeout_s=0.5))
    c.app.state.transcriber = FakeTranscriber("hello from the fake transcriber")
    yield c
    c.__exit__(None, None, None)


def test_a_wake_to_a_server_that_stops_answering_is_retried(client_stalled, fake_log):
    c = client_stalled
    _start(c)
    wid = _enqueue(c)
    _wait(lambda: len(_calls(fake_log, "turn/start")) >= 2)  # the first timed out; the wake was pushed again
    assert not wake_delivered(c, wid)
    _stop(c, fake_log)


def test_voice_to_a_server_that_stops_answering_is_502(client_stalled, fake_log):
    c = client_stalled
    _start(c)
    began = time.monotonic()
    r = c.post("/api/workflows/wf/operator/voice", files=VOICE)
    assert r.status_code == 502 and time.monotonic() - began < 5
    assert c.app.state.replies.pending_causes("wf") == set()
    _stop(c, fake_log)


def _pane_turn(c, fake_log, text):
    """A turn/start from another connection to the same server, as the pane sends a typed line."""
    from websockets.sync.client import connect

    argv = next(e["argv"] for e in _entries(fake_log) if "argv" in e)
    url = argv[argv.index("--listen") + 1]
    st = c.app.state.operator.session_for("wf").launched.state
    with connect(url, additional_headers={"Authorization": f"Bearer {st.token}"}) as ws:
        ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "turn/start", "params": {
            "threadId": st.thread_id, "input": [{"type": "text", "text": text}]}}))
        while json.loads(ws.recv(timeout=5)).get("id") != 1:
            pass


def test_nothing_is_sent_while_a_pane_turn_is_starting(client_voice, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_STARTED_DELAY_S", "1.5")  # active, then turn/started 1.5 s later
    monkeypatch.setenv("FAKE_CODEX_TURN_S", "1.5")
    c = client_voice
    _start(c)
    _wait(lambda: _status(c)["state"] == "idle")
    _pane_turn(c, fake_log, "typed in the pane")
    _wait(lambda: _status(c)["state"] == "busy")
    st = c.app.state.operator.session_for("wf").launched.state
    assert st.active_turn is None  # its turn/started is not here yet
    r = c.post("/api/workflows/wf/operator/voice", files=VOICE)
    assert r.status_code == 502
    wid = _enqueue(c)
    _wait(lambda: wake_delivered(c, wid))  # held back, then steered into the pane's turn
    assert len(_calls(fake_log, "turn/start")) == 1
    steers = _calls(fake_log, "turn/steer")
    assert len(steers) == 1 and _input(steers[0]).startswith("[harness wake] ")
    got = wait_replies(c, 1)
    assert got[0]["text"] == "echo: typed in the pane | " + _input(steers[0])
    _stop(c, fake_log)


# --- the conversation ---


def _conversation(c, slug="wf"):
    return c.app.state.transcripts.page(slug, limit=100_000)["entries"]


def _texts(c):
    return [e.get("text", e.get("title")) for e in _conversation(c)]


def _available(c):
    return c.app.state.transcripts.head("wf")["available"]


def _say(c, text):
    live = c.app.state.operator.session_for("wf")
    c.portal.call(live.agent.send_text, live.launched, live.proc, text)


def _history(monkeypatch, tmp_path, turns):
    path = tmp_path / "history.json"
    path.write_text(json.dumps(turns))
    monkeypatch.setenv("FAKE_CODEX_HISTORY", str(path))


def test_the_conversation_holds_the_owner_the_wake_and_the_replies(client_codex, fake_log):
    _start(client_codex)
    _wait(lambda: _available(client_codex))
    assert _texts(client_codex) == []
    _say(client_codex, "hello")
    wait_replies(client_codex, 1)
    _enqueue(client_codex)
    wait_replies(client_codex, 2)
    _wait(lambda: len(_conversation(client_codex)) == 6)
    assert [e["kind"] for e in _conversation(client_codex)] == ["owner", "say", "say", "event", "say", "say"]
    assert _texts(client_codex)[:3] == ["hello", "working: hello", "echo: hello"]
    assert _texts(client_codex)[3].startswith("Ticket 26 is live")
    _stop(client_codex, fake_log, "wf")
    assert client_codex.app.state.transcripts.epoch("wf") == 0


def test_a_resumed_thread_sends_its_whole_history_and_goes_on(client_codex, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_TOOL_ONLY", "1")
    _start(client_codex)
    _say(client_codex, "one")
    _wait(lambda: _texts(client_codex) == ["one", "working: one", "Ran: true"])
    _wait(lambda: _status(client_codex)["state"] == "idle")
    before = _conversation(client_codex)
    _stop(client_codex, fake_log, "wf")
    monkeypatch.delenv("FAKE_CODEX_TOOL_ONLY")
    _start(client_codex)
    _wait(lambda: _texts(client_codex) == ["one", "working: one", "Ran: true"])
    assert _conversation(client_codex) == before
    _say(client_codex, "two")
    _wait(lambda: _texts(client_codex) == ["one", "working: one", "Ran: true", "two", "working: two", "echo: two"])
    _stop(client_codex, fake_log, "wf")


def test_after_the_servers_connection_dropped_a_start_has_the_whole_conversation(client_codex, fake_log):
    _start(client_codex)
    _say(client_codex, "one")
    _wait(lambda: _texts(client_codex) == ["one", "working: one", "echo: one"])
    _wait(lambda: _status(client_codex)["state"] == "idle")
    st = client_codex.app.state.operator.session_for("wf").launched.state
    client_codex.portal.call(st.client._ws.close)
    _wait(lambda: _status(client_codex)["state"] == "disconnected")
    assert len(_texts(client_codex)) == 3  # what was said stays readable
    _stop(client_codex, fake_log, "wf")
    _start(client_codex)
    _wait(lambda: _texts(client_codex) == ["one", "working: one", "echo: one"])
    _stop(client_codex, fake_log, "wf")


def test_a_side_threads_items_are_not_in_the_conversation(client_codex, fake_log, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_SIDE_THREAD", "1")
    _start(client_codex)
    _say(client_codex, "one")
    wait_replies(client_codex, 1)
    _say(client_codex, "two")
    _wait(lambda: "echo: two" in _texts(client_codex))
    assert "side reply" not in _texts(client_codex)
    _stop(client_codex, fake_log, "wf")


@pytest.mark.parametrize("turns", [None, {"new": "made up private words"}, [["made up private words"]]])
def test_a_history_that_cant_be_read_leaves_the_rest_working(client_codex, fake_log, tmp_path, monkeypatch, caplog,
                                                             turns):
    _start(client_codex)
    _stop(client_codex, fake_log, "wf")
    _history(monkeypatch, tmp_path, turns)
    _start(client_codex)
    told = lambda: [r for r in caplog.records if "conversation can't be read" in r.getMessage()]  # noqa: E731
    _wait(told)
    _say(client_codex, "hello")
    assert wait_replies(client_codex, 1)[0]["text"] == "echo: hello"
    _wait(lambda: _status(client_codex)["state"] == "idle")
    assert not _available(client_codex) and client_codex.app.state.transcripts.epoch("wf") and len(told()) == 1
    assert "private words" not in caplog.text
    _stop(client_codex, fake_log, "wf")


def test_trouble_with_the_live_conversation_leaves_the_rest_working(client_codex, fake_log, monkeypatch, caplog):
    def boom(*a, **kw):
        raise ValueError("made up private words")

    _start(client_codex)
    _wait(lambda: _available(client_codex))
    monkeypatch.setattr("app.transcript.codex.Conversation._told", boom)
    _say(client_codex, "hello")
    assert wait_replies(client_codex, 1)[0]["text"] == "echo: hello"
    _wait(lambda: _status(client_codex)["state"] == "idle")
    assert "private words" not in caplog.text
    assert len([r for r in caplog.records if "ValueError" in r.getMessage()]) == 1
    _stop(client_codex, fake_log, "wf")


def test_a_long_history_does_not_hold_up_a_wake(client_codex, fake_log, tmp_path, monkeypatch):
    _start(client_codex)
    _stop(client_codex, fake_log, "wf")
    _history(monkeypatch, tmp_path, [{"id": f"t{n}", "status": "completed", "items": [
        {"type": "userMessage", "id": f"u{n}", "startedAtMs": 1_700_000_000_000, "content": [{"type": "text", "text": f"m{n}"}]},
        {"type": "commandExecution", "id": f"c{n}", "command": "ls", "status": "completed", "exitCode": 0,
         "aggregatedOutput": "y" * 2000}]} for n in range(3000)])
    load, released = Conversation.load, []

    async def held(self):
        while not released:
            await asyncio.sleep(0.01)
        await load(self)

    monkeypatch.setattr(Conversation, "load", held)
    _start(client_codex)
    _enqueue(client_codex)
    assert wait_replies(client_codex, 1)
    assert not _available(client_codex)  # still loading
    released.append(True)
    _wait(lambda: len(_conversation(client_codex)) == 6003)
    assert _texts(client_codex)[0] == "m0" and _texts(client_codex)[-1].startswith("echo: ")
    _stop(client_codex, fake_log, "wf")


def test_a_start_that_fails_after_launch_leaves_no_conversation(client_codex, monkeypatch):
    async def broken(*a, **kw):
        await asyncio.sleep(0.3)  # long enough for the list to be started
        raise RuntimeError("database is locked")

    monkeypatch.setattr(client_codex.app.state.run_store, "operator_session_set_pid", broken)
    assert client_codex.post("/api/workflows/wf/operator/start").status_code == 409
    assert client_codex.app.state.transcripts.epoch("wf") == 0


def test_an_interrupted_turn_gives_the_note_live_and_after_a_resume(turns_2s, client_codex, fake_log):
    _start(client_codex)
    _say(client_codex, "one")
    _wait(lambda: _texts(client_codex) == ["one", "working: one"])
    st = client_codex.app.state.operator.session_for("wf").launched.state
    client_codex.portal.call(st.client.call, "turn/interrupt", {"threadId": st.thread_id, "turnId": st.active_turn})
    _wait(lambda: _texts(client_codex) == ["one", "working: one", "Interrupted"])
    _stop(client_codex, fake_log, "wf")
    _start(client_codex)
    _wait(lambda: _texts(client_codex) == ["one", "working: one", "Interrupted"])
    _stop(client_codex, fake_log, "wf")


def test_a_dropped_connection_ends_a_running_step_on_the_phone(client_codex, fake_log):
    _start(client_codex)
    _wait(lambda: _available(client_codex))
    st = client_codex.app.state.operator.session_for("wf").launched.state
    client_codex.portal.call(st.client.events().put, {"method": "item/started", "params": {
        "threadId": st.thread_id, "turnId": "t", "item": {"type": "commandExecution", "id": "c", "command": "make",
                                                            "status": "inProgress"}}})
    _wait(lambda: [e["state"] for e in _conversation(client_codex)] == ["running"])
    client_codex.portal.call(st.client._ws.close)
    _wait(lambda: [e["state"] for e in _conversation(client_codex)] == ["failed"])
    _stop(client_codex, fake_log, "wf")
