"""Settings → Moves: the owner's taught body moves, their links per place, and the "not a move"
recordings (body-moves plan, Task 1). Owner-only. Examples are plain JSON number arrays."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, ValidationError

from app.api.identity import require_owner
from app.hooks_common import parse_body, read_capped
from app.moves import Examples, Function, IdleExample, MoveRefused, MoveStore, Name, Place

router = APIRouter(prefix="/moves", dependencies=[Depends(require_owner)])

MAX_BODY = 4 * 1024 * 1024
TOO_BIG = "a moves request is at most 4 MB"
MAX_LINK_BODY = 4 * 1024
LINK_TOO_BIG = "a link request is at most 4 KB"


class NewMove(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    place: Place
    examples: Examples


class IdleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    example: IdleExample | None


class LinkBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    move_id: str | None


def _store(request: Request) -> MoveStore:
    return request.app.state.moves


def _refused(e: MoveRefused) -> HTTPException:
    return HTTPException(e.status_code, e.detail)


async def _body(request: Request, model: type[BaseModel], cap: int = MAX_BODY, too_big: str = TOO_BIG) -> Any:
    """The body as `model`: refused with 413 once it passes the cap, before any of it is parsed;
    bad JSON (NaN and Infinity included) or a bad shape is a 422 like FastAPI's own."""
    raw = await read_capped(request, cap)
    if raw is None:
        raise HTTPException(413, too_big)
    try:
        data = parse_body(raw)
    except (ValueError, RecursionError):
        raise RequestValidationError([{"type": "json_invalid", "loc": ("body",), "msg": "the body is not JSON",
                                       "input": None}]) from None
    try:
        return model.model_validate(data)
    except ValidationError as e:
        raise RequestValidationError(e.errors(include_url=False, include_context=False,
                                              include_input=False)) from None


@router.get("")
async def list_moves(request: Request) -> dict:
    """`{"functions", "moves": [summaries], "links", "idle": {place: bool}}`: no examples."""
    return _store(request).list()


@router.post("", status_code=201)
async def add_move(request: Request) -> dict:
    """Body `{"name", "place", "examples": [{"frames": [{"t", "pose", "world", "hands"}]}]}`; the
    answer is the move's summary."""
    body = await _body(request, NewMove)
    try:
        return await _store(request).add(body.name, body.place, body.examples)
    except MoveRefused as e:
        raise _refused(e) from None


# Before /{move_id}: "idle" is a path segment, never a move id (ids are 12 characters).
@router.get("/idle/{place}")
async def get_idle(place: Place, request: Request) -> dict:
    return {"example": await _store(request).get_idle(place)}


@router.put("/idle/{place}", status_code=204)
async def set_idle(place: Place, request: Request) -> Response:
    """Body `{"example": {"frames": [...]} | null}`: up to 900 frames, about 30 s."""
    body = await _body(request, IdleBody)
    await _store(request).set_idle(place, body.example)
    return Response(status_code=204)


@router.put("/links/{place}/{function}", status_code=204)
async def link_move(place: Place, function: Function, request: Request) -> Response:
    """Body `{"move_id": str | null}`."""
    body = await _body(request, LinkBody, MAX_LINK_BODY, LINK_TOO_BIG)
    try:
        await _store(request).link(place, function, body.move_id)
    except MoveRefused as e:
        raise _refused(e) from None
    return Response(status_code=204)


@router.get("/{move_id}")
async def get_move(move_id: str, request: Request) -> dict:
    """The move's summary plus its examples."""
    try:
        return await _store(request).get(move_id)
    except MoveRefused as e:
        raise _refused(e) from None


@router.delete("/{move_id}", status_code=204)
async def delete_move(move_id: str, request: Request) -> Response:
    try:
        await _store(request).delete(move_id)
    except MoveRefused as e:
        raise _refused(e) from None
    return Response(status_code=204)
