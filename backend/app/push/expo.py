"""Expo's push service: one POST per 100 messages, tickets back in the order of the messages."""

from __future__ import annotations

import httpx

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
CHUNK = 100


class PushError(Exception):
    """Expo did not take the messages. The text never holds a token or a payload."""


class ExpoPush:
    def __init__(self, client: httpx.AsyncClient | None = None, timeout: float = 10.0) -> None:
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def send(self, messages: list[dict]) -> list[dict]:
        tickets: list[dict] = []
        for i in range(0, len(messages), CHUNK):
            chunk = messages[i:i + CHUNK]
            try:
                resp = await self._client.post(EXPO_PUSH_URL, json=chunk,
                                               headers={"Accept": "application/json"})
            except httpx.HTTPError as e:
                raise PushError(f"push transport error: {type(e).__name__}") from None
            if not resp.is_success:
                raise PushError(f"expo answered {resp.status_code}")
            try:
                data = resp.json()["data"]
            except (ValueError, KeyError, TypeError):
                raise PushError("expo answered with no data") from None
            tickets.extend(data)
        return tickets

    async def aclose(self) -> None:
        await self._client.aclose()
