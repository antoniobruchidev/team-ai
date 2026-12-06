import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.voice.service_client import ServiceTranscriber
from app.voice.transcriber import TranscribeError, TranscribeTimeout, Transcriber

URL = "http://127.0.0.1:7390"


@pytest.fixture
def clip(tmp_path):
    p = tmp_path / "clip.webm"
    p.write_bytes(b"fake-audio-bytes")
    return p


def _make(settings, handler, token="s3cret-token"):
    s = settings.model_copy(update={"voice_service_url": URL, "voice_service_token": token})
    return ServiceTranscriber(s, transport=httpx.MockTransport(handler))


async def test_posts_the_clip_and_returns_the_text(settings, clip):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"], seen["url"] = request.method, str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["ctype"] = request.headers.get("content-type", "")
        seen["body"] = request.read()
        return httpx.Response(200, json={"text": " ciao  "})

    t = _make(settings, handler)
    assert await t.transcribe(clip) == "ciao"
    await t.aclose()
    assert seen["method"] == "POST"
    assert seen["url"] == f"{URL}/v1/audio/transcriptions"
    assert seen["auth"] == "Bearer s3cret-token"
    assert seen["ctype"].startswith("multipart/form-data")
    body = seen["body"]
    assert b'name="file"' in body and b"fake-audio-bytes" in body
    assert b'name="response_format"' in body and b"json" in body
    assert b'name="language"' not in body


async def test_no_token_sends_no_authorization_header(settings, clip):
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"text": "x"})

    t = _make(settings, handler, token="")
    assert await t.transcribe(clip) == "x"
    assert seen["auth"] is None
    await t.aclose()


@pytest.mark.parametrize("status", [401, 500])
async def test_a_non_200_answer_is_a_transcribe_error(settings, clip, status):
    t = _make(settings, lambda r: httpx.Response(status, text="secret body detail"))
    with pytest.raises(TranscribeError) as e:
        await t.transcribe(clip)
    assert str(status) in str(e.value)
    assert "secret body detail" not in str(e.value)
    assert "s3cret-token" not in str(e.value)
    await t.aclose()


async def test_a_body_that_is_not_json_is_a_transcribe_error(settings, clip):
    t = _make(settings, lambda r: httpx.Response(200, text="not json"))
    with pytest.raises(TranscribeError):
        await t.transcribe(clip)
    await t.aclose()


async def test_a_json_body_without_text_is_a_transcribe_error(settings, clip):
    t = _make(settings, lambda r: httpx.Response(200, json={"nope": 1}))
    with pytest.raises(TranscribeError):
        await t.transcribe(clip)
    await t.aclose()


async def test_a_timeout_is_a_transcribe_timeout(settings, clip):
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    t = _make(settings, handler)
    with pytest.raises(TranscribeTimeout):
        await t.transcribe(clip)
    await t.aclose()


async def test_a_refused_connection_is_a_transcribe_error(settings, clip):
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    t = _make(settings, handler)
    with pytest.raises(TranscribeError) as e:
        await t.transcribe(clip)
    assert not isinstance(e.value, TranscribeTimeout)
    await t.aclose()


@pytest.mark.parametrize("url", ["ftp://x", "127.0.0.1:7390", ""])
def test_the_url_must_be_http(settings, url):
    s = settings.model_copy(update={"voice_service_url": url})
    with pytest.raises(ValueError):
        ServiceTranscriber(s)


def test_app_uses_the_service_when_a_url_is_set(settings):
    s = settings.model_copy(update={"voice_service_url": URL})
    with TestClient(create_app(s)) as c:
        assert isinstance(c.app.state.transcriber, ServiceTranscriber)


def test_app_uses_the_local_worker_without_a_url(settings):
    with TestClient(create_app(settings)) as c:
        assert isinstance(c.app.state.transcriber, Transcriber)
