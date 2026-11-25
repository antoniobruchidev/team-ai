"""The owner's taught body moves: store, links per place, "not a move" recordings (body-moves plan, Task 1)."""

import json
import stat

import pytest

from app.moves import FUNCTIONS, MoveStore


def _frame(t=0.0, pose=True, hands=(("left", 0.5),)):
    return {
        "t": t,
        "pose": [0.25] * 132 if pose else None,
        "hands": [{"side": side, "pts": [v] * 63} for side, v in hands],
    }


def _example(frames=3):
    return {"frames": [_frame(t=i / 30) for i in range(frames)]}


def _move(name="claw", place="desktop", examples=5, frames=3):
    return {"name": name, "place": place, "examples": [_example(frames) for _ in range(examples)]}


def _add(client, **kw):
    r = client.post("/api/moves", json=_move(**kw))
    assert r.status_code == 201, r.text
    return r.json()


def _link(client, place, function, move_id):
    return client.put(f"/api/moves/links/{place}/{function}", json={"move_id": move_id})


def test_a_move_round_trips(client):
    sent = _move()
    sent["examples"][0]["frames"][1] = _frame(t=0.5, pose=False, hands=(("left", 0.1), ("right", 0.9)))
    sent["examples"][1]["frames"][0] = _frame(hands=())
    r = client.post("/api/moves", json=sent)
    assert r.status_code == 201, r.text
    move = r.json()
    assert move["name"] == "claw" and move["place"] == "desktop"
    assert isinstance(move["id"], str) and len(move["id"]) == 12
    assert isinstance(move["created_at"], float)
    got = client.get("/api/moves").json()
    assert got["moves"] == [move]
    assert move["examples"] == sent["examples"]
    assert got["functions"] == [{"id": f, "kind": k} for f, k in FUNCTIONS]
    assert [f["id"] for f in got["functions"]] == [
        "pause", "resume", "change_workflow", "focus", "start_drag", "stop_drag", "zoom",
        "centre_on_focus", "select", "open", "pan", "stop_gestures"]
    kinds = {f["id"]: f["kind"] for f in got["functions"]}
    assert {f for f, k in kinds.items() if k == "continuous"} == {"zoom", "pan"}
    assert got["links"] == {"desktop": {}, "mobile": {}}
    assert got["idle"] == {"desktop": None, "mobile": None}


def test_moves_survive_a_restart(client, settings):
    move = _add(client)
    assert _link(client, "desktop", "focus", move["id"]).status_code == 204
    store = MoveStore(settings.data_dir / "moves.json")
    assert store.list()["moves"] == [move]
    assert store.list()["links"]["desktop"] == {"focus": move["id"]}


def test_examples_must_be_five_to_ten(client):
    for n in (0, 4, 11):
        assert client.post("/api/moves", json=_move(examples=n)).status_code == 422
    for n in (5, 10):
        assert client.post("/api/moves", json=_move(examples=n)).status_code == 201


def test_names_are_one_to_sixty_characters(client):
    assert client.post("/api/moves", json=_move(name="")).status_code == 422
    assert client.post("/api/moves", json=_move(name="   ")).status_code == 422
    assert client.post("/api/moves", json=_move(name="x" * 61)).status_code == 422
    assert _add(client, name="  x" * 20)["name"] == ("  x" * 20).strip()


def _with_frame(frame):
    body = _move()
    body["examples"][0]["frames"][0] = frame
    return body


@pytest.mark.parametrize("bad", [
    {"pose": ["0.5"] + [0.5] * 131},
    {"pose": [{"x": 1}] + [0.5] * 131},
    {"pose": [[0.5]] + [0.5] * 131},
    {"pose": [True] + [0.5] * 131},
    {"pose": [0.5] * 131},
    {"pose": [0.5] * 133},
    {"pose": {"x": 1}},
    {"hands": [{"side": "left", "pts": ["1"] + [0.5] * 62}]},
    {"hands": [{"side": "left", "pts": [{"x": 0}] + [0.5] * 62}]},
    {"hands": [{"side": "left", "pts": [0.5] * 62}]},
    {"hands": [{"side": "left", "pts": [0.5] * 64}]},
    {"hands": [{"side": "middle", "pts": [0.5] * 63}]},
    {"hands": [{"side": "left", "pts": [0.5] * 63}]} | {"extra": 1},
    {"hands": [{"side": "left", "pts": [0.5] * 63, "score": 1}]},
    {"hands": [{"side": "left", "pts": [0.5] * 63}] * 3},
    {"t": "0"},
    {"t": None},
])
def test_an_example_is_numbers_only(client, bad):
    frame = _frame() | bad
    r = client.post("/api/moves", json=_with_frame(frame))
    assert r.status_code == 422, (bad, r.text)
    assert client.get("/api/moves").json()["moves"] == []


def test_an_example_has_one_to_120_frames(client):
    assert client.post("/api/moves", json=_move(frames=0)).status_code == 422
    assert client.post("/api/moves", json=_move(frames=121)).status_code == 422
    assert client.post("/api/moves", json=_move(frames=120)).status_code == 201


def test_non_finite_numbers_are_refused(client):
    body = json.dumps(_move()).replace("0.25", "NaN", 1)
    r = client.post("/api/moves", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 422
    body = json.dumps(_move()).replace("0.25", "1e999", 1)
    r = client.post("/api/moves", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 422
    r = client.post("/api/moves", content=b"{not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 422


def test_a_body_over_two_megabytes_is_413(client):
    body = json.dumps(_move()).encode()
    big = body[:-1] + b',"pad":"' + b"x" * (2 * 1024 * 1024) + b'"}'
    r = client.post("/api/moves", content=big, headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    r = client.put("/api/moves/idle/desktop", content=big, headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    assert client.get("/api/moves").json()["moves"] == []


def test_place_and_function_are_checked(client):
    assert client.post("/api/moves", json=_move(place="tablet")).status_code == 422
    move = _add(client)
    assert _link(client, "tablet", "pause", move["id"]).status_code == 422
    assert _link(client, "desktop", "dance", move["id"]).status_code == 422
    assert _link(client, "desktop", "pause", "no-such-move").status_code == 404
    r = _link(client, "mobile", "pause", move["id"])
    assert r.status_code == 409 and "desktop" in r.json()["detail"]
    assert client.put("/api/moves/idle/tablet", json={"example": None}).status_code == 422
    assert client.get("/api/moves").json()["links"] == {"desktop": {}, "mobile": {}}


def test_a_move_can_serve_several_functions_one_move_per_function(client):
    a, b = _add(client, name="a"), _add(client, name="b")
    assert _link(client, "desktop", "focus", a["id"]).status_code == 204
    assert _link(client, "desktop", "select", a["id"]).status_code == 204
    assert _link(client, "desktop", "focus", b["id"]).status_code == 204
    assert client.get("/api/moves").json()["links"]["desktop"] == {"focus": b["id"], "select": a["id"]}
    assert _link(client, "desktop", "focus", None).status_code == 204
    assert _link(client, "desktop", "focus", None).status_code == 204  # unlinking twice is fine
    assert client.get("/api/moves").json()["links"]["desktop"] == {"select": a["id"]}


def test_deleting_a_move_clears_its_links(client):
    a, b = _add(client, name="a"), _add(client, name="b")
    m = _add(client, name="m", place="mobile")
    for fn in ("pause", "zoom"):
        assert _link(client, "desktop", fn, a["id"]).status_code == 204
    assert _link(client, "desktop", "resume", b["id"]).status_code == 204
    assert _link(client, "mobile", "pause", m["id"]).status_code == 204
    assert client.delete(f"/api/moves/{a['id']}").status_code == 204
    got = client.get("/api/moves").json()
    assert [x["id"] for x in got["moves"]] == [b["id"], m["id"]]
    assert got["links"] == {"desktop": {"resume": b["id"]}, "mobile": {"pause": m["id"]}}
    assert client.delete(f"/api/moves/{a['id']}").status_code == 404


def test_store_delete_returns_the_links_it_cleared(tmp_path):
    store = MoveStore(tmp_path / "moves.json")
    examples = [_example() for _ in range(5)]
    a = store.add("a", "desktop", examples)
    store.link("desktop", "pause", a["id"])
    store.link("desktop", "zoom", a["id"])
    assert sorted(store.delete(a["id"])) == [("desktop", "pause"), ("desktop", "zoom")]


def test_idle_holds_one_example_per_place(client):
    first, second = _example(frames=900), _example(frames=2)
    assert client.put("/api/moves/idle/desktop", json={"example": first}).status_code == 204
    assert client.get("/api/moves").json()["idle"] == {"desktop": first, "mobile": None}
    assert client.put("/api/moves/idle/desktop", json={"example": second}).status_code == 204
    assert client.put("/api/moves/idle/mobile", json={"example": first}).status_code == 204
    assert client.get("/api/moves").json()["idle"] == {"desktop": second, "mobile": first}
    assert client.put("/api/moves/idle/desktop", json={"example": _example(frames=901)}).status_code == 422
    assert client.put("/api/moves/idle/desktop", json={"example": _example(frames=0)}).status_code == 422
    assert client.put("/api/moves/idle/desktop", json={"example": None}).status_code == 204
    assert client.get("/api/moves").json()["idle"] == {"desktop": None, "mobile": first}


def test_moves_are_owner_only(client, operator):
    move = _add(client)
    assert operator.get("/api/moves").status_code == 403
    assert operator.post("/api/moves", json=_move()).status_code == 403
    assert operator.delete(f"/api/moves/{move['id']}").status_code == 403
    assert _link(operator, "desktop", "pause", move["id"]).status_code == 403
    assert operator.put("/api/moves/idle/desktop", json={"example": None}).status_code == 403
    client.headers.pop("Authorization")
    assert client.get("/api/moves").status_code == 401
    assert client.post("/api/moves", json=_move()).status_code == 401
    assert client.delete(f"/api/moves/{move['id']}").status_code == 401
    assert _link(client, "desktop", "pause", move["id"]).status_code == 401
    assert client.put("/api/moves/idle/desktop", json={"example": None}).status_code == 401


def test_the_file_is_private(client, settings):
    _add(client)
    path = settings.data_dir / "moves.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert client.put("/api/moves/idle/desktop", json={"example": _example()}).status_code == 204
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_an_unreadable_file_is_kept_aside(tmp_path):
    path = tmp_path / "moves.json"
    path.write_text("{broken")
    store = MoveStore(path)
    assert store.list()["moves"] == []
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("moves.json.unreadable")]


def test_ready_needs_pause_and_resume_on_that_place(tmp_path):
    store = MoveStore(tmp_path / "moves.json")
    examples = [_example() for _ in range(5)]
    a = store.add("a", "desktop", examples)
    assert not store.ready("desktop")
    store.link("desktop", "pause", a["id"])
    assert not store.ready("desktop")
    store.link("desktop", "resume", a["id"])
    assert store.ready("desktop") and not store.ready("mobile")


def test_on_unready_is_called_when_pause_or_resume_goes(tmp_path):
    store = MoveStore(tmp_path / "moves.json")
    calls = []
    store.on_unready = calls.append
    examples = [_example() for _ in range(5)]
    a, b = store.add("a", "desktop", examples), store.add("b", "desktop", examples)
    store.link("desktop", "pause", a["id"])
    store.link("desktop", "resume", b["id"])
    store.link("desktop", "pause", b["id"])  # relinked to another move: still ready
    store.link("desktop", "zoom", None)
    assert calls == []
    store.link("desktop", "resume", None)
    assert calls == ["desktop"]
    store.link("desktop", "resume", a["id"])
    store.delete(b["id"])  # held pause
    assert calls == ["desktop", "desktop"]
    store.delete(a["id"])  # held resume: any Pause or Resume link cleared tells the broker
    assert calls == ["desktop", "desktop", "desktop"]
