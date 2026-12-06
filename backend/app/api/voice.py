import asyncio
import contextlib
import logging
import os
import tempfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from starlette.formparsers import MultiPartException, MultiPartParser

from app.api.canvas_gestures import GestureRefused, parse_gesture_command
from app.api.identity import require_owner
from app.operator.agents.claude_code import paste_bytes, paste_text  # noqa: F401  (paste_bytes re-exported)
from app.operator.agents.codex_client import CodexError
from app.operator.agents.opencode_client import OpenCodeError
from app.voice.transcriber import TranscribeError, TranscribeTimeout

log = logging.getLogger(__name__)
router = APIRouter()

MAX_CLIP = 10 * 1024 * 1024
TEXT_MAX = 20_000  # characters of reviewed text sent to the Operator
_ENVELOPE = 64 * 1024  # multipart framing around the clip
_EXTENSIONS = {".webm", ".mp4", ".m4a", ".ogg", ".wav"}
_TYPES = {
    "audio/webm", "video/webm", "audio/mp4", "video/mp4", "audio/m4a", "audio/x-m4a",
    "audio/ogg", "application/ogg", "audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave",
}


class KeyRequest(BaseModel):
    key: Literal["1", "2", "3", "4", "5", "6", "7", "8", "9", "esc"]


def _running(request: Request, slug: str):
    proc = request.app.state.operator.process(slug)
    if proc is None:
        raise HTTPException(409, "the operator is not running")
    return proc


def _session(request: Request, slug: str):
    """The live session behind `_running`'s process: its `agent` and `launched`."""
    session = request.app.state.operator.session_for(slug)
    if session is None:
        raise HTTPException(409, "the operator is not running")
    return session


def _same_session(request: Request, slug: str, proc) -> None:
    """409 unless `proc` is still this workflow's process (it can die or restart mid-clip)."""
    if request.app.state.operator.process(slug) is not proc:
        raise HTTPException(409, "the operator is not running")


class _Guarded:
    """The session's process for the agent to type into; every write first checks the session is
    still the one the clip was for (it can die or restart while a clip is transcribed or typed)."""

    def __init__(self, request: Request, slug: str, proc):
        self._request, self._slug, self._proc = request, slug, proc

    def write(self, data: bytes) -> None:
        _same_session(self._request, self._slug, self._proc)
        self._proc.write(data)


async def _capped(request: Request):
    """The request body, refused as soon as it passes the limit whatever Content-Length said."""
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_CLIP + _ENVELOPE:
            raise HTTPException(413, "the clip is larger than 10 MB")
        yield chunk


def _voice_dir(request: Request) -> Path:
    d = request.app.state.settings.tokens_dir / "voice"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


async def _clip_text(request: Request, key: str) -> str:
    """The text of the clip in this request. The busy slot under `key` covers reading the clip and
    transcribing it only: it is free again when this returns or raises."""
    busy: set[str] = request.app.state.voice_busy
    if key in busy:
        raise HTTPException(409, "a clip is already being transcribed")
    busy.add(key)
    path: str | None = None
    form = None
    try:
        parser = MultiPartParser(request.headers, _capped(request), max_part_size=MAX_CLIP)
        try:
            form = await parser.parse()
        except MultiPartException as e:
            raise HTTPException(422, e.message) from None
        upload = form.get("audio")
        if upload is None or isinstance(upload, str):
            raise HTTPException(422, "the audio field is missing")
        name = (upload.filename or "").lower()
        kind = (upload.content_type or "").split(";")[0].strip().lower()
        if kind not in _TYPES and os.path.splitext(name)[1] not in _EXTENSIONS:
            raise HTTPException(415, "unsupported audio type")
        suffix = os.path.splitext(name)[1] if os.path.splitext(name)[1] in _EXTENSIONS else ".webm"
        fd, path = tempfile.mkstemp(suffix=suffix, dir=_voice_dir(request))  # mkstemp opens 0600
        size = 0
        with os.fdopen(fd, "wb") as out:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_CLIP:
                    raise HTTPException(413, "the clip is larger than 10 MB")
                out.write(chunk)
        try:
            return await request.app.state.transcriber.transcribe(Path(path))
        except TranscribeError as e:
            log.warning("voice clip for %s failed: %s", key, e)
            raise HTTPException(504 if isinstance(e, TranscribeTimeout) else 502, str(e)) from None
    finally:
        busy.discard(key)
        if form is not None:
            await form.close()
        if path is not None:
            with contextlib.suppress(OSError):
                os.unlink(path)


@router.post("/voice/transcribe", dependencies=[Depends(require_owner)])
async def transcribe_clip(request: Request) -> dict:
    """Clip in, text out: nothing is sent to any session."""
    # "/transcribe": no workflow slug contains a slash, so this slot is never a workflow's.
    return {"text": await _clip_text(request, "/transcribe")}


@router.post("/workflows/{slug}/operator/voice", dependencies=[Depends(require_owner)])
async def send_voice(slug: str, request: Request) -> dict:
    # The process the clip is for, if one is live: ordinary dictation needs that same process
    # when it is delivered; a gesture command never reaches the Operator, so it needs none.
    proc = request.app.state.operator.process(slug)
    session = request.app.state.operator.session_for(slug) if proc is not None else None
    text = await _clip_text(request, slug)
    if not text:
        return {"text": ""}
    return await _deliver(request, slug, text, proc, session)


class TextRequest(BaseModel):
    text: str


def check_text(text: str) -> None:
    """413 past TEXT_MAX characters (checked first); 422 when nothing would be typed: blank once the
    paste's cleaning has removed escapes and other control characters."""
    if len(text) > TEXT_MAX:
        raise HTTPException(413, f"the text is longer than {TEXT_MAX} characters")
    if not paste_text(text).strip():
        raise HTTPException(422, "the text is empty")


@router.post("/workflows/{slug}/operator/text", dependencies=[Depends(require_owner)])
async def send_text(slug: str, body: TextRequest, request: Request) -> dict:
    """Text the owner has already read (the phone's transcript, possibly edited), sent as typed."""
    check_text(body.text)
    # The session this request arrived for; `_Guarded` re-checks it at every write.
    proc = request.app.state.operator.process(slug)
    session = request.app.state.operator.session_for(slug) if proc is not None else None
    return await _deliver(request, slug, body.text, proc, session)


async def _deliver(request: Request, slug: str, text: str, proc, session) -> dict:
    """Give non-empty text to the workflow: a gesture command goes to the desktop canvas, anything
    else is typed into the Operator `proc`/`session` that was live when the request arrived."""
    if (action := parse_gesture_command(text)) is not None:
        # No slot is held, so a "stop gestures" said while this waits for the desktop gets
        # through (and cancels or replaces this start).
        try:
            status = await request.app.state.canvas_gestures.dispatch(slug, action)
        except GestureRefused as e:
            raise HTTPException(e.status_code, e.detail) from None
        return {"text": text, "gesture": {"action": action, "status": status}}
    if proc is None or session is None:
        raise HTTPException(409, "the operator is not running")
    # The session can die or restart while a clip is transcribed.
    _same_session(request, slug, proc)
    locks: dict[str, asyncio.Lock] = request.app.state.delivery_locks
    try:
        # One send at a time per workflow: a paste, its pause and its Enter must not interleave
        # with another send's. A second send waits its turn.
        async with locks.setdefault(slug, asyncio.Lock()):
            await session.agent.send_text(session.launched, _Guarded(request, slug, proc), text)
    except (OpenCodeError, CodexError) as e:  # the Operator's server refused or was unreachable: no cause
        log.warning("text for %s not delivered: %s", slug, e)
        raise HTTPException(502, "the operator did not accept the message") from None
    if not session.agent.writes_to_pane:
        # An HTTP send ignores the guarded proc, so a restart during it is caught here.
        _same_session(request, slug, proc)
    request.app.state.replies.note_cause(slug, "owner")
    return {"text": text}


@router.post("/workflows/{slug}/operator/key", status_code=204, dependencies=[Depends(require_owner)])
async def send_key(slug: str, body: KeyRequest, request: Request) -> Response:
    proc = _running(request, slug)
    if not _session(request, slug).agent.has_menus:
        raise HTTPException(409, "this Operator has no menus")
    proc.write(b"\x1b" if body.key == "esc" else body.key.encode())
    request.app.state.replies.note_cause(slug, "owner")
    return Response(status_code=204)
