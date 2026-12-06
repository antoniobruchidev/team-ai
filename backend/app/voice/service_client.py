"""Transcribes clips through the separate transcribe service over HTTP."""
from pathlib import Path

import httpx

from app.config import Settings
from app.voice.transcriber import TranscribeError, TranscribeTimeout


class ServiceTranscriber:
    """Same interface as Transcriber; the clip goes to the service's OpenAI-style endpoint."""

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None):
        url = settings.voice_service_url.strip().rstrip("/")
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError("voice_service_url must start with http:// or https://")
        self._endpoint = f"{url}/v1/audio/transcriptions"
        # The token lives only in the client's headers: never logged, never in an error.
        headers = {"Authorization": f"Bearer {settings.voice_service_token}"} \
            if settings.voice_service_token else {}
        # trust_env=False: a proxy in the backend's environment never carries a clip off the machine.
        self._client = httpx.AsyncClient(
            timeout=settings.voice_timeout_s, headers=headers, transport=transport, trust_env=False)

    async def transcribe(self, path: Path) -> str:
        try:
            with open(path, "rb") as f:
                resp = await self._client.post(
                    self._endpoint, files={"file": (path.name, f)},
                    data={"response_format": "json"})
        except httpx.TimeoutException:
            raise TranscribeTimeout("transcribe service timed out") from None
        except httpx.HTTPError as e:
            raise TranscribeError(
                f"transcribe service unreachable: {type(e).__name__}") from None
        if resp.status_code != 200:
            raise TranscribeError(f"transcribe service answered {resp.status_code}")
        try:
            text = resp.json()["text"]
        except (ValueError, KeyError, TypeError):
            raise TranscribeError("transcribe service sent a malformed reply") from None
        if not isinstance(text, str):
            raise TranscribeError("transcribe service sent a malformed reply")
        return text.strip()

    async def aclose(self) -> None:
        await self._client.aclose()
