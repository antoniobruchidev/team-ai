import asyncio
import sys
from pathlib import Path

import pytest

from app.config import Settings
from app.voice.transcriber import Transcriber, TranscribeError

FAKE = Path(__file__).with_name("fake_worker.py")


def make(timeout=5.0) -> Transcriber:
    return Transcriber(Settings(voice_timeout_s=timeout, voice_load_timeout_s=0.0), argv=[sys.executable, str(FAKE)])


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
    """Like the real library: a forced language is reported as that language."""

    def __init__(self, spoken):
        self.spoken, self.calls = spoken, []

    def transcribe(self, path, language=None):
        self.calls.append(language)
        return iter([_Seg(" ciao"), _Seg(" mondo ")]), _Info(language or self.spoken)


def test_worker_keeps_first_pass_when_expected_language_detected():
    from app.voice.worker import transcribe_clip

    m = _Model("it")
    assert transcribe_clip(m, "p", "it", "en") == "ciao mondo"
    assert m.calls == [None]


def test_worker_keeps_first_pass_when_fallback_language_detected():
    from app.voice.worker import transcribe_clip

    m = _Model("en")
    assert transcribe_clip(m, "p", "it", "en") == "ciao mondo"
    assert m.calls == [None]


def test_worker_reruns_with_fallback_when_other_language_detected():
    from app.voice.worker import transcribe_clip

    m = _Model("fr")
    transcribe_clip(m, "p", "it", "en")
    assert m.calls == [None, "en"]
    m = _Model("fr")
    transcribe_clip(m, "p", "it", None)
    assert m.calls == [None]
    m = _Model("fr")
    transcribe_clip(m, "p", None, "en")  # no expectation: single detect pass
    assert m.calls == [None]


async def test_cancelled_call_kills_worker_and_next_call_gets_own_reply():
    t = make()
    try:
        before = await t.transcribe(Path("pid.wav"))
        task = asyncio.create_task(t.transcribe(Path("sleep.wav")))
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert t._proc is None
        assert await t.transcribe(Path("a.wav")) == "ciao a.wav"
        assert await t.transcribe(Path("pid.wav")) != before
    finally:
        await t.aclose()


@pytest.mark.parametrize("name", ["null.wav", "big.wav"])
async def test_bad_reply_raises_transcribe_error_and_recovers(name):
    t = make()
    try:
        with pytest.raises(TranscribeError):
            await t.transcribe(Path(name))
        assert await t.transcribe(Path("a.wav")) == "ciao a.wav"
    finally:
        await t.aclose()


async def test_stderr_is_drained_while_worker_lives():
    t = make()
    try:
        assert await t.transcribe(Path("noisy.wav")) == "quiet now"
        assert await t.transcribe(Path("a.wav")) == "ciao a.wav"
    finally:
        await t.aclose()


async def test_timeout_error_carries_stderr_tail():
    t = make(timeout=0.5)
    try:
        with pytest.raises(TranscribeError, match="timed out.*stuck loading shard 3"):
            await t.transcribe(Path("hang.wav"))
    finally:
        await t.aclose()


async def test_first_call_gets_load_allowance():
    t = Transcriber(Settings(voice_timeout_s=0.3, voice_load_timeout_s=5.0),
                    argv=[sys.executable, "-c",
                          "import time,json,sys; time.sleep(1)\n"
                          "for l in sys.stdin: print(json.dumps({'text':'ok'}),flush=True)"])
    try:
        assert await t.transcribe(Path("a.wav")) == "ok"
    finally:
        await t.aclose()
