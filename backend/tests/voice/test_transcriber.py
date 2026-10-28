import sys
from pathlib import Path

import pytest

from app.config import Settings
from app.voice.transcriber import Transcriber, TranscribeError

FAKE = Path(__file__).with_name("fake_worker.py")


def make(timeout=5.0) -> Transcriber:
    return Transcriber(Settings(voice_timeout_s=timeout), argv=[sys.executable, str(FAKE)])


async def test_transcribe_returns_text():
    t = make()
    try:
        assert await t.transcribe(Path("/x/a.wav")) == "ciao a.wav"
        assert await t.transcribe(Path("/x/silence.wav")) == ""
    finally:
        await t.aclose()


async def test_worker_started_once_for_two_calls():
    t = make()
    try:
        first = await t.transcribe(Path("pid.wav"))
        second = await t.transcribe(Path("pid.wav"))
        assert first == second
    finally:
        await t.aclose()


async def test_timeout_kills_worker_and_next_call_restarts():
    t = make(timeout=0.2)
    try:
        before = await t.transcribe(Path("pid.wav"))
        with pytest.raises(TranscribeError, match="transcriber timed out"):
            await t.transcribe(Path("sleep.wav"))
        assert t._proc is None
        assert await t.transcribe(Path("pid.wav")) != before
    finally:
        await t.aclose()


async def test_worker_error_raises_with_message():
    t = make()
    try:
        with pytest.raises(TranscribeError) as e:
            await t.transcribe(Path("error.wav"))
        assert str(e.value) == "transcriber failed: RuntimeError: bad audio"
        assert await t.transcribe(Path("a.wav")) == "ciao a.wav"  # worker stays up
    finally:
        await t.aclose()


async def test_worker_exit_raises_and_restarts():
    t = make()
    try:
        with pytest.raises(TranscribeError, match="transcriber failed: boom: out of memory"):
            await t.transcribe(Path("die.wav"))
        assert await t.transcribe(Path("a.wav")) == "ciao a.wav"
    finally:
        await t.aclose()


class _Seg:
    def __init__(self, text):
        self.text = text


class _Info:
    def __init__(self, language):
        self.language = language


class _Model:
    def __init__(self, detected):
        self.detected, self.calls = detected, []

    def transcribe(self, path, language=None):
        self.calls.append(language)
        return iter([_Seg(" ciao"), _Seg(" mondo ")]), _Info(self.detected if language == "it" else language)


def test_worker_language_rule():
    from app.voice.worker import transcribe_clip

    m = _Model("it")
    assert transcribe_clip(m, "p", "it", "en") == "ciao mondo"
    assert m.calls == ["it"]
    m = _Model("fr")
    transcribe_clip(m, "p", "it", "en")
    assert m.calls == ["it", "en"]
    m = _Model("fr")
    transcribe_clip(m, "p", "it", None)
    assert m.calls == ["it"]
