"""Voice gesture commands for the desktop canvas.

The phone says "start gestures" or "stop gestures"; the voice endpoint hands the command to the
broker, which gives it to exactly one desktop canvas tab for that workflow. Desktop tabs poll about
once a second; each poll refreshes a five-second presence lease. Everything is in memory: a restart
forgets every lease, and tabs make new ones on their next poll.
"""

import asyncio
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel

from app.api.identity import Principal, require_owner

log = logging.getLogger(__name__)

router = APIRouter()

Action = Literal["start", "stop"]
# tracking_failed: the hand tracker could not load; tracking_slow: it was not ready in time (the
# camera never turned on for that command either way).
Status = Literal["active", "stopped", "permission_required", "unavailable", "tracking_failed", "tracking_slow"]
Session = Literal["idle", "starting", "active"]

LEASE_S = 5.0  # a tab that has not polled for this long is gone
DELIVERY_S = 3.0  # a command not picked up by then is never handed out
ACK_WAIT_S = 8.0  # how long the phone waits for the tab's answer
MAX_TABS = 64  # every workflow together
MAX_PER_SLUG = 8  # one workflow: a churning client cannot lock the others out
TAB_ID = r"^[A-Za-z0-9_-]{16,64}$"

NO_TAB = "No desktop tab has this workflow open: open it on the computer and say it again."
AMBIGUOUS = "More than one desktop tab has this workflow open: close the extra ones and say it again."
NOT_PICKED = "The desktop tab did not pick up the command: check the computer and say it again."
NO_ANSWER = "The desktop tab did not answer: check the computer and say it again."
REPLACED = "A newer gesture command replaced this one."
NOT_READY = "Set Pause and Resume moves in Settings → Moves first."

_COMMAND = re.compile(r"(start|stop) gestures[.!?…]*")


def parse_gesture_command(text: str) -> Action | None:
    """"start gestures" / "stop gestures", any case, with surrounding whitespace and trailing
    sentence punctuation; anything else is ordinary dictation."""
    m = _COMMAND.fullmatch(" ".join(text.split()).lower())
    return m.group(1) if m else None  # type: ignore[return-value]


class GestureRefused(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


@dataclass
class _Command:
    id: str
    action: Action
    deadline: float  # monotonic: not handed out after this
    outcome: asyncio.Future
    picked: asyncio.Event = field(default_factory=asyncio.Event)
    reason: str | None = None  # why a stop was sent when it is not the owner's own: "unready"


@dataclass
class _Tab:
    device: str | None
    expires: float
    session: Session = "idle"
    pending: _Command | None = None
    last_id: str | None = None  # the last command handed out: later acks still update the session


def _settle(cmd: _Command, value) -> None:
    if not cmd.outcome.done():
        cmd.outcome.set_result(value)


class GestureBroker:
    """Desktop presence leases and the gesture commands for them, per app, on a monotonic clock."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._tabs: dict[tuple[str, str], _Tab] = {}
        self.lease, self.delivery, self.ack_wait = LEASE_S, DELIVERY_S, ACK_WAIT_S
        self.max_tabs, self.max_per_slug = MAX_TABS, MAX_PER_SLUG
        # Whether a start may go out: the app sets it to "Pause and Resume are linked on desktop".
        self.ready: Callable[[], bool] = lambda: True
        self._stopping: set[asyncio.Task] = set()  # stop_all's dispatches, held until done

    def tab_count(self) -> int:
        self._sweep()
        return len(self._tabs)

    # --- desktop side --------------------------------------------------------------------------

    def waiting(self, slug: str, tab_id: str) -> Action | None:
        """The action of the command waiting for this tab, if any (handed out or not)."""
        tab = self._tabs.get((slug, tab_id))
        return tab.pending.action if tab is not None and tab.pending is not None else None

    def poll(self, slug: str, tab_id: str, device: str | None, session: Session = "idle") -> dict | None:
        """Refresh the tab's lease; the command waiting for it, if any (the same one until acked).
        `session` is the tab's own camera state: a new lease (first poll, or after a lapse or a
        backend restart) starts from it, and so does an existing one with no command in flight, so
        a tab whose camera is on is still the one stop reaches."""
        self._sweep()  # expired leases go first, so they make room
        tab = self._tabs.get((slug, tab_id))
        if tab is None:
            if len(self._tabs) >= self.max_tabs or len(self._live(slug)) >= self.max_per_slug:
                raise GestureRefused(429, "too many desktop tabs are connected")
            tab = self._tabs[(slug, tab_id)] = _Tab(device, 0.0, session)
        elif tab.pending is None:
            # no command in flight: the tab's own camera state stands (the canvas's Start button
            # turns it on with no command, and a stop must still reach it)
            tab.session = session
        self._own(tab, device)
        now = self._clock()
        tab.expires = now + self.lease
        self._cancel_ambiguous_starts(slug)
        cmd = tab.pending
        if cmd is None or now > cmd.deadline:
            return None
        if not cmd.picked.is_set():
            cmd.picked.set()
            tab.last_id = cmd.id
            if cmd.action == "start" and tab.session == "idle":
                tab.session = "starting"
        out = {"id": cmd.id, "action": cmd.action}
        if cmd.reason:
            out["reason"] = cmd.reason
        return out

    def ack(self, slug: str, tab_id: str, device: str | None, command_id: str, status: Status) -> None:
        self._sweep()
        tab = self._tabs.get((slug, tab_id))
        if tab is None:
            raise GestureRefused(404, "this tab has no such command")
        self._own(tab, device)
        tab.expires = self._clock() + self.lease
        cmd = tab.pending
        if cmd is not None and cmd.id == command_id and cmd.picked.is_set():
            tab.pending = None
            _settle(cmd, ("acked", status))
        elif tab.last_id != command_id:
            raise GestureRefused(404, "this tab has no such command")
        tab.session = {"active": "active", "permission_required": "starting"}.get(status, "idle")

    def disconnect(self, slug: str, tab_id: str, device: str | None) -> None:
        tab = self._tabs.get((slug, tab_id))
        if tab is None:
            return
        self._own(tab, device)
        self._drop((slug, tab_id))

    def forget_device(self, device: str) -> None:
        """A device denied or forgotten: its tabs are gone now, not when their leases run out."""
        for key in [k for k, t in self._tabs.items() if t.device == device]:
            self._drop(key)

    # --- phone side ----------------------------------------------------------------------------

    async def dispatch(self, slug: str, action: Action, reason: str | None = None) -> Status:
        """Hand `action` to the tab(s) it is for and wait (bounded) for their answer. A start goes
        to the one tab with the workflow open; a stop goes to every tab whose camera is (or may be
        coming) on, else to the one tab. A stop for a workflow with no such tab goes to every tab
        whose camera is on anywhere, as stop_all's does: a change_workflow move carries the running
        tab to another workflow, and the phone still names the one it started on. A start is
        refused while Pause and Resume are not linked."""
        if action == "start" and not self.ready():
            raise GestureRefused(409, NOT_READY)
        self._sweep()
        live = self._live(slug)
        if action == "start":
            targets = [self._only(live)]
        else:
            holders = self._holders(live) or self._holders(list(self._tabs.values()))
            targets = []
            for tab in holders:
                if tab.pending and tab.pending.action == "start" and not tab.pending.picked.is_set():
                    start, tab.pending = tab.pending, None
                    _settle(start, ("refused", 409, REPLACED))
                    if tab.session == "idle":  # it never started: nothing to stop there
                        continue
                targets.append(tab)
            if not holders:
                targets = [self._only(live)]
            elif not targets:
                return "stopped"
        loop = asyncio.get_running_loop()
        sent: list[tuple[_Tab, _Command]] = []
        for tab in targets:
            if tab.pending is not None:
                _settle(tab.pending, ("refused", 409, REPLACED))
            cmd = _Command(secrets.token_urlsafe(12), action, self._clock() + self.delivery, loop.create_future(), reason=reason)
            tab.pending = cmd
            sent.append((tab, cmd))
        try:
            await asyncio.wait({cmd.outcome for _, cmd in sent}, timeout=self.ack_wait)
        finally:
            for tab, cmd in sent:
                if tab.pending is cmd:
                    tab.pending = None
        answers: list[Status] = []
        refusal: GestureRefused | None = None
        for _, cmd in sent:
            if not cmd.outcome.done():
                refusal = refusal or GestureRefused(504, NO_ANSWER if cmd.picked.is_set() else NOT_PICKED)
            elif (result := cmd.outcome.result())[0] == "refused":
                refusal = refusal or GestureRefused(result[1], result[2])
            else:
                answers.append(result[1])
        if refusal is not None:
            raise refusal
        # Several stops: "stopped" only when every tab says so; otherwise the first other answer.
        return next((a for a in answers if a != "stopped"), answers[0])

    def stop_all(self) -> None:
        """Pause or Resume came unlinked on desktop: every workflow with a tab whose camera is (or
        may be coming) on gets a stop, the same one a voice "stop gestures" sends. Fire and forget:
        call it on the running loop. Its stop can replace a voice stop still in flight to the same
        tab (that voice request then hears REPLACED); harmless, as both stop the same camera."""
        self._sweep()
        slugs = {s for (s, _), t in self._tabs.items() if self._holders([t])}
        if not slugs:
            return
        loop = asyncio.get_running_loop()
        for slug in sorted(slugs):
            task = loop.create_task(self._stop_quietly(slug, "unready"))
            self._stopping.add(task)
            task.add_done_callback(self._stopping.discard)

    async def _stop_quietly(self, slug: str, reason: str) -> None:
        try:
            await self.dispatch(slug, "stop", reason)
        except GestureRefused as e:  # nobody is waiting for this answer: the log is where it goes
            log.warning("gestures for %s: the stop after Pause or Resume was unlinked failed: %s", slug, e.detail)

    # --- internals -----------------------------------------------------------------------------

    @staticmethod
    def _only(live: list[_Tab]) -> _Tab:
        if not live:
            raise GestureRefused(409, NO_TAB)
        if len(live) > 1:
            raise GestureRefused(409, AMBIGUOUS)
        return live[0]

    @staticmethod
    def _own(tab: _Tab, device: str | None) -> None:
        if tab.device != device:
            raise GestureRefused(403, "this tab belongs to another device")

    def _drop(self, key: tuple[str, str]) -> None:
        tab = self._tabs.pop(key)
        if tab.pending is not None:
            _settle(tab.pending, ("refused", 504, NO_ANSWER if tab.pending.picked.is_set() else NOT_PICKED))

    def _sweep(self) -> None:
        now = self._clock()
        for key, tab in list(self._tabs.items()):
            if now > tab.expires:
                self._drop(key)
            elif tab.pending and not tab.pending.picked.is_set() and now > tab.pending.deadline:
                cmd, tab.pending = tab.pending, None
                _settle(cmd, ("refused", 504, NOT_PICKED))

    @staticmethod
    def _holders(tabs: list[_Tab]) -> list[_Tab]:
        """The tabs whose camera is (or may be coming) on."""
        return [t for t in tabs if t.session != "idle" or (t.pending and t.pending.action == "start")]

    def _live(self, slug: str) -> list[_Tab]:
        return [t for (s, _), t in self._tabs.items() if s == slug]

    def _cancel_ambiguous_starts(self, slug: str) -> None:
        live = self._live(slug)
        if len(live) < 2:
            return
        for tab in live:
            cmd = tab.pending
            if cmd and cmd.action == "start" and not cmd.picked.is_set():
                tab.pending = None
                _settle(cmd, ("refused", 409, AMBIGUOUS))


# --- routes ------------------------------------------------------------------------------------

TabId = Path(pattern=TAB_ID)


class PollRequest(BaseModel):
    session: Session = "idle"


class AckRequest(BaseModel):
    id: str
    status: Status


def _broker(request: Request) -> GestureBroker:
    return request.app.state.canvas_gestures


def _refused(e: GestureRefused) -> HTTPException:
    return HTTPException(e.status_code, e.detail)


@router.post("/workflows/{slug}/canvas-gestures/{tab_id}/poll")
async def poll(slug: str, request: Request, body: PollRequest | None = None, tab_id: str = TabId,
               p: Principal = Depends(require_owner)) -> dict:
    """Body `{"session": "idle"|"starting"|"active"}` (optional, default idle): the tab's camera state."""
    session = body.session if body is not None else "idle"
    try:
        return {"command": _broker(request).poll(slug, tab_id, p.device, session)}
    except GestureRefused as e:
        raise _refused(e) from None


@router.post("/workflows/{slug}/canvas-gestures/{tab_id}/ack", status_code=204)
async def ack(slug: str, body: AckRequest, request: Request, tab_id: str = TabId,
              p: Principal = Depends(require_owner)) -> Response:
    try:
        _broker(request).ack(slug, tab_id, p.device, body.id, body.status)
    except GestureRefused as e:
        raise _refused(e) from None
    return Response(status_code=204)


@router.post("/workflows/{slug}/canvas-gestures/{tab_id}/disconnect", status_code=204)
async def disconnect(slug: str, request: Request, tab_id: str = TabId,
                     p: Principal = Depends(require_owner)) -> Response:
    """The tab is closing (or leaving the workflow): its lease goes now, not in five seconds."""
    try:
        _broker(request).disconnect(slug, tab_id, p.device)
    except GestureRefused as e:
        raise _refused(e) from None
    return Response(status_code=204)
