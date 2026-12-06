import threading
import time

import pytest

from app.api.voice import paste_bytes
from app.voice.transcriber import TranscribeError, TranscribeTimeout
from test_operator_opencode_api import (  # noqa: F401  (fake_log is a fixture)
    _app as _opencode_app,
    _start as _opencode_start,
    fake_log,
    make_settings as _opencode_settings,
    wait_for_request,
)


class FakeProc:
    def __init__(self):
        self.writes: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.writes.append(data)


class FakeTranscriber:
    def __init__(self, text="ciao", error=None, gate=None, entered=None):
        self.text, self.error, self.gate, self.entered = text, error, gate, entered
        self.paths = []

    async def transcribe(self, path):
        assert path.is_file()
        self.paths.append(path)
        if self.entered:
            self.entered.set()
        if self.gate:
            import asyncio
            await asyncio.get_running_loop().run_in_executor(None, self.gate.wait, 10)
        if self.error:
            raise self.error
        return self.text

    async def aclose(self):
        pass


@pytest.fixture
def proc(client):
    from types import SimpleNamespace

    from app.operator.agents.base import Launched
    from app.operator.agents.claude_code import ClaudeCodeAgent

    p = FakeProc()
    client.app.state.operator.process = lambda slug: p if slug == "flow" else None
    # Voice and keys reach the session's agent; the fake session's agent is Claude Code's.
    session = SimpleNamespace(agent=ClaudeCodeAgent(client.app.state.settings),
                              launched=Launched(proc=p, session_id=None, files=[]))
    client.app.state.operator.session_for = lambda slug: session if slug == "flow" else None
    return p


def _clip(size=100, name="clip.webm", kind="audio/webm"):
    return {"audio": (name, b"x" * size, kind)}


def _voice_dir(client):
    return client.app.state.settings.tokens_dir / "voice"


def test_paste_wraps_and_submits():
    assert paste_bytes("ciao") == b"\x1b[200~ciao\x1b[201~"


def test_paste_strips_escapes():
    assert paste_bytes("a\x1b[201~b\x07c\n") == b"\x1b[200~a[201~bc\n\x1b[201~"


def test_paste_strips_c1_controls():
    assert paste_bytes("a\u009b201~b") == b"\x1b[200~a201~b\x1b[201~"


def test_paste_strips_del_and_keeps_tab():
    assert paste_bytes("a\x7fb\tc") == b"\x1b[200~ab\tc\x1b[201~"


def test_voice_types_into_pty(client, proc):
    client.app.state.transcriber = FakeTranscriber("ciao mondo")
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "ciao mondo"}
    assert proc.writes == [b"\x1b[200~ciao mondo\x1b[201~", b"\r"]


def test_voice_accepts_by_name_when_type_is_odd(client, proc):
    client.app.state.transcriber = FakeTranscriber()
    r = client.post("/api/workflows/flow/operator/voice", files=_clip(name="a.m4a", kind="application/octet-stream"))
    assert r.status_code == 200


def test_voice_rejects_other_types(client, proc):
    client.app.state.transcriber = FakeTranscriber()
    r = client.post("/api/workflows/flow/operator/voice", files=_clip(name="a.exe", kind="application/x-msdownload"))
    assert r.status_code == 415
    assert proc.writes == []


def test_voice_empty_writes_nothing(client, proc):
    client.app.state.transcriber = FakeTranscriber("")
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 200 and r.json() == {"text": ""}
    assert proc.writes == []


def test_voice_too_big_413(client, proc):
    client.app.state.transcriber = FakeTranscriber()
    r = client.post("/api/workflows/flow/operator/voice", files=_clip(size=10 * 1024 * 1024 + 1))
    assert r.status_code == 413
    assert proc.writes == []
    assert not client.app.state.transcriber.paths
    assert list(_voice_dir(client).iterdir()) == []
    # The slot is free again afterwards.
    assert client.post("/api/workflows/flow/operator/voice", files=_clip()).status_code == 200


def test_voice_huge_stream_413_without_trusting_content_length(client, proc):
    client.app.state.transcriber = FakeTranscriber()
    r = client.post("/api/workflows/flow/operator/voice", files=_clip(size=11 * 1024 * 1024))
    assert r.status_code == 413


def test_voice_concurrent_409(client, proc):
    gate, entered = threading.Event(), threading.Event()
    client.app.state.transcriber = FakeTranscriber(gate=gate, entered=entered)
    first = {}
    t = threading.Thread(
        target=lambda: first.update(r=client.post("/api/workflows/flow/operator/voice", files=_clip()))
    )
    t.start()
    try:
        assert entered.wait(10)
        r = client.post("/api/workflows/flow/operator/voice", files=_clip())
        assert r.status_code == 409 and r.json()["detail"] == "a clip is already being transcribed"
    finally:
        gate.set()
        t.join(10)
    assert first["r"].status_code == 200
    assert len(proc.writes) == 2


def test_voice_not_running_409(client):
    client.app.state.transcriber = FakeTranscriber("ciao")
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 409 and r.json()["detail"] == "the operator is not running"


def test_voice_send_without_2b_is_not_running(client):
    """The conftest settings have no setup 2b: Start is refused and voice answers as for a
    stopped Operator."""
    assert client.app.state.settings.operator_os_user is None
    assert client.post("/api/workflows/flow/operator/start").status_code == 409
    client.app.state.transcriber = FakeTranscriber("ciao")
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 409 and r.json()["detail"] == "the operator is not running"


def test_voice_operator_token_403(client, operator, proc):
    assert operator.post("/api/workflows/flow/operator/voice", files=_clip()).status_code == 403


@pytest.mark.parametrize(
    "error,status",
    [
        (TranscribeTimeout("transcriber timed out"), 504),
        (TranscribeError("transcriber failed: boom"), 502),
        (TranscribeError("transcriber failed: Connection timed out"), 502),
    ],
)
def test_voice_transcribe_errors(client, proc, error, status):
    client.app.state.transcriber = FakeTranscriber(error=error)
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == status
    assert proc.writes == []
    assert list(_voice_dir(client).iterdir()) == []


def test_voice_temp_file_deleted_on_success_and_error(client, proc):
    t = FakeTranscriber("ok")
    client.app.state.transcriber = t
    assert client.post("/api/workflows/flow/operator/voice", files=_clip()).status_code == 200
    assert t.paths and not t.paths[0].exists()
    assert list(_voice_dir(client).iterdir()) == []
    client.app.state.transcriber = FakeTranscriber(error=TranscribeError("transcriber failed: x"))
    assert client.post("/api/workflows/flow/operator/voice", files=_clip()).status_code == 502
    assert list(_voice_dir(client).iterdir()) == []


def test_voice_dir_is_private(client):
    assert _voice_dir(client).stat().st_mode & 0o777 == 0o700


def test_voice_temp_file_is_private(client, proc):
    seen = {}

    class Spy(FakeTranscriber):
        async def transcribe(self, path):
            seen["mode"] = path.stat().st_mode & 0o777
            return "x"

    client.app.state.transcriber = Spy()
    client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert seen["mode"] == 0o600


def test_key_digit_and_esc(client, proc):
    for key in ("1", "9", "esc"):
        assert client.post("/api/workflows/flow/operator/key", json={"key": key}).status_code == 204
    assert proc.writes == [b"1", b"9", b"\x1b"]


@pytest.mark.parametrize("key", ["0", "10", "a", "", "enter", "\x03"])
def test_key_rejects_other_422(client, proc, key):
    assert client.post("/api/workflows/flow/operator/key", json={"key": key}).status_code == 422
    assert proc.writes == []


def test_key_not_running_409(client):
    assert client.post("/api/workflows/flow/operator/key", json={"key": "1"}).status_code == 409


def test_key_operator_token_403(client, operator, proc):
    assert operator.post("/api/workflows/flow/operator/key", json={"key": "1"}).status_code == 403
    assert proc.writes == []


def test_voice_slot_released_after_502(client, proc):
    client.app.state.transcriber = FakeTranscriber(error=TranscribeError("transcriber failed: x"))
    assert client.post("/api/workflows/flow/operator/voice", files=_clip()).status_code == 502
    client.app.state.transcriber = FakeTranscriber("ok")
    assert client.post("/api/workflows/flow/operator/voice", files=_clip()).status_code == 200


def test_voice_missing_audio_field_422(client, proc):
    client.app.state.transcriber = FakeTranscriber()
    r = client.post("/api/workflows/flow/operator/voice", files={"other": ("a.webm", b"x", "audio/webm")})
    assert r.status_code == 422
    assert proc.writes == []


def test_voice_upload_closed_on_error(client, proc, monkeypatch):
    from starlette.datastructures import UploadFile

    closed = []
    real = UploadFile.close

    async def spy(self):
        closed.append(self.filename)
        await real(self)

    monkeypatch.setattr(UploadFile, "close", spy)
    client.app.state.transcriber = FakeTranscriber(error=TranscribeError("transcriber failed: x"))
    assert client.post("/api/workflows/flow/operator/voice", files=_clip()).status_code == 502
    assert closed == ["clip.webm"]
    assert client.post("/api/workflows/flow/operator/voice", files=_clip(name="a.exe", kind="x/y")).status_code == 415
    assert closed == ["clip.webm", "a.exe"]


def test_voice_and_key_note_owner_cause(client, proc):
    client.app.state.transcriber = FakeTranscriber("ciao")
    replies = client.app.state.replies
    assert client.post("/api/workflows/flow/operator/voice", files=_clip()).status_code == 200
    assert replies.pending_causes("flow") == {"owner"}


def test_key_notes_owner_cause(client, proc):
    replies = client.app.state.replies
    assert client.post("/api/workflows/flow/operator/key", json={"key": "1"}).status_code == 204
    assert replies.pending_causes("flow") == {"owner"}


def test_voice_empty_transcript_notes_no_cause(client, proc):
    client.app.state.transcriber = FakeTranscriber("")
    client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert not client.app.state.replies.pending_causes("flow")


def test_voice_dir_is_0700_even_when_it_existed(settings):
    from fastapi.testclient import TestClient
    from app.main import create_app
    d = settings.tokens_dir / "voice"
    d.mkdir(parents=True, mode=0o775)
    d.chmod(0o775)
    with TestClient(create_app(settings)):
        assert d.stat().st_mode & 0o777 == 0o700


def test_voice_pastes_then_enter_as_two_writes(client, proc):
    client.app.state.transcriber = FakeTranscriber("ciao")
    assert client.post("/api/workflows/flow/operator/voice", files=_clip()).status_code == 200
    assert proc.writes == [b"\x1b[200~ciao\x1b[201~", b"\r"]


def test_voice_operator_gone_after_transcribing_409(client, proc):
    t = FakeTranscriber("ciao")
    real = t.transcribe

    async def gone(path):
        text = await real(path)
        client.app.state.operator.process = lambda slug: None
        return text

    t.transcribe = gone
    client.app.state.transcriber = t
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 409
    assert r.json()["detail"] == "the operator is not running"
    assert proc.writes == []


def test_voice_operator_replaced_after_transcribing_409(client, proc):
    t = FakeTranscriber("ciao")
    real = t.transcribe
    other = FakeProc()

    async def swapped(path):
        text = await real(path)
        client.app.state.operator.process = lambda slug: other
        return text

    t.transcribe = swapped
    client.app.state.transcriber = t
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 409
    assert proc.writes == [] and other.writes == []


def test_send_key_runs_on_the_event_loop():
    import inspect
    from app.api.voice import send_key

    assert inspect.iscoroutinefunction(send_key)


def test_key_409_when_the_operator_has_no_menus(client, proc):
    from types import SimpleNamespace

    client.app.state.operator.session_for("flow").agent = SimpleNamespace(has_menus=False)
    r = client.post("/api/workflows/flow/operator/key", json={"key": "1"})
    assert r.status_code == 409
    assert r.json()["detail"] == "this Operator has no menus"
    assert proc.writes == []


@pytest.fixture
def opencode_client(tmp_path, fake_log, monkeypatch):
    c = _opencode_app(_opencode_settings(tmp_path, monkeypatch))
    c.app.state.transcriber = FakeTranscriber("hello from the fake transcriber")
    yield c
    c.__exit__(None, None, None)


def _opencode_voice(c):
    return c.post("/api/workflows/wf/operator/voice", files=_clip())


def test_voice_goes_to_opencode_as_prompt(opencode_client, fake_log):
    _opencode_start(opencode_client)
    r = _opencode_voice(opencode_client)
    assert r.status_code == 200 and r.json()["text"] == "hello from the fake transcriber"
    req = wait_for_request(fake_log, "/prompt")
    assert req["body"]["text"] == "hello from the fake transcriber"
    assert opencode_client.app.state.replies.pending_causes("wf") == {"owner"}


def test_menu_keys_refused_for_opencode(opencode_client):
    _opencode_start(opencode_client)
    r = opencode_client.post("/api/workflows/wf/operator/key", json={"key": "1"})
    assert r.status_code == 409 and "this Operator has no menus" in r.text


def test_voice_opencode_refusal_is_502_and_notes_no_cause(opencode_client, monkeypatch):
    from app.operator.agents.opencode_client import OpenCodeError

    _opencode_start(opencode_client)

    async def refuse(sid, text):
        raise OpenCodeError("HTTP 503")

    st = opencode_client.app.state.operator.session_for("wf").launched.state
    monkeypatch.setattr(st.client, "prompt", refuse)
    r = _opencode_voice(opencode_client)
    assert r.status_code == 502
    assert opencode_client.app.state.replies.pending_causes("wf") == set()


def test_voice_opencode_restarted_during_send_409(opencode_client, monkeypatch):
    _opencode_start(opencode_client)
    st = opencode_client.app.state.operator.session_for("wf").launched.state
    real = st.client.prompt

    async def prompt_then_restart(sid, text):
        await real(sid, text)
        opencode_client.app.state.operator.process = lambda slug: None  # the session went away

    monkeypatch.setattr(st.client, "prompt", prompt_then_restart)
    r = _opencode_voice(opencode_client)
    assert r.status_code == 409 and r.json()["detail"] == "the operator is not running"
    assert opencode_client.app.state.replies.pending_causes("wf") == set()


def test_voice_claude_restart_after_the_final_write_still_200(client, proc):
    t = FakeTranscriber("ciao")
    client.app.state.transcriber = t
    real = proc.write

    def write_then_restart(data):
        real(data)
        if data == b"\r":
            client.app.state.operator.process = lambda slug: None

    proc.write = write_then_restart
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 200 and proc.writes[-1] == b"\r"


@pytest.fixture
def codex_client(tmp_path, monkeypatch):
    import test_operator_codex_api as cx

    log = tmp_path / "codex.log"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # the fake keeps its threads under $HOME/.codex
    c = cx._app(cx.make_settings(tmp_path, monkeypatch))
    c.app.state.transcriber = FakeTranscriber("hello from the fake transcriber")
    c.fake_log = log
    yield c
    c.__exit__(None, None, None)
    cx._wait(lambda: cx.started_by_this_test(log) == [], timeout=5)


def test_codex_voice_send_reaches_the_thread(codex_client):
    import test_operator_codex_api as cx

    tid = cx._start(codex_client)["session_id"]
    r = codex_client.post("/api/workflows/wf/operator/voice", files=_clip())
    assert r.status_code == 200 and r.json()["text"] == "hello from the fake transcriber"
    starts = cx._calls(codex_client.fake_log, "turn/start")
    assert [(p["threadId"], cx._input(p)) for p in starts] == [(tid, "hello from the fake transcriber")]
    got = cx.wait_replies(codex_client, 1)
    assert got[0]["text"] == "echo: hello from the fake transcriber" and got[0]["causes"] == ["owner"]
    codex_client.post("/api/workflows/wf/operator/stop")


def test_voice_codex_refusal_is_502_and_notes_no_cause(codex_client):
    from app.operator.agents.codex_client import CodexError
    import test_operator_codex_api as cx

    cx._start(codex_client)
    st = codex_client.app.state.operator.session_for("wf").launched.state

    async def refuse(method, params):
        raise CodexError("the Codex connection closed")

    st.client.call = refuse
    try:
        r = codex_client.post("/api/workflows/wf/operator/voice", files=_clip())
    finally:
        del st.client.call  # the class's own again
    assert r.status_code == 502
    assert codex_client.app.state.replies.pending_causes("wf") == set()
    codex_client.post("/api/workflows/wf/operator/stop")


# --- gesture commands (canvas-gestures plan, Task 1) ------------------------------------------

TAB = "tab-voice-aaaaaaaaaa"
TAB_2 = "tab-voice-bbbbbbbbbb"


def _desktop_poll(client, tab=TAB, slug="flow"):
    r = client.post(f"/api/workflows/{slug}/canvas-gestures/{tab}/poll")
    assert r.status_code == 200, r.text
    return r.json()["command"]


def _voice_answered(client, status="active", tab=TAB, slug="flow"):
    """Post a clip while a desktop tab polls and answers the command it gets: (response, command)."""
    out = {}
    t = threading.Thread(target=lambda: out.update(r=client.post(f"/api/workflows/{slug}/operator/voice",
                                                                 files=_clip())))
    t.start()
    cmd = None
    end = time.monotonic() + 10
    while cmd is None and time.monotonic() < end and t.is_alive():
        cmd = _desktop_poll(client, tab, slug)
    if cmd is not None:
        assert client.post(f"/api/workflows/{slug}/canvas-gestures/{tab}/ack",
                           json={"id": cmd["id"], "status": status}).status_code == 204
    t.join(10)
    return out["r"], cmd


def test_gesture_start_works_with_the_operator_stopped(client):
    assert client.app.state.operator.process("flow") is None
    client.app.state.transcriber = FakeTranscriber("Start gestures.")
    _desktop_poll(client)
    r, cmd = _voice_answered(client)
    assert cmd["action"] == "start"
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "Start gestures.", "gesture": {"action": "start", "status": "active"}}
    assert list(_voice_dir(client).iterdir()) == []
    assert not client.app.state.replies.pending_causes("flow")


def test_gesture_stop_reports_the_desktop_status(client):
    client.app.state.transcriber = FakeTranscriber("stop gestures")
    _desktop_poll(client)
    r, cmd = _voice_answered(client, status="stopped")
    assert cmd["action"] == "stop"
    assert r.json()["gesture"] == {"action": "stop", "status": "stopped"}


def test_gesture_permission_required_is_reported(client):
    client.app.state.transcriber = FakeTranscriber("start gestures")
    _desktop_poll(client)
    r, _ = _voice_answered(client, status="permission_required")
    assert r.status_code == 200 and r.json()["gesture"] == {"action": "start", "status": "permission_required"}


@pytest.mark.parametrize("status", ["tracking_failed", "tracking_slow"])
def test_gesture_tracking_statuses_reach_the_phone(client, status):
    client.app.state.transcriber = FakeTranscriber("start gestures")
    _desktop_poll(client)
    r, _ = _voice_answered(client, status=status)
    assert r.status_code == 200 and r.json()["gesture"] == {"action": "start", "status": status}


def test_gesture_never_reaches_the_operator(client, proc):
    client.app.state.transcriber = FakeTranscriber("START GESTURES")
    _desktop_poll(client)
    r, _ = _voice_answered(client)
    assert r.status_code == 200 and r.json()["gesture"]["status"] == "active"
    assert proc.writes == []
    assert not client.app.state.replies.pending_causes("flow")


def test_gesture_works_when_the_operator_restarts_during_transcription(client, proc):
    t = FakeTranscriber("stop gestures")
    real = t.transcribe

    async def gone(path):
        text = await real(path)
        client.app.state.operator.process = lambda slug: None
        return text

    t.transcribe = gone
    client.app.state.transcriber = t
    _desktop_poll(client)
    r, _ = _voice_answered(client, status="stopped")
    assert r.status_code == 200 and r.json()["gesture"]["status"] == "stopped"
    assert proc.writes == []


def test_gesture_with_no_desktop_tab_409(client, proc):
    from app.api.canvas_gestures import NO_TAB

    client.app.state.transcriber = FakeTranscriber("start gestures")
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 409 and r.json()["detail"] == NO_TAB
    assert proc.writes == []
    assert _desktop_poll(client) is None  # nothing was queued for a tab that opens later
    assert list(_voice_dir(client).iterdir()) == []
    # The busy slot is free again: the next clip is dictation for the Operator.
    client.app.state.transcriber = FakeTranscriber("ciao")
    assert client.post("/api/workflows/flow/operator/voice", files=_clip()).status_code == 200
    assert proc.writes == [b"\x1b[200~ciao\x1b[201~", b"\r"]


def test_gesture_with_two_desktop_tabs_409_and_neither_starts(client):
    from app.api.canvas_gestures import AMBIGUOUS

    client.app.state.transcriber = FakeTranscriber("Start gestures!")
    _desktop_poll(client, TAB)
    _desktop_poll(client, TAB_2)
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 409 and r.json()["detail"] == AMBIGUOUS
    assert _desktop_poll(client, TAB) is None and _desktop_poll(client, TAB_2) is None


def test_gesture_goes_to_this_workflows_tab_only(client):
    client.app.state.transcriber = FakeTranscriber("start gestures")
    _desktop_poll(client, TAB_2, slug="other")
    _desktop_poll(client, TAB)
    r, cmd = _voice_answered(client)
    assert r.status_code == 200
    assert _desktop_poll(client, TAB_2, slug="other") is None


def test_gesture_from_an_allowed_phone_reaches_this_machines_tab(client, allowed_remote):
    client.app.state.transcriber = FakeTranscriber("start gestures")
    _desktop_poll(client)
    out = {}
    t = threading.Thread(target=lambda: out.update(r=allowed_remote.post("/api/workflows/flow/operator/voice",
                                                                         files=_clip())))
    t.start()
    cmd = None
    end = time.monotonic() + 10
    while cmd is None and time.monotonic() < end and t.is_alive():
        cmd = _desktop_poll(client)
    assert client.post(f"/api/workflows/flow/canvas-gestures/{TAB}/ack",
                       json={"id": cmd["id"], "status": "active"}).status_code == 204
    t.join(10)
    assert out["r"].status_code == 200 and out["r"].json()["gesture"]["status"] == "active"


def test_dictation_with_the_words_still_goes_to_the_operator(client, proc):
    client.app.state.transcriber = FakeTranscriber("please start gestures now")
    _desktop_poll(client)
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 200 and r.json() == {"text": "please start gestures now"}
    assert proc.writes == [b"\x1b[200~please start gestures now\x1b[201~", b"\r"]
    assert _desktop_poll(client) is None


def test_dictation_needs_the_process_that_was_live_at_upload(client):
    """Started while the clip was transcribed: the clip was not for that process."""
    p = FakeProc()
    t = FakeTranscriber("ciao")
    real = t.transcribe

    async def started(path):
        text = await real(path)
        client.app.state.operator.process = lambda slug: p
        return text

    t.transcribe = started
    client.app.state.transcriber = t
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 409 and r.json()["detail"] == "the operator is not running"
    assert p.writes == []


class SeqTranscriber(FakeTranscriber):
    """Each clip gets the next text."""

    def __init__(self, *texts):
        super().__init__()
        self.texts = list(texts)

    async def transcribe(self, path):
        assert path.is_file()
        self.paths.append(path)
        return self.texts.pop(0)


def _post_in_thread(client, out, key):
    t = threading.Thread(target=lambda: out.update({key: client.post("/api/workflows/flow/operator/voice",
                                                                     files=_clip())}))
    t.start()
    return t


def _until(check, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if (got := check()):
            return got
    raise AssertionError("timed out")


def test_stop_clip_cancels_a_start_the_tab_has_not_picked_up(client):
    from app.api.canvas_gestures import REPLACED

    broker = client.app.state.canvas_gestures
    client.app.state.transcriber = SeqTranscriber("start gestures", "stop gestures")
    _desktop_poll(client)  # the tab is there; it does not poll again until the stop is answered
    out = {}
    t = _post_in_thread(client, out, "start")
    _until(lambda: broker.waiting("flow", TAB) == "start")
    # The busy slot was freed once the start was transcribed: the stop clip gets through.
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "stop gestures", "gesture": {"action": "stop", "status": "stopped"}}
    t.join(10)
    assert out["start"].status_code == 409 and out["start"].json()["detail"] == REPLACED
    assert _desktop_poll(client) is None  # the start never reaches the tab
    assert list(_voice_dir(client).iterdir()) == []
    assert client.app.state.voice_busy == set()


def test_stop_clip_replaces_a_picked_up_start(client):
    from app.api.canvas_gestures import REPLACED

    client.app.state.transcriber = SeqTranscriber("start gestures", "stop gestures")
    _desktop_poll(client)
    out = {}
    t1 = _post_in_thread(client, out, "start")
    start = _until(lambda: _desktop_poll(client))
    assert start["action"] == "start"  # picked up, not answered: the camera may be coming on
    t2 = _post_in_thread(client, out, "stop")
    stop = _until(lambda: (c := _desktop_poll(client)) and c["action"] == "stop" and c)
    assert client.post(f"/api/workflows/flow/canvas-gestures/{TAB}/ack",
                       json={"id": stop["id"], "status": "stopped"}).status_code == 204
    t1.join(10)
    t2.join(10)
    assert out["start"].status_code == 409 and out["start"].json()["detail"] == REPLACED
    assert out["stop"].status_code == 200
    assert out["stop"].json()["gesture"] == {"action": "stop", "status": "stopped"}
    assert client.app.state.voice_busy == set()


def test_a_slow_gesture_does_not_free_a_later_clips_slot(client, proc):
    """The gesture request freed its slot early; when it ends it must not free the next clip's."""
    gate, entered = threading.Event(), threading.Event()
    broker = client.app.state.canvas_gestures
    broker.ack_wait = 0.3
    texts = ["start gestures", "ciao"]

    class Mixed(FakeTranscriber):
        async def transcribe(self, path):
            text = texts.pop(0)
            if text == "ciao":
                entered.set()
                import asyncio
                await asyncio.get_running_loop().run_in_executor(None, gate.wait, 10)
            return text

    client.app.state.transcriber = Mixed()
    _desktop_poll(client)
    out = {}
    t1 = _post_in_thread(client, out, "gesture")
    _until(lambda: broker.waiting("flow", TAB) == "start")
    t2 = _post_in_thread(client, out, "dictation")
    try:
        assert entered.wait(10)
        t1.join(10)  # the gesture times out (504) while the dictation is still transcribing
        assert out["gesture"].status_code == 504
        assert "flow" in client.app.state.voice_busy
    finally:
        gate.set()
        t2.join(10)
    assert out["dictation"].status_code == 200


def test_transcribe_returns_the_text_and_sends_nothing(client, proc):
    client.app.state.transcriber = FakeTranscriber("ciao mondo")
    r = client.post("/api/voice/transcribe", files=_clip())
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "ciao mondo"}
    assert proc.writes == []
    assert client.app.state.voice_busy == set()


def test_transcribe_works_with_no_operator_running(client):
    client.app.state.transcriber = FakeTranscriber("ciao")
    r = client.post("/api/voice/transcribe", files=_clip())
    assert r.status_code == 200 and r.json() == {"text": "ciao"}


def test_transcribe_is_owner_only(client, operator):
    client.app.state.transcriber = FakeTranscriber()
    assert operator.post("/api/voice/transcribe", files=_clip()).status_code == 403


def test_transcribe_refuses_a_second_clip_while_one_runs(client):
    gate, entered = threading.Event(), threading.Event()
    client.app.state.transcriber = FakeTranscriber(gate=gate, entered=entered)
    first = {}
    t = threading.Thread(target=lambda: first.update(r=client.post("/api/voice/transcribe", files=_clip())))
    t.start()
    try:
        assert entered.wait(10)
        r = client.post("/api/voice/transcribe", files=_clip())
        assert r.status_code == 409 and r.json()["detail"] == "a clip is already being transcribed"
    finally:
        gate.set()
        t.join(10)
    assert first["r"].status_code == 200


def test_transcribe_slot_is_not_a_workflow_named_transcribe(client):
    gate, entered = threading.Event(), threading.Event()
    client.app.state.transcriber = FakeTranscriber("ok", gate=gate, entered=entered)
    client.app.state.voice_busy.add("transcribe")  # a clip for the workflow "transcribe" is running
    first = {}
    t = threading.Thread(target=lambda: first.update(r=client.post("/api/voice/transcribe", files=_clip())))
    t.start()
    try:
        assert entered.wait(10)
        assert client.app.state.voice_busy == {"transcribe", "/transcribe"}
    finally:
        gate.set()
        t.join(10)
    assert first["r"].status_code == 200
    assert client.app.state.voice_busy == {"transcribe"}


def test_transcribe_keeps_the_limits(client):
    client.app.state.transcriber = FakeTranscriber()
    assert client.post("/api/voice/transcribe", files=_clip(size=10 * 1024 * 1024 + 1)).status_code == 413
    assert client.post("/api/voice/transcribe", files=_clip(name="a.txt", kind="text/plain")).status_code == 415
    assert client.post("/api/voice/transcribe", files={"other": ("a.webm", b"x", "audio/webm")}).status_code == 422
    assert not client.app.state.transcriber.paths
    assert list(_voice_dir(client).iterdir()) == []


def test_transcribe_deletes_the_clip_file_on_failure(client):
    client.app.state.transcriber = FakeTranscriber(error=TranscribeError("transcriber failed: x"))
    assert client.post("/api/voice/transcribe", files=_clip()).status_code == 502
    assert list(_voice_dir(client).iterdir()) == []
    client.app.state.transcriber = FakeTranscriber("ok")
    assert client.post("/api/voice/transcribe", files=_clip()).status_code == 200


# --- reviewed text (mobile app backend, Task 3) -----------------------------------------------

def _text(client, text, slug="flow"):
    return client.post(f"/api/workflows/{slug}/operator/text", json={"text": text})


def test_text_is_pasted_with_enter(client, proc):
    r = _text(client, "ciao")
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "ciao"}
    assert proc.writes == [paste_bytes("ciao"), b"\r"]


def test_text_strips_escapes_and_control_characters(client, proc):
    r = _text(client, "a\x1b[201~b\x03")
    assert r.status_code == 200, r.text
    assert proc.writes == [paste_bytes("a\x1b[201~b\x03"), b"\r"]
    pasted = proc.writes[0]
    assert pasted.startswith(b"\x1b[200~") and pasted.endswith(b"\x1b[201~")
    inner = pasted[len(b"\x1b[200~"):-len(b"\x1b[201~")]
    assert b"\x1b" not in inner and b"\x03" not in inner


@pytest.mark.parametrize("text", ["", " ", "\n\t  \n", "\x1b", "\x1b\x03 \x7f\x9b"])
def test_text_empty_or_blank_is_422(client, proc, text):
    assert _text(client, text).status_code == 422
    assert proc.writes == []


def test_text_missing_field_is_422(client, proc):
    assert client.post("/api/workflows/flow/operator/text", json={}).status_code == 422


def test_text_over_20000_characters_is_413(client, proc):
    assert _text(client, "a" * 20_001).status_code == 413
    assert proc.writes == []
    assert _text(client, "a" * 20_000).status_code == 200


def test_text_length_counts_characters_and_is_checked_first(client):
    # No operator is running: the length refusal still comes before the 409.
    assert _text(client, "è" * 20_001).status_code == 413
    assert _text(client, "ok").status_code == 409


def test_text_with_no_operator_is_409(client):
    r = _text(client, "ciao")
    assert r.status_code == 409 and r.json()["detail"] == "the operator is not running"


def test_text_is_owner_only(client, operator, proc):
    assert operator.post("/api/workflows/flow/operator/text", json={"text": "ciao"}).status_code == 403
    assert proc.writes == []


def test_text_that_is_a_gesture_command_reaches_the_canvas_not_the_operator(client, proc):
    _desktop_poll(client)
    out = {}
    t = threading.Thread(target=lambda: out.update(r=_text(client, "START GESTURES")))
    t.start()
    cmd = None
    end = time.monotonic() + 10
    while cmd is None and time.monotonic() < end and t.is_alive():
        cmd = _desktop_poll(client)
    assert cmd is not None
    assert client.post(f"/api/workflows/flow/canvas-gestures/{TAB}/ack",
                       json={"id": cmd["id"], "status": "active"}).status_code == 204
    t.join(10)
    assert out["r"].status_code == 200 and out["r"].json()["gesture"]["status"] == "active"
    assert proc.writes == []
    assert not client.app.state.replies.pending_causes("flow")


def test_text_notes_the_owner_as_the_cause(client, proc):
    assert _text(client, "ciao").status_code == 200
    assert client.app.state.replies.pending_causes("flow") == {"owner"}


def test_text_is_sent_as_given_not_stripped(client, proc):
    r = _text(client, "  ciao \n")
    assert r.json() == {"text": "  ciao \n"}


def test_two_concurrent_text_sends_to_one_workflow_do_not_interleave(client, proc):
    out = {}

    def post(key, text):
        out[key] = _text(client, text)

    ts = [threading.Thread(target=post, args=(k, k)) for k in ("A", "B")]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert out["A"].status_code == 200 and out["B"].status_code == 200
    assert proc.writes in (
        [paste_bytes("A"), b"\r", paste_bytes("B"), b"\r"],
        [paste_bytes("B"), b"\r", paste_bytes("A"), b"\r"],
    )


class _GatedAgent:
    """Holds a send open until the gate is set (waiting off the event loop, like FakeTranscriber)."""

    writes_to_pane = True

    def __init__(self, gate, entered):
        self.gate, self.entered = gate, entered

    async def send_text(self, launched, proc, text):
        import asyncio
        self.entered.set()
        await asyncio.get_running_loop().run_in_executor(None, self.gate.wait, 10)
        proc.write(text.encode())


def test_text_sends_to_different_workflows_do_not_wait_for_each_other(client, proc):
    from types import SimpleNamespace

    from app.operator.agents.base import Launched

    gate, entered = threading.Event(), threading.Event()
    slow = FakeProc()
    slow_session = SimpleNamespace(agent=_GatedAgent(gate, entered), launched=Launched(proc=slow, session_id=None, files=[]))
    fast_proc, fast_session = client.app.state.operator.process, client.app.state.operator.session_for
    client.app.state.operator.process = lambda slug: slow if slug == "slow" else fast_proc(slug)
    client.app.state.operator.session_for = lambda slug: slow_session if slug == "slow" else fast_session(slug)
    out = {}
    t = threading.Thread(target=lambda: out.update(r=_text(client, "held", slug="slow")))
    t.start()
    try:
        assert entered.wait(10)
        r = _text(client, "ciao")  # "flow" while "slow" is mid-send
        assert r.status_code == 200
        assert proc.writes == [paste_bytes("ciao"), b"\r"]
        assert slow.writes == []
    finally:
        gate.set()
        t.join(10)
    assert out["r"].status_code == 200 and slow.writes == [b"held"]
