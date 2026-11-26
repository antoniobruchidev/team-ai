"""Voice gesture commands routed to one desktop canvas tab (canvas-gestures plan, Task 1)."""

import asyncio
import threading
import time

import pytest

from app.api.canvas_gestures import (
    AMBIGUOUS,
    NO_TAB,
    GestureBroker,
    GestureRefused,
    parse_gesture_command,
)
from conftest import RemoteClient

TAB_A = "tab-aaaaaaaaaaaaaaaa"
TAB_B = "tab-bbbbbbbbbbbbbbbb"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# --- parse_gesture_command -------------------------------------------------------------------


@pytest.mark.parametrize("text,action", [
    ("start gestures", "start"),
    ("Start gestures.", "start"),
    ("  START   GESTURES!  ", "start"),
    ("Start gestures?", "start"),
    ("stop gestures", "stop"),
    ("Stop Gestures.", "stop"),
    ("\tstop gestures…\n", "stop"),
])
def test_parse_recognizes_the_exact_commands(text, action):
    assert parse_gesture_command(text) == action


@pytest.mark.parametrize("text", [
    "", "start", "gestures", "start gesture", "please start gestures",
    "start gestures now", "Can you stop gestures on the canvas?", "stop, gestures",
    "start gestures. stop gestures.", "start gestures,",
])
def test_parse_leaves_ordinary_dictation_alone(text):
    assert parse_gesture_command(text) is None


# --- the broker, on an injected clock ----------------------------------------------------------


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def broker(clock):
    b = GestureBroker(clock=clock)
    b.ack_wait = 0.5
    b.delivery = 0.5
    return b


async def _dispatch_until_queued(broker, slug, action, tab=TAB_A, device=None):
    """Start a dispatch and return (task, command handed to `tab`)."""
    task = asyncio.ensure_future(broker.dispatch(slug, action))
    for _ in range(100):
        await asyncio.sleep(0)
        cmd = broker.poll(slug, tab, device)
        if cmd is not None:
            return task, cmd
    raise AssertionError("no command was handed out")


async def test_zero_tabs_refuses_and_queues_nothing(broker):
    with pytest.raises(GestureRefused) as e:
        await broker.dispatch("flow", "start")
    assert e.value.status_code == 409 and e.value.detail == NO_TAB
    broker.poll("flow", TAB_A, None)
    assert broker.poll("flow", TAB_A, None) is None


async def test_two_visible_tabs_refuse_and_neither_starts(broker):
    assert broker.poll("flow", TAB_A, None) is None
    assert broker.poll("flow", TAB_B, None) is None
    with pytest.raises(GestureRefused) as e:
        await broker.dispatch("flow", "start")
    assert e.value.status_code == 409 and e.value.detail == AMBIGUOUS
    assert broker.poll("flow", TAB_A, None) is None
    assert broker.poll("flow", TAB_B, None) is None


async def test_one_tab_gets_start_and_its_ack_answers(broker):
    broker.poll("flow", TAB_A, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    assert cmd["action"] == "start" and cmd["id"]
    # Repeated polls return the same id until it is acknowledged.
    assert broker.poll("flow", TAB_A, None) == cmd
    broker.ack("flow", TAB_A, None, cmd["id"], "active")
    assert await task == "active"
    assert broker.poll("flow", TAB_A, None) is None


async def test_command_ids_are_unique(broker):
    broker.poll("flow", TAB_A, None)
    ids = set()
    for _ in range(3):
        task, cmd = await _dispatch_until_queued(broker, "flow", "start")
        broker.ack("flow", TAB_A, None, cmd["id"], "active")
        await task
        ids.add(cmd["id"])
    assert len(ids) == 3


async def test_workflows_are_isolated(broker):
    broker.poll("flow", TAB_A, None)
    broker.poll("other", TAB_B, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    assert broker.poll("other", TAB_B, None) is None
    with pytest.raises(GestureRefused):  # an ack from the other workflow's tab is not this command's
        broker.ack("other", TAB_B, None, cmd["id"], "active")
    broker.ack("flow", TAB_A, None, cmd["id"], "active")
    assert await task == "active"


async def test_wrong_tab_ack_is_refused(broker):
    broker.poll("flow", TAB_A, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    for tab, cid in ((TAB_B, cmd["id"]), (TAB_A, "not-the-id")):
        with pytest.raises(GestureRefused) as e:
            broker.ack("flow", tab, None, cid, "active")
        assert e.value.status_code == 404
    broker.ack("flow", TAB_A, None, cmd["id"], "active")
    assert await task == "active"


async def test_a_tab_is_bound_to_its_device(broker):
    broker.poll("flow", TAB_A, "phone-device")
    with pytest.raises(GestureRefused) as e:
        broker.poll("flow", TAB_A, None)
    assert e.value.status_code == 403
    with pytest.raises(GestureRefused) as e:
        broker.poll("flow", TAB_A, "other-device")
    assert e.value.status_code == 403
    task, cmd = await _dispatch_until_queued(broker, "flow", "start", device="phone-device")
    with pytest.raises(GestureRefused) as e:
        broker.ack("flow", TAB_A, "other-device", cmd["id"], "active")
    assert e.value.status_code == 403
    broker.ack("flow", TAB_A, "phone-device", cmd["id"], "active")
    assert await task == "active"


async def test_lease_expires_after_five_seconds(broker, clock):
    broker.poll("flow", TAB_A, None)
    clock.now += 4.9
    broker.poll("flow", TAB_B, None)
    clock.now += 0.2  # A last polled 5.1 s ago: gone; B is the one tab
    task, cmd = await _dispatch_until_queued(broker, "flow", "start", tab=TAB_B)
    broker.ack("flow", TAB_B, None, cmd["id"], "active")
    assert await task == "active"


async def test_disconnect_removes_the_lease(broker):
    broker.poll("flow", TAB_A, None)
    broker.poll("flow", TAB_B, None)
    broker.disconnect("flow", TAB_B, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    broker.ack("flow", TAB_A, None, cmd["id"], "active")
    assert await task == "active"


async def test_disconnect_from_another_device_is_refused(broker):
    broker.poll("flow", TAB_A, "dev-1")
    with pytest.raises(GestureRefused):
        broker.disconnect("flow", TAB_A, "dev-2")


async def test_expired_start_never_reaches_a_reconnecting_tab(broker, clock):
    broker.ack_wait = broker.delivery = 0.05
    broker.poll("flow", TAB_A, None)
    task = asyncio.ensure_future(broker.dispatch("flow", "start"))
    await asyncio.sleep(0)
    clock.now += 10  # the tab was gone past its lease and the start's deadline
    with pytest.raises(GestureRefused) as e:
        await task
    assert e.value.status_code == 504 and "did not pick up" in e.value.detail
    assert broker.poll("flow", TAB_A, None) is None


async def test_start_not_picked_up_in_time_is_cancelled(broker, clock):
    broker.ack_wait = broker.delivery = 0.05
    broker.poll("flow", TAB_A, None)
    with pytest.raises(GestureRefused) as e:
        await broker.dispatch("flow", "start")
    assert e.value.status_code == 504 and "did not pick up" in e.value.detail
    assert broker.poll("flow", TAB_A, None) is None


async def test_picked_up_but_unanswered_is_reported(broker):
    broker.ack_wait = 0.05
    broker.poll("flow", TAB_A, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    with pytest.raises(GestureRefused) as e:
        await task
    assert e.value.status_code == 504 and "did not answer" in e.value.detail


async def test_start_turns_ambiguous_before_pickup_is_cancelled(broker):
    broker.poll("flow", TAB_A, None)
    task = asyncio.ensure_future(broker.dispatch("flow", "start"))
    await asyncio.sleep(0)
    assert broker.poll("flow", TAB_B, None) is None  # a second tab opens before A picks it up
    with pytest.raises(GestureRefused) as e:
        await task
    assert e.value.status_code == 409 and e.value.detail == AMBIGUOUS
    assert broker.poll("flow", TAB_A, None) is None
    assert broker.poll("flow", TAB_B, None) is None


async def test_stop_reaches_the_active_tab_after_a_second_opens(broker):
    broker.poll("flow", TAB_A, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    broker.ack("flow", TAB_A, None, cmd["id"], "active")
    await task
    broker.poll("flow", TAB_B, None)
    task, stop = await _dispatch_until_queued(broker, "flow", "stop")
    assert stop["action"] == "stop" and stop["id"] != cmd["id"]
    assert broker.poll("flow", TAB_B, None) is None
    broker.ack("flow", TAB_A, None, stop["id"], "stopped")
    assert await task == "stopped"
    assert broker.poll("flow", TAB_B, None) is None


async def test_stop_reaches_a_starting_tab_after_a_second_opens(broker):
    broker.poll("flow", TAB_A, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    broker.ack("flow", TAB_A, None, cmd["id"], "permission_required")
    assert await task == "permission_required"
    broker.poll("flow", TAB_B, None)
    task, stop = await _dispatch_until_queued(broker, "flow", "stop")
    assert broker.poll("flow", TAB_B, None) is None
    broker.ack("flow", TAB_A, None, stop["id"], "stopped")
    assert await task == "stopped"


async def test_stop_cancels_a_queued_start(broker):
    broker.ack_wait = 5
    broker.poll("flow", TAB_A, None)
    start = asyncio.ensure_future(broker.dispatch("flow", "start"))
    await asyncio.sleep(0)
    assert await broker.dispatch("flow", "stop") == "stopped"
    with pytest.raises(GestureRefused):
        await start
    assert broker.poll("flow", TAB_A, None) is None


async def test_a_late_ack_updates_the_session(broker):
    """permission_required, then the owner enables the camera on the desktop: active."""
    broker.poll("flow", TAB_A, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    broker.ack("flow", TAB_A, None, cmd["id"], "permission_required")
    await task
    broker.ack("flow", TAB_A, None, cmd["id"], "active")
    broker.ack("flow", TAB_A, None, cmd["id"], "active")  # repeats are harmless
    broker.poll("flow", TAB_B, None)
    task, stop = await _dispatch_until_queued(broker, "flow", "stop")
    broker.ack("flow", TAB_A, None, stop["id"], "stopped")
    assert await task == "stopped"


async def test_stop_with_two_idle_tabs_is_ambiguous(broker):
    broker.poll("flow", TAB_A, None)
    broker.poll("flow", TAB_B, None)
    with pytest.raises(GestureRefused) as e:
        await broker.dispatch("flow", "stop")
    assert e.value.detail == AMBIGUOUS


async def test_storage_is_bounded_per_workflow(broker):
    for i in range(broker.max_per_slug):
        broker.poll("flow", f"tab-{i:016d}", None)
    with pytest.raises(GestureRefused) as e:
        broker.poll("flow", "tab-one-too-many-x", None)
    assert e.value.status_code == 429
    assert broker.poll("other", "tab-one-too-many-x", None) is None  # another workflow still connects


async def test_storage_has_a_global_ceiling(broker):
    assert broker.max_tabs == 64 and broker.max_per_slug == 8
    for i in range(broker.max_tabs):
        broker.poll(f"wf{i // 8}", f"tab-{i:016d}", None)
    with pytest.raises(GestureRefused) as e:
        broker.poll("fresh", "tab-one-too-many-x", None)
    assert e.value.status_code == 429


async def test_expired_tabs_make_room_first(broker, clock):
    for i in range(broker.max_per_slug):
        broker.poll("flow", f"tab-{i:016d}", None)
    clock.now += 6
    broker.poll("flow", TAB_A, None)
    assert broker.tab_count() == 1


async def test_a_lapsed_lease_comes_back_with_the_tabs_session(broker, clock):
    """Sleep or a >5 s blip: the rebuilt lease is still the holder, so stop reaches it."""
    broker.poll("flow", TAB_A, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    broker.ack("flow", TAB_A, None, cmd["id"], "active")
    await task
    clock.now += 6
    broker.poll("flow", TAB_A, None, session="active")
    broker.poll("flow", TAB_B, None)
    task, stop = await _dispatch_until_queued(broker, "flow", "stop")
    assert stop["action"] == "stop"
    assert broker.poll("flow", TAB_B, None) is None
    broker.ack("flow", TAB_A, None, stop["id"], "stopped")
    assert await task == "stopped"


async def test_after_a_restart_the_client_session_makes_the_holder(clock):
    fresh = GestureBroker(clock=clock)  # the backend restarted: no leases at all
    fresh.ack_wait = 0.5
    fresh.poll("flow", TAB_A, None, session="starting")
    fresh.poll("flow", TAB_B, None, session="idle")
    task, stop = await _dispatch_until_queued(fresh, "flow", "stop")
    assert fresh.poll("flow", TAB_B, None) is None
    fresh.ack("flow", TAB_A, None, stop["id"], "stopped")
    assert await task == "stopped"


async def test_an_existing_lease_keeps_the_brokers_session(broker):
    """A picked-up start makes the tab `starting` even if its next poll still says idle."""
    broker.poll("flow", TAB_A, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    broker.poll("flow", TAB_A, None, session="idle")
    broker.ack("flow", TAB_A, None, cmd["id"], "permission_required")
    await task
    broker.poll("flow", TAB_B, None)
    task, stop = await _dispatch_until_queued(broker, "flow", "stop")
    broker.ack("flow", TAB_A, None, stop["id"], "stopped")
    assert await task == "stopped"


async def test_a_camera_started_on_the_desktop_is_reached_by_stop(broker):
    """The canvas's own Start button turns the camera on with no command: the tab's polls say so,
    and a voice stop then reaches it rather than finding only idle tabs."""
    broker.poll("flow", TAB_A, None)
    broker.poll("flow", TAB_B, None)
    broker.poll("flow", TAB_A, None, session="active")
    task, stop = await _dispatch_until_queued(broker, "flow", "stop")
    broker.ack("flow", TAB_A, None, stop["id"], "stopped")
    assert await task == "stopped"
    # and once its camera is off again, a poll says idle and a start goes nowhere ambiguous
    broker.poll("flow", TAB_A, None, session="idle")
    assert broker._tabs[("flow", TAB_A)].session == "idle"


async def test_stop_goes_to_every_holder(broker):
    broker.poll("flow", TAB_A, None, session="active")
    broker.poll("flow", TAB_B, None, session="starting")
    broker.poll("flow", "tab-cccccccccccccccc", None)  # idle: gets nothing
    task = asyncio.ensure_future(broker.dispatch("flow", "stop"))
    got = {}
    for _ in range(100):
        await asyncio.sleep(0)
        for tab in (TAB_A, TAB_B):
            if tab not in got and (cmd := broker.poll("flow", tab, None)) is not None:
                got[tab] = cmd
        if len(got) == 2:
            break
    assert {c["action"] for c in got.values()} == {"stop"}
    assert got[TAB_A]["id"] != got[TAB_B]["id"]
    assert broker.poll("flow", "tab-cccccccccccccccc", None) is None
    for tab, cmd in got.items():
        broker.ack("flow", tab, None, cmd["id"], "stopped")
    assert await task == "stopped"


async def test_forgetting_a_device_drops_its_leases(broker):
    broker.poll("flow", TAB_A, "dev-1")
    broker.poll("other", TAB_B, "dev-1")
    broker.poll("flow", "tab-cccccccccccccccc", None)
    broker.forget_device("dev-1")
    assert broker.tab_count() == 1


# --- routes ------------------------------------------------------------------------------------


def _poll(c, tab=TAB_A, slug="flow"):
    return c.post(f"/api/workflows/{slug}/canvas-gestures/{tab}/poll")


def _ack(c, cid, status="active", tab=TAB_A, slug="flow"):
    return c.post(f"/api/workflows/{slug}/canvas-gestures/{tab}/ack", json={"id": cid, "status": status})


def test_poll_returns_no_command(client):
    r = _poll(client)
    assert r.status_code == 200 and r.json() == {"command": None}


def test_routes_are_owner_only(client, operator):
    assert _poll(operator).status_code == 403
    assert _ack(operator, "x").status_code == 403
    assert operator.post(f"/api/workflows/flow/canvas-gestures/{TAB_A}/disconnect").status_code == 403
    assert client.app.state.canvas_gestures.tab_count() == 0


def test_routes_need_sign_in(client):
    client.headers.pop("Authorization")
    assert _poll(client).status_code == 401


def test_pending_remote_device_is_refused(client):
    remote = RemoteClient(client)
    r = _poll(remote)
    assert r.status_code == 403 and r.json()["detail"] == {"error": "device_pending"}
    assert client.app.state.canvas_gestures.tab_count() == 0


def test_allowed_remote_device_binds_its_tab(client, allowed_remote):
    assert _poll(allowed_remote).status_code == 200
    assert _poll(client).status_code == 403  # the same tab id from this machine is another device


def test_bad_tab_id_422(client):
    assert _poll(client, tab="x").status_code == 422
    assert _poll(client, tab="a" * 200).status_code == 422


def test_ack_rejects_unknown_status(client):
    _poll(client)
    assert _ack(client, "x", status="on").status_code == 422


def test_ack_unknown_command_404(client):
    _poll(client)
    assert _ack(client, "nope").status_code == 404


def test_disconnect_route(client):
    _poll(client)
    r = client.post(f"/api/workflows/flow/canvas-gestures/{TAB_A}/disconnect")
    assert r.status_code == 204
    assert client.app.state.canvas_gestures.tab_count() == 0


def test_ack_route_answers_a_dispatch(client):
    """A dispatch on the app's loop, answered through the HTTP poll and ack."""
    from conftest import link_pause_and_resume

    link_pause_and_resume(client)
    broker = client.app.state.canvas_gestures
    _poll(client)
    out = {}

    def run():
        try:
            out["r"] = client.portal.call(broker.dispatch, "flow", "start")
        except Exception as e:  # noqa: BLE001
            out["e"] = e

    t = threading.Thread(target=run)
    t.start()
    cmd = None
    end = time.monotonic() + 5
    while cmd is None and time.monotonic() < end:
        cmd = _poll(client).json()["command"]
    assert cmd and cmd["action"] == "start"
    assert _ack(client, cmd["id"]).status_code == 204
    t.join(5)
    assert out == {"r": "active"}


def test_poll_body_carries_the_session(client):
    r = client.post(f"/api/workflows/flow/canvas-gestures/{TAB_A}/poll", json={"session": "active"})
    assert r.status_code == 200 and r.json() == {"command": None}
    for bad in ("on", "", None, 1):
        r = client.post(f"/api/workflows/flow/canvas-gestures/{TAB_B}/poll", json={"session": bad})
        assert r.status_code == 422, bad


def test_deny_drops_the_devices_leases_at_once(client, allowed_remote):
    assert _poll(allowed_remote).status_code == 200
    _poll(client, tab=TAB_B)
    assert client.app.state.canvas_gestures.tab_count() == 2
    assert client.post(f"/api/devices/{allowed_remote.device}/deny").status_code == 200
    assert client.app.state.canvas_gestures.tab_count() == 1
    assert client.app.state.shell_lock is not None


def test_forget_drops_the_devices_leases_at_once(client, allowed_remote):
    assert _poll(allowed_remote).status_code == 200
    assert client.delete(f"/api/devices/{allowed_remote.device}").status_code in (200, 204)
    assert client.app.state.canvas_gestures.tab_count() == 0


# --- final fix wave --------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["tracking_failed", "tracking_slow"])
async def test_tracking_statuses_answer_a_start_and_leave_the_tab_idle(broker, status):
    """The desktop could not load hand tracking (failed, or too slow): its own answer, no camera."""
    broker.poll("flow", TAB_A, None)
    task, cmd = await _dispatch_until_queued(broker, "flow", "start")
    broker.ack("flow", TAB_A, None, cmd["id"], status)
    assert await task == status
    # The tab is idle again: a stop with it the only tab just goes to it, not to a holder.
    assert broker._tabs[("flow", TAB_A)].session == "idle"


@pytest.mark.parametrize("status", ["tracking_failed", "tracking_slow"])
def test_ack_route_accepts_tracking_statuses(client, status):
    _poll(client)
    # an unknown command is 404, not 422: the status itself is accepted
    assert _ack(client, "nope", status=status).status_code == 404


def _access_record(path: str):
    import logging

    return logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                             ("127.0.0.1:5000", "POST", path, "1.1", 200), None)


def test_access_log_drops_gesture_polls_only(client):
    import logging

    access = logging.getLogger("uvicorn.access")
    assert not access.filter(_access_record(f"/api/workflows/flow/canvas-gestures/{TAB_A}/poll"))
    assert access.filter(_access_record(f"/api/workflows/flow/canvas-gestures/{TAB_A}/ack"))
    assert access.filter(_access_record(f"/api/workflows/flow/canvas-gestures/{TAB_A}/disconnect"))
    assert access.filter(_access_record("/api/workflows/flow/poll"))
    assert access.filter(_access_record("/api/workflows"))


def test_access_log_filter_is_installed_once(client):
    import logging

    from app.main import create_app

    create_app(client.app.state.settings)
    access = logging.getLogger("uvicorn.access")
    assert sum(type(f).__name__ == "QuietGesturePolls" for f in access.filters) == 1


# --- Pause and Resume must be linked (body-moves plan, Task 1) ----------------------------------


async def test_the_broker_refuses_a_start_while_not_ready(broker):
    from app.api.canvas_gestures import NOT_READY

    broker.ready = lambda: False
    broker.poll("flow", TAB_A, None)
    with pytest.raises(GestureRefused) as e:
        await broker.dispatch("flow", "start")
    assert (e.value.status_code, e.value.detail) == (409, NOT_READY)
    assert broker.poll("flow", TAB_A, None) is None  # nothing was queued
    task, cmd = await _dispatch_until_queued(broker, "flow", "stop")  # a stop still goes out
    broker.ack("flow", TAB_A, None, cmd["id"], "stopped")
    assert await task == "stopped"


def test_start_is_refused_until_pause_and_resume_are_linked(client):
    from app.api.canvas_gestures import NOT_READY
    from conftest import link_pause_and_resume
    from test_voice_api import FakeTranscriber
    from test_voice_api import _clip as voice_clip

    assert NOT_READY == "Set Pause and Resume moves in Settings → Moves first."
    _poll(client)
    client.app.state.transcriber = FakeTranscriber("start gestures")
    r = client.post("/api/workflows/flow/operator/voice", files=voice_clip())
    assert r.status_code == 409 and r.json()["detail"] == NOT_READY
    assert _poll(client).json()["command"] is None
    client.app.state.transcriber = FakeTranscriber("stop gestures")  # a stop still reaches the tab
    out = {}
    t = threading.Thread(target=lambda: out.update(r=client.post("/api/workflows/flow/operator/voice",
                                                                 files=voice_clip())))
    t.start()
    cmd = None
    end = time.monotonic() + 5
    while cmd is None and time.monotonic() < end:
        cmd = _poll(client).json()["command"]
    assert cmd and cmd["action"] == "stop"
    assert _ack(client, cmd["id"], "stopped").status_code == 204
    t.join(5)
    assert out["r"].status_code == 200 and out["r"].json()["gesture"]["status"] == "stopped"
    # Pause alone is not enough; Pause and Resume are.
    moves = link_pause_and_resume(client, resume=False)
    assert not client.app.state.moves.ready("desktop")
    assert client.put("/api/moves/links/desktop/resume", json={"move_id": moves[0]}).status_code == 204
    assert client.app.state.moves.ready("desktop")
    assert client.app.state.canvas_gestures.ready()


async def test_stop_all_stops_every_holder_everywhere(broker):
    broker.poll("flow", TAB_A, None, session="active")
    broker.poll("other", TAB_B, None, session="starting")
    broker.poll("flow", "tab-cccccccccccccccc", None)  # idle: gets nothing
    broker.poll("third", "tab-dddddddddddddddd", None)  # idle and alone: gets nothing either
    broker.stop_all()
    got = {}
    for _ in range(100):
        await asyncio.sleep(0)
        for slug, tab in (("flow", TAB_A), ("other", TAB_B)):
            if tab not in got and (cmd := broker.poll(slug, tab, None)) is not None:
                got[tab] = (slug, cmd)
        if len(got) == 2:
            break
    assert {c["action"] for _, c in got.values()} == {"stop"}
    assert broker.poll("flow", "tab-cccccccccccccccc", None) is None
    assert broker.poll("third", "tab-dddddddddddddddd", None) is None
    for tab, (slug, cmd) in got.items():
        broker.ack(slug, tab, None, cmd["id"], "stopped")
    await asyncio.sleep(0.01)


async def test_stop_all_says_why_and_a_voice_stop_does_not(broker):
    broker.poll("flow", TAB_A, None, session="active")
    broker.stop_all()
    cmd = None
    for _ in range(100):
        await asyncio.sleep(0)
        if (cmd := broker.poll("flow", TAB_A, None)) is not None:
            break
    assert cmd is not None and cmd["action"] == "stop" and cmd["reason"] == "unready"
    broker.ack("flow", TAB_A, None, cmd["id"], "stopped")
    await asyncio.sleep(0.01)
    voice = asyncio.create_task(broker.dispatch("flow", "stop"))
    got = None
    for _ in range(100):
        await asyncio.sleep(0)
        if (got := broker.poll("flow", TAB_A, None)) is not None:
            break
    assert got is not None and "reason" not in got
    broker.ack("flow", TAB_A, None, got["id"], "stopped")
    await voice


async def test_stop_all_without_a_running_session_sends_nothing(broker):
    broker.poll("flow", TAB_A, None)
    broker.stop_all()
    for _ in range(10):
        await asyncio.sleep(0)
    assert broker.poll("flow", TAB_A, None) is None


def _stop_reaches(client, change) -> None:
    """With the tab's camera on, `change()` (a Moves request) makes the broker send it a stop."""
    assert client.post(f"/api/workflows/flow/canvas-gestures/{TAB_A}/poll",
                       json={"session": "active"}).status_code == 200
    assert change().status_code == 204
    cmd = None
    end = time.monotonic() + 5
    while cmd is None and time.monotonic() < end:
        cmd = client.post(f"/api/workflows/flow/canvas-gestures/{TAB_A}/poll",
                          json={"session": "active"}).json()["command"]
    assert cmd and cmd["action"] == "stop"
    assert _ack(client, cmd["id"], "stopped").status_code == 204
    assert client.post(f"/api/workflows/flow/canvas-gestures/{TAB_A}/disconnect").status_code == 204


def test_unlinking_pause_or_resume_stops_a_running_session(client):
    from conftest import link_pause_and_resume

    pause, resume = link_pause_and_resume(client)
    _stop_reaches(client, lambda: client.put("/api/moves/links/desktop/pause", json={"move_id": None}))
    assert not client.app.state.moves.ready("desktop")
    _, resume = link_pause_and_resume(client)
    _stop_reaches(client, lambda: client.delete(f"/api/moves/{resume}"))
    assert not client.app.state.moves.ready("desktop")


def test_relinking_or_other_functions_do_not_stop_a_session(client):
    from conftest import link_pause_and_resume

    pause, resume = link_pause_and_resume(client)
    assert client.post(f"/api/workflows/flow/canvas-gestures/{TAB_A}/poll",
                       json={"session": "active"}).status_code == 200
    assert client.put("/api/moves/links/desktop/pause", json={"move_id": resume}).status_code == 204
    assert client.put("/api/moves/links/desktop/zoom", json={"move_id": pause}).status_code == 204
    assert client.put("/api/moves/links/desktop/zoom", json={"move_id": None}).status_code == 204
    # stop_all would have queued its stop before the request answered: nothing is in flight or waiting.
    broker = client.app.state.canvas_gestures
    assert not broker._stopping and broker.waiting("flow", TAB_A) is None


async def test_a_voice_stop_reaches_the_tab_a_move_carried_to_another_workflow(broker):
    # Gestures started on A; a change_workflow move carried the tab to B (it leaves A and polls B
    # with its camera on). The phone still says "stop gestures" on A, which has no holder now.
    broker.poll("flow-a", TAB_A, None, session="active")
    broker.disconnect("flow-a", TAB_A, None)
    broker.poll("flow-b", TAB_A, None, session="active")
    broker.poll("flow-c", TAB_B, None)  # idle elsewhere: gets nothing
    voice = asyncio.create_task(broker.dispatch("flow-a", "stop"))
    got = None
    for _ in range(100):
        await asyncio.sleep(0)
        if (got := broker.poll("flow-b", TAB_A, None)) is not None:
            break
    assert got is not None and got["action"] == "stop"
    assert broker.poll("flow-c", TAB_B, None) is None
    broker.ack("flow-b", TAB_A, None, got["id"], "stopped")
    assert await voice == "stopped"


async def test_a_voice_stop_with_nothing_running_anywhere_is_still_no_tab(broker):
    broker.poll("flow-b", TAB_A, None)  # idle on another workflow
    with pytest.raises(GestureRefused) as e:
        await broker.dispatch("flow-a", "stop")
    assert e.value.detail == NO_TAB
