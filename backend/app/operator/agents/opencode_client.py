"""Small httpx client for OpenCode v2.3.0's server API (shapes from its openapi.json)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx


class OpenCodeError(Exception):
    """A non-2xx answer or a connection failure from the OpenCode server. `status` is the
    HTTP status of a non-2xx answer, None for a connection failure."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _items(body: Any) -> list[Any]:
    """`data` is a list on the real API; accept the page form `{items: [...]}` too."""
    data = body.get("data") if isinstance(body, dict) else None
    if isinstance(data, dict):
        data = data.get("items")
    return data if isinstance(data, list) else []


class OpenCodeClient:
    def __init__(self, base_url: str, password: str, http: httpx.AsyncClient | None = None):
        self._http = http or httpx.AsyncClient(
            base_url=base_url, auth=("opencode", password), timeout=10.0
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _send(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            return await self._http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise OpenCodeError(f"{method} {path}: {exc}") from exc

    async def _call(self, method: str, path: str, **kw: Any) -> Any:
        resp = await self._send(method, path, **kw)
        if not resp.is_success:
            raise OpenCodeError(f"{method} {path}: HTTP {resp.status_code}", resp.status_code)
        try:
            return resp.json()
        except ValueError:
            return {}

    async def healthy(self) -> bool:
        try:
            resp = await self._http.get("/api/session")
        except httpx.HTTPError:
            return False
        return resp.status_code == 200

    async def create_session(self, directory: Path, title: str) -> str:
        body = await self._call(
            "POST", "/api/session",
            json={"title": title, "location": {"directory": str(directory)}},
        )
        try:
            return body["data"]["id"]
        except (KeyError, TypeError) as exc:
            raise OpenCodeError("create_session: no session id in response") from exc

    async def session_exists(self, sid: str) -> bool:
        resp = await self._send("GET", f"/api/session/{sid}")
        if resp.status_code == 404:
            return False
        if not resp.is_success:
            raise OpenCodeError(f"GET session: HTTP {resp.status_code}")
        return True

    async def switch_model(self, sid: str, provider: str, model_id: str) -> None:
        await self._call("POST", f"/api/session/{sid}/model",
                         json={"model": {"providerID": provider, "id": model_id}})

    async def synthetic(
        self, sid: str, text: str, description: str, delivery: str, metadata: dict
    ) -> None:
        await self._call(
            "POST", f"/api/session/{sid}/synthetic",
            json={"text": text, "description": description,
                  "delivery": delivery, "metadata": metadata},
        )

    async def prompt(self, sid: str, text: str) -> None:
        await self._call(
            "POST", f"/api/session/{sid}/prompt", json={"text": text, "delivery": "queue"}
        )

    async def active(self) -> set[str]:
        body = await self._call("GET", "/api/session/active")
        data = body.get("data") if isinstance(body, dict) else None
        return set(data) if isinstance(data, dict) else set()

    async def last_assistant_text(self, sid: str) -> tuple[str, str] | None:
        body = await self._call(
            "GET", f"/api/session/{sid}/message",
            params={"type": "assistant", "order": "desc", "limit": "1"},
        )
        for msg in _items(body):
            if msg.get("type") != "assistant":
                continue
            text = "".join(
                p.get("text", "") for p in msg.get("content") or []
                if p.get("type") == "text"
            )
            return msg["id"], text
        return None

    async def messages(self, sid: str, *, order: str, limit: int = 100,
                       cursor: str | None = None) -> tuple[list[dict], str | None]:
        """One page of the session's messages, and the cursor of the next, which may be empty: the
        server names one after every message. A cursor keeps its first page's order; at most 200."""
        where = {"order": order} if cursor is None else {"cursor": cursor}
        body = await self._call("GET", f"/api/session/{sid}/message", params={**where, "limit": str(limit)})
        data = body.get("data") if isinstance(body, dict) else None
        if isinstance(data, dict):
            data = data.get("items")
        if not isinstance(data, list):  # never taken for a session without messages
            raise OpenCodeError("messages: no list in the response")
        after = body.get("cursor")
        after = after.get("next") if isinstance(after, dict) else None
        return [m for m in data if isinstance(m, dict)], after if isinstance(after, str) and after else None

    async def pending_permissions(self, sid: str) -> list[str]:
        body = await self._call("GET", f"/api/session/{sid}/permission")
        return [p["id"] for p in _items(body)]

    async def reject_permission(self, sid: str, request_id: str) -> None:
        await self._call(
            "POST", f"/api/session/{sid}/permission/{request_id}/reply",
            json={"decision": "reject"},
        )
