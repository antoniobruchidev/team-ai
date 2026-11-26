"""The owner's taught body moves (body-moves spec): skeleton points only, never images.

A move is a name, the place it was taught on (`desktop` or `mobile`) and 5-10 recorded examples. A
link joins one of the canvas FUNCTIONS to one move per place; one move may serve several functions.
Each place also holds at most one "not a move" recording (idle) of ordinary movement.

Files, all private (mode 600) and replaced atomically, under the data folder:
- `moves.json`: small. Each move's summary (id, name, place, created_at, example_count), the links,
  and which places have an idle recording. Rewritten on every change.
- `moves/<id>.json`: that move's examples, written once when the move is saved, removed with it.
- `moves/idle-<place>.json`: the place's idle recording.

Gestures may start on a place only when Pause and Resume are linked there (`ready`);
`on_unready(place)` is called whenever a Pause or Resume link on a place is cleared, so whoever runs
gestures there can stop them. Changes are serialized by an asyncio lock, file I/O runs in a thread,
and each change is built on a copy that is swapped in only once saved: a failed save changes
nothing (the place stays ready, so nothing needs stopping).
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import secrets
import time
from pathlib import Path
from typing import Annotated, Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_serializer

from app.store.private_file import write_private_json

log = logging.getLogger(__name__)

Kind = Literal["trigger", "continuous"]
Place = Literal["desktop", "mobile"]
PLACES: tuple[Place, ...] = ("desktop", "mobile")

FUNCTIONS: tuple[tuple[str, Kind], ...] = (
    ("pause", "trigger"),
    ("resume", "trigger"),
    ("change_workflow", "trigger"),
    ("focus", "trigger"),
    ("start_drag", "trigger"),
    ("stop_drag", "trigger"),
    ("zoom", "continuous"),
    ("centre_on_focus", "trigger"),
    ("select", "trigger"),
    ("open", "trigger"),
    ("remove", "trigger"),
    ("undo", "trigger"),
    ("pan", "continuous"),
    ("stop_gestures", "trigger"),
)
FUNCTION_IDS = frozenset(f for f, _ in FUNCTIONS)
Function = Literal[
    "pause", "resume", "change_workflow", "focus", "start_drag", "stop_drag", "zoom",
    "centre_on_focus", "select", "open", "remove", "undo", "pan", "stop_gestures",
]
STARTS_NEED = ("pause", "resume")

POSE_LEN = 132  # 33 pose landmarks x (x, y, z, visibility), normalized image coordinates
WORLD_LEN = 99  # 33 pose world landmarks x (x, y, z), metres, hip-centred
HAND_LEN = 63  # 21 hand landmarks x (x, y, z)
MAX_HANDS = 2
MAX_FRAMES = 120  # one example of a move, about 4 s at 30 fps
MAX_IDLE_FRAMES = 900  # the "not a move" recording, about 30 s at 30 fps
MIN_EXAMPLES, MAX_EXAMPLES = 5, 10
NAME_MAX = 60
MAX_MOVES = 40  # every place together
MIN_ASPECT, MAX_ASPECT = 0.25, 4.0

Num = Annotated[float, Field(strict=True, allow_inf_nan=False)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Hand(_Strict):
    side: Literal["left", "right"]
    pts: Annotated[list[Num], Field(min_length=HAND_LEN, max_length=HAND_LEN)]


class Frame(_Strict):
    t: Num
    pose: Annotated[list[Num], Field(min_length=POSE_LEN, max_length=POSE_LEN)] | None
    world: Annotated[list[Num], Field(min_length=WORLD_LEN, max_length=WORLD_LEN)] | None = None
    hands: Annotated[list[Hand], Field(max_length=MAX_HANDS)]


# The camera's width over height when the example was recorded (image x and y are each 0..1 of
# their own side). Optional: examples recorded before it was kept have none and store none.
Aspect = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=MIN_ASPECT, le=MAX_ASPECT)]


class _Recording(_Strict):
    aspect: Aspect | None = None

    @model_serializer(mode="wrap")
    def _drop_missing_aspect(self, handler):
        out = handler(self)
        if out.get("aspect") is None:
            out.pop("aspect", None)
        return out


class Example(_Recording):
    frames: Annotated[list[Frame], Field(min_length=1, max_length=MAX_FRAMES)]


class IdleExample(_Recording):
    frames: Annotated[list[Frame], Field(min_length=1, max_length=MAX_IDLE_FRAMES)]


Examples = Annotated[list[Example], Field(min_length=MIN_EXAMPLES, max_length=MAX_EXAMPLES)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX)]


class _Summary(_Strict):
    id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]  # also a file name
    name: Name
    place: Place
    created_at: float
    example_count: int


class _Meta(BaseModel):
    moves: list[_Summary] = []
    links: dict[str, dict[str, str]] = {}  # filtered by hand on load: one stray key drops only itself
    idle: dict[Place, bool] = {}


class _ExamplesFile(_Strict):
    examples: Examples


class _IdleFile(_Strict):
    example: IdleExample


class MoveRefused(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


def _set_aside(path: Path, clock: Callable[[], float]) -> None:
    aside = path.with_name(f"{path.name}.unreadable-{int(clock())}")
    try:
        path.rename(aside)
        log.warning("moves: %s kept as %s", path, aside)
    except OSError:
        log.exception("moves: %s could not be moved aside", path)


class MoveStore:
    def __init__(self, data_dir: Path, clock: Callable[[], float] = time.time):
        self.path = data_dir / "moves.json"
        self.dir = data_dir / "moves"
        self._clock = clock
        self._lock = asyncio.Lock()
        self._write: Callable[..., None] = write_private_json  # tests swap in a failing one
        self._state: dict[str, Any] = {"moves": {}, "links": {p: {} for p in PLACES},
                                       "idle": {p: False for p in PLACES}}
        self._load()  # at startup, before the app serves: plain blocking reads are fine here
        # Called with the place whenever a Pause or Resume link there is cleared (unlink or delete).
        self.on_unready: Callable[[str], None] | None = None

    # --- files ---------------------------------------------------------------------------------

    def _move_path(self, move_id: str) -> Path:
        return self.dir / f"{move_id}.json"

    def _idle_path(self, place: str) -> Path:
        return self.dir / f"idle-{place}.json"

    def _load(self) -> None:
        try:
            raw = self.path.read_text()
        except FileNotFoundError:
            return
        except OSError:
            log.exception("moves file %s unreadable: starting with no moves", self.path)
            return
        try:
            meta = _Meta.model_validate_json(raw)
        except ValidationError:
            log.exception("moves file %s unreadable: starting with no moves", self.path)
            _set_aside(self.path, self._clock)
            return
        moves: dict[str, dict] = {}
        for m in meta.moves:
            path = self._move_path(m.id)
            try:
                _ExamplesFile.model_validate_json(path.read_bytes())
            except (OSError, ValidationError) as e:
                log.warning("moves: the examples of move %s (%r) are unreadable (%s): the move is dropped",
                            m.id, m.name, type(e).__name__)
                if path.exists():
                    _set_aside(path, self._clock)
                continue
            moves[m.id] = m.model_dump()
        links: dict[str, dict[str, str]] = {p: {} for p in PLACES}
        for place, fns in meta.links.items():
            for fn, move_id in fns.items():
                if place not in PLACES or fn not in FUNCTION_IDS:
                    log.warning("moves: dropped the unknown link %s/%s", place, fn)
                elif move_id in moves:
                    links[place][fn] = move_id
        idle = {p: False for p in PLACES}
        for place in PLACES:
            if not meta.idle.get(place):
                continue
            path = self._idle_path(place)
            try:
                _IdleFile.model_validate_json(path.read_bytes())
                idle[place] = True
            except (OSError, ValidationError) as e:
                log.warning("moves: the %s idle recording is unreadable (%s): dropped", place, type(e).__name__)
                if path.exists():
                    _set_aside(path, self._clock)
        self._state = {"moves": moves, "links": links, "idle": idle}

    def _save_meta(self, state: dict) -> None:
        self._write(self.path, {"version": 2, "moves": list(state["moves"].values()),
                                "links": state["links"], "idle": state["idle"]})

    async def _commit(self, state: dict) -> None:
        """Save `state` (a changed copy), then make it the store's: a failed save changes nothing."""
        await asyncio.to_thread(self._save_meta, state)
        self._state = state

    def _copy(self) -> dict:
        return copy.deepcopy(self._state)  # small: summaries and links only

    # --- reading -------------------------------------------------------------------------------

    def list(self) -> dict:
        s = self._state
        return {
            "functions": [{"id": f, "kind": k} for f, k in FUNCTIONS],
            "moves": [dict(m) for m in s["moves"].values()],
            "links": {p: dict(links) for p, links in s["links"].items()},
            "idle": dict(s["idle"]),
        }

    def ready(self, place: str) -> bool:
        """Pause and Resume are both linked on this place: gestures may start there."""
        links = self._state["links"].get(place, {})
        return all(f in links for f in STARTS_NEED)

    async def get(self, move_id: str) -> dict:
        """The move's summary plus its examples."""
        async with self._lock:  # not while a delete is removing its file
            summary = self._state["moves"].get(move_id)
            if summary is None:
                raise MoveRefused(404, "no such move")
            raw = await asyncio.to_thread(self._move_path(move_id).read_bytes)
        return dict(summary) | {"examples": json.loads(raw)["examples"]}

    async def get_idle(self, place: str) -> dict | None:
        if place not in PLACES:
            raise MoveRefused(422, "unknown place")
        async with self._lock:
            if not self._state["idle"][place]:
                return None
            raw = await asyncio.to_thread(self._idle_path(place).read_bytes)
        return json.loads(raw)["example"]

    # --- changes -------------------------------------------------------------------------------

    async def add(self, name: str, place: str, examples: list) -> dict:
        """A new move (its summary); `examples` are dicts or Example models, validated either way."""
        checked = _ExamplesFile(examples=[e if isinstance(e, Example) else Example.model_validate(e)
                                          for e in examples])
        summary = _Summary(id=secrets.token_urlsafe(9), name=name, place=place, created_at=self._clock(),
                           example_count=len(checked.examples)).model_dump()
        body = checked.model_dump()
        async with self._lock:
            if len(self._state["moves"]) >= MAX_MOVES:
                raise MoveRefused(409, f"at most {MAX_MOVES} moves can be stored: delete one first")
            path = self._move_path(summary["id"])
            await asyncio.to_thread(self._write, path, body, True)
            state = self._copy()
            state["moves"][summary["id"]] = summary
            try:
                await self._commit(state)
            except BaseException:
                await asyncio.to_thread(path.unlink, missing_ok=True)
                raise
        return dict(summary)

    async def delete(self, move_id: str) -> list[tuple[str, str]]:
        """Remove the move, its examples file and every link to it; the (place, function) links it cleared."""
        async with self._lock:
            if move_id not in self._state["moves"]:
                raise MoveRefused(404, "no such move")
            state = self._copy()
            del state["moves"][move_id]
            cleared = [(p, f) for p, links in state["links"].items() for f, i in links.items() if i == move_id]
            for place, fn in cleared:
                del state["links"][place][fn]
            await self._commit(state)
            try:
                self._tell_unready({p for p, f in cleared if f in STARTS_NEED})
            finally:
                try:
                    await asyncio.to_thread(self._move_path(move_id).unlink, missing_ok=True)
                except OSError:
                    log.exception("moves: the examples file of deleted move %s could not be removed", move_id)
        return cleared

    async def link(self, place: str, function: str, move_id: str | None) -> None:
        """Link `function` on `place` to the move (one move per function per place), or unlink it."""
        if place not in PLACES or function not in FUNCTION_IDS:
            raise MoveRefused(422, "unknown place or function")
        async with self._lock:
            state = self._copy()
            links = state["links"][place]
            if move_id is None:
                cleared = links.pop(function, None) is not None
            else:
                move = state["moves"].get(move_id)
                if move is None:
                    raise MoveRefused(404, "no such move")
                if move["place"] != place:
                    raise MoveRefused(409, f"this move was taught on {move['place']}: it can be used only there")
                links[function] = move_id
                cleared = False
            await self._commit(state)
            if cleared and function in STARTS_NEED:
                self._tell_unready({place})

    async def set_idle(self, place: str, example: dict | IdleExample | None) -> None:
        """The place's one "not a move" recording, replaced; None removes it."""
        if place not in PLACES:
            raise MoveRefused(422, "unknown place")
        if example is not None and not isinstance(example, IdleExample):
            example = IdleExample.model_validate(example)
        path = self._idle_path(place)
        async with self._lock:
            state = self._copy()
            state["idle"][place] = example is not None
            if example is not None:
                await asyncio.to_thread(self._write, path, {"example": example.model_dump()}, True)
                await self._commit(state)
            else:
                await self._commit(state)
                await asyncio.to_thread(path.unlink, missing_ok=True)

    def _tell_unready(self, places: set[str]) -> None:
        if self.on_unready is None:
            return
        for place in sorted(places):
            try:
                self.on_unready(place)
            except Exception:  # noqa: BLE001  the change is saved: a failing listener must not undo the answer
                log.exception("moves: telling that %s lost Pause or Resume failed", place)
