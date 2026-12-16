"""The Operator's camera routes: what the TV looks at, and who may move it."""

import asyncio
import json
import logging

from conftest import OperatorClient
from runs_helpers import save
from app.tv.camera import Camera
from test_ws import _recv
from test_ws_tv import _connect, _next, _opening, _tv


def _box(bid, title, *nodes):
    return {"id": bid, "type": "group", "title": title,
            "config": {"nodes": list(nodes), "edges": [], "inputs": [], "outputs": []}}


def _text(nid, title):
    return {"id": nid, "type": "text", "title": title, "config": {"text": "hi"}}


def _flow(client):
    return save(client, "Flow", [_box("b1", "Inner", _text("render", "render")), _text("c", "Lonely")], [])


def _camera(operator, action, name=None, slug="flow"):
    body = {"action": action} if name is None else {"action": action, "name": name}
    return operator.post(f"/api/workflows/{slug}/tv/camera", json=body)


def _casting(operator, slug="flow"):
    return operator.get(f"/api/workflows/{slug}/tv/casting")


def test_casting_follows_open_feeds(client, operator):
    _flow(client)
    assert _casting(operator).json() == {"casting": False}
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        assert _casting(operator).json() == {"casting": True}
    assert _casting(operator).json() == {"casting": False}


def test_camera_routes_refuse_owner_other_operator_box_agent_and_tv_token(client, operator):
    _flow(client)
    save(client, "Other", [], [])
    box_agent = {"Authorization": f"Bearer {client.app.state.tokens.issue_box('flow', 'b1')}"}
    tv = {"Authorization": f"Bearer {_tv(client, 'flow')}"}
    other = OperatorClient(client, "other")
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        for who in (client, other):
            assert who.get("/api/workflows/flow/tv/casting").status_code == 403
            assert who.post("/api/workflows/flow/tv/camera", json={"action": "back"}).status_code == 403
        for headers, code in ((tv, 401), (box_agent, 403)):
            assert client.get("/api/workflows/flow/tv/casting", headers=headers).status_code == code
            assert client.post("/api/workflows/flow/tv/camera", json={"action": "back"},
                               headers=headers).status_code == code


def test_camera_set_runs_on_the_event_loop(client, operator):
    _flow(client)
    casts = client.app.state.tv_casts
    real, ran_on_loop = casts.set, []

    def watching(slug, cam):
        try:
            asyncio.get_running_loop()
            ran_on_loop.append(True)
        except RuntimeError:  # a threadpool thread: put_nowait would not wake the feed
            ran_on_loop.append(False)
        real(slug, cam)

    casts.set = watching
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        assert _camera(operator, "focus", "render").status_code == 200
        assert _next(ws, 5.0)["focus"] == "b1.render"
    assert ran_on_loop and all(ran_on_loop)


def test_camera_refused_when_not_casting(client, operator):
    _flow(client)
    r = _camera(operator, "focus", "render")
    assert r.status_code == 409 and r.json() == {"error": "not_casting"}


def test_feed_sends_camera_after_snapshot(client):
    _flow(client)
    with _connect(client, _tv(client, "flow")) as ws:
        kinds = [_next(ws) for _ in range(3)]
    assert [m["type"] for m in kinds] == ["hello", "snapshot", "camera"]
    cam = kinds[2]
    assert cam["path"] == [] and cam["focus"] is None and cam["boxes"] == [] and cam["v"] == 1


def test_focus_reaches_every_feed_of_the_workflow(client, operator):
    _flow(client)
    with _connect(client, _tv(client, "flow")) as a, _connect(client, _tv(client, "flow")) as b:
        _opening(a), _opening(b)
        r = _camera(operator, "focus", "render")
        assert r.status_code == 200, r.text
        assert r.json() == {"camera": {"path": ["b1"], "focus": "b1.render"}, "changed": True}
        for ws in (a, b):
            msg = _next(ws)
            assert msg["type"] == "camera" and msg["path"] == ["b1"] and msg["focus"] == "b1.render"
            assert msg["boxes"][0]["node"] == "b1"
        again = _camera(operator, "focus", "render")
        assert again.status_code == 200 and again.json()["changed"] is False


def test_a_new_feed_starts_at_the_current_camera(client, operator):
    _flow(client)
    with _connect(client, _tv(client, "flow")) as a:
        _opening(a)
        _camera(operator, "open", "Inner")
        with _connect(client, _tv(client, "flow")) as b:
            _opening_raw = [_next(b) for _ in range(3)]
            assert _opening_raw[2]["path"] == ["b1"]


def test_feed_reconciles_camera_on_edit(client, operator):
    wf = _flow(client)
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        _camera(operator, "focus", "render")
        assert _next(ws)["focus"] == "b1.render"
        wf = client.get("/api/workflows/flow").json()["workflow"]
        box = next(n for n in wf["nodes"] if n["id"] == "b1")
        box["config"]["nodes"] = []
        assert client.put("/api/workflows/flow", json=wf).status_code == 200
        seen = []
        while not (seen and seen[-1]["type"] == "camera"):
            seen.append(_next(ws))
        assert seen[-1]["path"] == ["b1"] and seen[-1]["focus"] is None


def test_an_edit_inside_the_open_box_reaches_the_tv(client, operator):
    _flow(client)
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        _camera(operator, "open", "Inner")
        assert _next(ws)["path"] == ["b1"]
        wf = client.get("/api/workflows/flow").json()["workflow"]
        box = next(n for n in wf["nodes"] if n["id"] == "b1")
        box["config"]["nodes"].append(_text("extra", "Extra"))
        assert client.put("/api/workflows/flow", json=wf).status_code == 200
        seen = []
        while not (seen and seen[-1]["type"] == "camera"):
            seen.append(_next(ws, timeout=5.0))
        assert "workflow_changed" in [m["type"] for m in seen]
        cam = seen[-1]
        assert cam["path"] == ["b1"] and cam["focus"] is None
        assert [n["id"] for n in cam["boxes"][-1]["graph"]["nodes"]] == ["render", "extra"]
        assert "b1.extra" in cam["ports"]


def test_a_camera_whose_box_is_gone_does_not_close_the_feed(client, operator):
    _flow(client)
    casts = client.app.state.tv_casts
    with _connect(client, _tv(client, "flow")) as a:
        _opening(a)
        casts._cameras["flow"] = Camera(("gone",))  # stale: its box is not in this workflow
        with _connect(client, _tv(client, "flow")) as b:  # the post-snapshot message
            cam = [_next(b) for _ in range(3)][2]
            assert cam["type"] == "camera" and cam["path"] == []
            casts._queues["flow"][0].put_nowait(Camera(("gone",)))  # the queue branch of the first feed
            assert _next(a, 5.0)["path"] == []
            assert _camera(operator, "focus", "render").status_code == 200
            assert _next(a, 5.0)["focus"] == "b1.render"


def test_back_at_top_changes_nothing(client, operator):
    _flow(client)
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        r = _camera(operator, "back")
        assert r.status_code == 200
        assert r.json() == {"camera": {"path": [], "focus": None}, "changed": False}


def test_back_and_zoom_out_walk_up(client, operator):
    _flow(client)
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        _camera(operator, "focus", "render")
        assert _camera(operator, "zoom_out").json()["camera"] == {"path": ["b1"], "focus": None}
        assert _camera(operator, "back").json()["camera"] == {"path": [], "focus": None}


def test_errors(client, operator):
    _flow(client)
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        r = _camera(operator, "focus", "nothing like it")
        assert r.status_code == 404 and r.json() == {"error": "no_match"}
        r = _camera(operator, "open", "Lonely")
        assert r.status_code == 404 and r.json() == {"error": "not_a_box"}
        assert _camera(operator, "focus").status_code == 422
        assert _camera(operator, "open").status_code == 422


def test_ambiguous_name_lists_candidates(client, operator):
    save(client, "Flow", [_text("t1", "Same"), _text("t2", "Same")], [])
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        r = _camera(operator, "focus", "Same")
        assert r.status_code == 409
        body = r.json()
        assert body["error"] == "ambiguous"
        assert {c["id"] for c in body["candidates"]} == {"t1", "t2"}


def test_camera_works_in_monitor_mode(client, operator):
    _flow(client)
    assert client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"}).status_code == 200
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        assert _camera(operator, "focus", "render").status_code == 200


def test_casting_poll_is_not_logged():
    from app.main import QuietGesturePolls

    def record(method, path):
        return logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                                 ("127.0.0.1:1", method, path, "1.1", 200), None)

    f = QuietGesturePolls()
    assert not f.filter(record("GET", "/api/workflows/x/tv/casting"))
    assert f.filter(record("POST", "/api/workflows/x/tv/camera"))
    assert f.filter(record("GET", "/api/workflows/x/runs"))
