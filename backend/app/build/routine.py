"""Fires a claude.ai/code Routine over HTTP (experimental Anthropic API)."""
import json
import re

import httpx

from app.config import Settings
from app.github.service import GitHubError, _clean_token
from app.tokens import _write_secret

# Recheck against https://platform.claude.com/docs/en/api/claude-code/routines-fire (experimental API).
ROUTINE_API_VERSION = "2026-10-21"

_ID = re.compile(r"^trig_[A-Za-z0-9_-]{1,100}$")


class RoutineRefused(Exception):
    """The fire definitely started nothing."""


class RoutineUnknown(Exception):
    """The fire may have started a session."""


class RoutineService:
    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None):
        self._settings = settings
        self._transport = transport

    @property
    def _file(self):
        return self._settings.tokens_dir / "routine.json"

    def _load(self) -> dict | None:
        try:
            data = json.loads(self._file.read_text())
        except (OSError, ValueError):
            return None
        if isinstance(data, dict) and isinstance(data.get("routine_id"), str) and isinstance(data.get("token"), str):
            return data
        return None

    def status(self) -> dict:
        data = self._load()
        return {"configured": data is not None, "routine_id": data["routine_id"] if data else None}

    def configure(self, routine_id: str, token: str) -> dict:
        routine_id = routine_id.strip()
        if not _ID.match(routine_id):
            raise ValueError("routine id must look like trig_...")
        try:
            token = _clean_token(token)
        except GitHubError:
            raise ValueError("token has invalid characters") from None
        _write_secret(self._file, json.dumps({"routine_id": routine_id, "token": token}))
        return self.status()

    def forget(self) -> None:
        self._file.unlink(missing_ok=True)

    async def fire(self, text: str) -> str:
        data = self._load()
        if data is None:
            raise RoutineRefused("routine is not configured")
        url = f"{self._settings.routine_api_base}/v1/claude_code/routines/{data['routine_id']}/fire"
        headers = {"Authorization": f"Bearer {data['token']}", "anthropic-version": ROUTINE_API_VERSION}
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=30) as client:
                resp = await client.post(url, headers=headers, json={"text": text})
        except httpx.ConnectError as e:
            raise RoutineRefused(f"could not connect ({type(e).__name__})") from None
        except httpx.HTTPError as e:
            raise RoutineUnknown(f"fire failed ({type(e).__name__})") from None
        if 400 <= resp.status_code < 500:
            raise RoutineRefused(f"routine refused the fire (HTTP {resp.status_code})")
        if resp.status_code >= 300:
            raise RoutineUnknown(f"routine fire returned HTTP {resp.status_code}")
        try:
            session = resp.json().get("claude_code_session_url")
        except (ValueError, AttributeError):
            session = None
        if not isinstance(session, str) or not session.startswith("https://claude.ai/"):
            raise RoutineUnknown("routine fire returned no session url")
        return session
