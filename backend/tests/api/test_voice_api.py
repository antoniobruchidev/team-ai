import threading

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
    r = client.post("/api/workflows/flow/operator/voice", files=_clip())
    assert r.status_code == 409 and r.json()["detail"] == "the operator is not running"


def test_voice_send_without_2b_is_not_running(client):
    """The conftest settings have no setup 2b: Start is refused and voice answers as for a
    stopped Operator."""
    assert client.app.state.settings.operator_os_user is None
    assert client.post("/api/workflows/flow/operator/start").status_code == 409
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
