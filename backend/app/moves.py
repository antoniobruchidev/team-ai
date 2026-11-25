"""The owner's taught body moves (body-moves spec): skeleton points only, never images.

A move is a name, the place it was taught on (`desktop` or `mobile`) and 5-10 recorded examples. A
link joins one of the canvas FUNCTIONS to one move per place; one move may serve several functions.
Each place also holds at most one "not a move" recording (idle) of ordinary movement. Everything
lives in `<data_dir>/moves.json` (mode 600, rewritten atomically). Gestures may start on a place only
when Pause and Resume are linked there (`ready`); `on_unready(place)` is called whenever a Pause or
Resume link on a place is cleared, so whoever runs gestures there can stop them.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from pathlib import Path
from typing import Annotated, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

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
    ("pan", "continuous"),
    ("stop_gestures", "trigger"),
)
FUNCTION_IDS = frozenset(f for f, _ in FUNCTIONS)
Function = Literal[
    "pause", "resume", "change_workflow", "focus", "start_drag", "stop_drag", "zoom",
    "centre_on_focus", "select", "open", "pan", "stop_gestures",
]
STARTS_NEED = ("pause", "resume")

POSE_LEN = 132  # 33 pose landmarks x (x, y, z, visibility)
HAND_LEN = 63  # 21 hand landmarks x (x, y, z)
MAX_HANDS = 2
MAX_FRAMES = 120  # one example of a move, about 4 s at 30 fps
MAX_IDLE_FRAMES = 900  # the "not a move" recording, about 30 s at 30 fps
MIN_EXAMPLES, MAX_EXAMPLES = 5, 10
NAME_MAX = 60
MAX_MOVES = 100  # every place together: the whole file is read and written at once

Num = Annotated[float, Field(strict=True, allow_inf_nan=False)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Hand(_Strict):
    side: Literal["left", "right"]
    pts: Annotated[list[Num], Field(min_length=HAND_LEN, max_length=HAND_LEN)]


class Frame(_Strict):
    t: Num
    pose: Annotated[list[Num], Field(min_length=POSE_LEN, max_length=POSE_LEN)] | None
    hands: Annotated[list[Hand], Field(max_length=MAX_HANDS)]


class Example(_Strict):
    frames: Annotated[list[Frame], Field(min_length=1, max_length=MAX_FRAMES)]


class IdleExample(_Strict):
    frames: Annotated[list[Frame], Field(min_length=1, max_length=MAX_IDLE_FRAMES)]


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX)]


class _Move(_Strict):
    id: str
    name: Name
    place: Place
    created_at: float
    examples: Annotated[list[Example], Field(min_length=MIN_EXAMPLES, max_length=MAX_EXAMPLES)]


class _File(BaseModel):
    moves: list[_Move] = []
    links: dict[Place, dict[Function, str]] = {}
    idle: dict[Place, IdleExample | None] = {}


class MoveRefused(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


class MoveStore:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._moves: dict[str, dict] = {}
        self._links: dict[str, dict[str, str]] = {p: {} for p in PLACES}
        self._idle: dict[str, dict | None] = {p: None for p in PLACES}
        self._load()
        # Called with the place whenever a Pause or Resume link there is cleared (unlink or delete).
        self.on_unready: Callable[[str], None] | None = None

    def _load(self) -> None:
        try:
            raw = self.path.read_text()
        except FileNotFoundError:
            return
        try:
            data = _File.model_validate_json(raw)
        except (OSError, ValueError, ValidationError):
            aside = self.path.with_name(f"{self.path.name}.unreadable-{int(self._clock())}")
            log.exception("moves file %s unreadable: kept as %s, starting with no moves", self.path, aside)
            try:
                self.path.rename(aside)
            except OSError:
                log.exception("moves file %s could not be moved aside", self.path)
            return
        self._moves = {m.id: m.model_dump() for m in data.moves}
        for place in PLACES:
            self._links[place] = {f: i for f, i in data.links.get(place, {}).items() if i in self._moves}
            idle = data.idle.get(place)
            self._idle[place] = idle.model_dump() if idle is not None else None

    def _save(self) -> None:
        write_private_json(self.path, {
            "version": 1, "moves": list(self._moves.values()), "links": self._links, "idle": self._idle,
        })

    # --- reading -------------------------------------------------------------------------------

    def list(self) -> dict:
        with self._lock:
            return {
                "functions": [{"id": f, "kind": k} for f, k in FUNCTIONS],
                "moves": list(self._moves.values()),
                "links": {p: dict(links) for p, links in self._links.items()},
                "idle": dict(self._idle),
            }

    def ready(self, place: str) -> bool:
        """Pause and Resume are both linked on this place: gestures may start there."""
        links = self._links.get(place, {})
        return all(f in links for f in STARTS_NEED)

    # --- changes -------------------------------------------------------------------------------

    def add(self, name: str, place: str, examples: list) -> dict:
        """A new move; `examples` are dicts or Example models (validated here either way)."""
        move = _Move(id=secrets.token_urlsafe(9), name=name, place=place, created_at=self._clock(),
                     examples=[e if isinstance(e, Example) else Example.model_validate(e) for e in examples])
        row = move.model_dump()
        with self._lock:
            if len(self._moves) >= MAX_MOVES:
                raise MoveRefused(409, f"at most {MAX_MOVES} moves can be stored: delete one first")
            self._moves[row["id"]] = row
            self._save()
        return row

    def delete(self, move_id: str) -> list[tuple[str, str]]:
        """Remove the move and every link to it; the (place, function) links it cleared."""
        with self._lock:
            if move_id not in self._moves:
                raise MoveRefused(404, "no such move")
            del self._moves[move_id]
            cleared = [(p, f) for p, links in self._links.items() for f, i in links.items() if i == move_id]
            for place, fn in cleared:
                del self._links[place][fn]
            self._save()
        self._tell_unready({p for p, f in cleared if f in STARTS_NEED})
        return cleared

    def link(self, place: str, function: str, move_id: str | None) -> None:
        """Link `function` on `place` to the move (one move per function per place), or unlink it."""
        if place not in PLACES or function not in FUNCTION_IDS:
            raise MoveRefused(422, "unknown place or function")
        with self._lock:
            links = self._links[place]
            if move_id is None:
                cleared = links.pop(function, None) is not None
            else:
                move = self._moves.get(move_id)
                if move is None:
                    raise MoveRefused(404, "no such move")
                if move["place"] != place:
                    raise MoveRefused(409, f"this move was taught on {move['place']}: it can be used only there")
                links[function] = move_id
                cleared = False
            self._save()
        if cleared and function in STARTS_NEED:
            self._tell_unready({place})

    def set_idle(self, place: str, example: dict | IdleExample | None) -> None:
        """The place's one "not a move" recording, replaced; None removes it."""
        if place not in PLACES:
            raise MoveRefused(422, "unknown place")
        if example is not None and not isinstance(example, IdleExample):
            example = IdleExample.model_validate(example)
        with self._lock:
            self._idle[place] = example.model_dump() if example is not None else None
            self._save()

    def _tell_unready(self, places: set[str]) -> None:
        if self.on_unready is None:
            return
        for place in sorted(places):
            try:
                self.on_unready(place)
            except Exception:  # noqa: BLE001  the change is saved: a failing listener must not undo the answer
                log.exception("moves: telling that %s lost Pause or Resume failed", place)
