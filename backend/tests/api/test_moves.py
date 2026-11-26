"""The owner's taught body moves: store, links per place, "not a move" recordings (body-moves plan, Task 1)."""

import json
import random
import stat

import pytest

from app.moves import FUNCTIONS, MAX_MOVES, MoveStore


def _frame(t=0.0, pose=True, hands=(("left", 0.5),), world=False):
    return {
        "t": t,
        "pose": [0.25] * 132 if pose else None,
        "world": [-0.125] * 99 if world else None,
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


def _json(client, method, url, raw: bytes):
    return client.request(method, url, content=raw, headers={"Content-Type": "application/json"})


def test_a_move_round_trips(client):
    sent = _move()
    sent["examples"][0]["frames"][1] = _frame(t=0.5, pose=False, hands=(("left", 0.1), ("right", 0.9)))
    sent["examples"][1]["frames"][0] = _frame(hands=())
    sent["examples"][2]["frames"][0] = _frame(world=True)
    absent = _frame()
    del absent["world"]  # absent is null
    sent["examples"][3]["frames"][0] = absent
    r = client.post("/api/moves", json=sent)
    assert r.status_code == 201, r.text
    summary = r.json()
    assert set(summary) == {"id", "name", "place", "created_at", "example_count"}
    assert summary["name"] == "claw" and summary["place"] == "desktop" and summary["example_count"] == 5
    assert isinstance(summary["id"], str) and len(summary["id"]) == 12
    assert isinstance(summary["created_at"], float)
    got = client.get("/api/moves").json()
    assert got["moves"] == [summary]
    full = client.get(f"/api/moves/{summary['id']}").json()
    sent["examples"][3]["frames"][0]["world"] = None
    assert full == summary | {"examples": sent["examples"]}
    assert got["functions"] == [{"id": f, "kind": k} for f, k in FUNCTIONS]
    assert [f["id"] for f in got["functions"]] == [
        "pause", "resume", "change_workflow", "focus", "start_drag", "stop_drag", "zoom",
        "centre_on_focus", "select", "open", "remove", "undo", "pan", "stop_gestures"]
    kinds = {f["id"]: f["kind"] for f in got["functions"]}
    assert {f for f, k in kinds.items() if k == "continuous"} == {"zoom", "pan"}
    assert got["links"] == {"desktop": {}, "mobile": {}}
    assert got["idle"] == {"desktop": False, "mobile": False}
    assert client.get("/api/moves/nope").status_code == 404


def test_the_list_stays_small_and_examples_live_in_their_own_files(client, settings):
    move = _add(client, frames=60, examples=10)
    meta = settings.data_dir / "moves.json"
    assert len(meta.read_bytes()) < 4096
    examples = settings.data_dir / "moves" / f"{move['id']}.json"
    assert json.loads(examples.read_text())["examples"][0]["frames"][0] == _frame()
    assert len(client.get("/api/moves").content) < 4096
    assert client.put("/api/moves/idle/desktop", json={"example": _example(100)}).status_code == 204
    assert (settings.data_dir / "moves" / "idle-desktop.json").is_file()
    assert len(meta.read_bytes()) < 4096


def test_moves_survive_a_restart(client, settings):
    move = _add(client)
    assert _link(client, "desktop", "focus", move["id"]).status_code == 204
    assert client.put("/api/moves/idle/mobile", json={"example": _example(4)}).status_code == 204
    store = MoveStore(settings.data_dir)
    assert store.list()["moves"] == [move]
    assert store.list()["links"]["desktop"] == {"focus": move["id"]}
    assert store.list()["idle"] == {"desktop": False, "mobile": True}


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
    {"world": [0.5] * 98},
    {"world": [0.5] * 100},
    {"world": ["0.5"] + [0.5] * 98},
    {"world": [[0.5]] + [0.5] * 98},
    {"world": [False] + [0.5] * 98},
    {"world": {"x": 1}},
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


def test_an_example_may_keep_the_camera_aspect(client):
    sent = _move()
    sent["examples"][0]["aspect"] = 16 / 9
    sent["examples"][1]["aspect"] = 4
    sent["examples"][2]["aspect"] = 0.25
    r = client.post("/api/moves", json=sent)
    assert r.status_code == 201, r.text
    full = client.get(f"/api/moves/{r.json()['id']}").json()
    assert [e.get("aspect") for e in full["examples"]] == [16 / 9, 4, 0.25, None, None]
    assert "aspect" not in full["examples"][3]  # none sent, none stored
    for bad in (0.2, 4.5, 0, -1, "1.5", True, None):
        body = _move()
        body["examples"][0]["aspect"] = bad
        if bad is None:
            assert client.post("/api/moves", json=body).status_code == 201
            continue
        assert client.post("/api/moves", json=body).status_code == 422, bad
    raw = json.dumps(_move() | {"examples": [_example() | {"aspect": 1.5}] * 5}).replace("1.5", "NaN")
    assert _json(client, "POST", "/api/moves", raw.encode()).status_code == 422
    idle = _example(frames=4) | {"aspect": 4 / 3}
    assert client.put("/api/moves/idle/desktop", json={"example": idle}).status_code == 204
    assert client.get("/api/moves/idle/desktop").json() == {"example": idle}
    assert client.put("/api/moves/idle/desktop", json={"example": idle | {"aspect": 9}}).status_code == 422


def test_an_example_has_one_to_120_frames(client):
    assert client.post("/api/moves", json=_move(frames=0)).status_code == 422
    assert client.post("/api/moves", json=_move(frames=121)).status_code == 422
    assert client.post("/api/moves", json=_move(frames=120)).status_code == 201


def test_non_finite_numbers_are_refused(client):
    body = json.dumps(_move()).replace("0.25", "NaN", 1)
    assert _json(client, "POST", "/api/moves", body.encode()).status_code == 422
    body = json.dumps(_move()).replace("0.25", "1e999", 1)
    assert _json(client, "POST", "/api/moves", body.encode()).status_code == 422
    body = json.dumps(_with_frame(_frame(world=True))).replace("-0.125", "Infinity", 1)
    assert _json(client, "POST", "/api/moves", body.encode()).status_code == 422
    assert _json(client, "POST", "/api/moves", b"{not json").status_code == 422


def _real_number(rng):
    return round(rng.uniform(-1, 1), 4)


def test_a_full_size_real_move_is_accepted(client):
    """10 examples x 120 frames, pose and two hands each, numbers at 4 decimals, as the browser sends."""
    rng = random.Random(7)
    examples = [{"frames": [{
        "t": round(i / 30, 4),
        "pose": [_real_number(rng) for _ in range(132)],
        "world": [_real_number(rng) for _ in range(99)],
        "hands": [{"side": s, "pts": [_real_number(rng) for _ in range(63)]} for s in ("left", "right")],
    } for i in range(120)]} for _ in range(10)]
    raw = json.dumps({"name": "claw", "place": "desktop", "examples": examples}, separators=(",", ":")).encode()
    assert 3 * 1024 * 1024 < len(raw) < 4 * 1024 * 1024
    r = _json(client, "POST", "/api/moves", raw)
    assert r.status_code == 201, r.text[:300]
    assert client.get(f"/api/moves/{r.json()['id']}").json()["examples"] == examples


def test_a_body_over_four_megabytes_is_413(client):
    body = json.dumps(_move()).encode()
    big = body[:-1] + b',"pad":"' + b"x" * (4 * 1024 * 1024) + b'"}'
    r = _json(client, "POST", "/api/moves", big)
    assert r.status_code == 413 and r.json()["detail"] == "a moves request is at most 4 MB"
    assert _json(client, "PUT", "/api/moves/idle/desktop", big).status_code == 413
    move = _add(client)
    small = json.dumps({"move_id": move["id"], "pad": "x" * 5000}).encode()
    assert _json(client, "PUT", "/api/moves/links/desktop/pause", small).status_code == 413
    assert [m["id"] for m in client.get("/api/moves").json()["moves"]] == [move["id"]]


def test_the_store_holds_at_most_forty_moves(client):
    assert MAX_MOVES == 40
    for i in range(MAX_MOVES):
        _add(client, name=f"m{i}", examples=5, frames=1)
    r = client.post("/api/moves", json=_move(frames=1))
    assert r.status_code == 409
    assert len(client.get("/api/moves").json()["moves"]) == MAX_MOVES


def test_place_and_function_are_checked(client):
    assert client.post("/api/moves", json=_move(place="tablet")).status_code == 422
    move = _add(client)
    assert _link(client, "tablet", "pause", move["id"]).status_code == 422
    assert _link(client, "desktop", "dance", move["id"]).status_code == 422
    assert _link(client, "desktop", "pause", "no-such-move").status_code == 404
    r = _link(client, "mobile", "pause", move["id"])
    assert r.status_code == 409 and "desktop" in r.json()["detail"]
    assert client.put("/api/moves/idle/tablet", json={"example": None}).status_code == 422
    assert client.get("/api/moves/idle/tablet").status_code == 422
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


def test_deleting_a_move_clears_its_links_and_its_file(client, settings):
    a, b = _add(client, name="a"), _add(client, name="b")
    m = _add(client, name="m", place="mobile")
    for fn in ("pause", "zoom"):
        assert _link(client, "desktop", fn, a["id"]).status_code == 204
    assert _link(client, "desktop", "resume", b["id"]).status_code == 204
    assert _link(client, "mobile", "pause", m["id"]).status_code == 204
    assert (settings.data_dir / "moves" / f"{a['id']}.json").is_file()
    assert client.delete(f"/api/moves/{a['id']}").status_code == 204
    assert not (settings.data_dir / "moves" / f"{a['id']}.json").exists()
    got = client.get("/api/moves").json()
    assert [x["id"] for x in got["moves"]] == [b["id"], m["id"]]
    assert got["links"] == {"desktop": {"resume": b["id"]}, "mobile": {"pause": m["id"]}}
    assert client.delete(f"/api/moves/{a['id']}").status_code == 404
    assert client.get(f"/api/moves/{a['id']}").status_code == 404


async def test_store_delete_returns_the_links_it_cleared(tmp_path):
    store = MoveStore(tmp_path)
    a = await store.add("a", "desktop", [_example() for _ in range(5)])
    await store.link("desktop", "pause", a["id"])
    await store.link("desktop", "zoom", a["id"])
    assert sorted(await store.delete(a["id"])) == [("desktop", "pause"), ("desktop", "zoom")]


def test_idle_holds_one_example_per_place(client):
    first, second = _example(frames=900), _example(frames=2)
    assert client.get("/api/moves/idle/desktop").json() == {"example": None}
    assert client.put("/api/moves/idle/desktop", json={"example": first}).status_code == 204
    assert client.get("/api/moves").json()["idle"] == {"desktop": True, "mobile": False}
    assert client.get("/api/moves/idle/desktop").json() == {"example": first}
    assert client.put("/api/moves/idle/desktop", json={"example": second}).status_code == 204
    assert client.put("/api/moves/idle/mobile", json={"example": first}).status_code == 204
    assert client.get("/api/moves/idle/desktop").json() == {"example": second}
    assert client.get("/api/moves/idle/mobile").json() == {"example": first}
    assert client.put("/api/moves/idle/desktop", json={"example": _example(frames=901)}).status_code == 422
    assert client.put("/api/moves/idle/desktop", json={"example": _example(frames=0)}).status_code == 422
    assert client.put("/api/moves/idle/desktop", json={"example": None}).status_code == 204
    assert client.get("/api/moves").json()["idle"] == {"desktop": False, "mobile": True}
    assert client.get("/api/moves/idle/desktop").json() == {"example": None}


def test_moves_are_owner_only(client, operator):
    move = _add(client)
    calls = [
        ("GET", "/api/moves", None), ("GET", f"/api/moves/{move['id']}", None),
        ("GET", "/api/moves/idle/desktop", None), ("POST", "/api/moves", _move()),
        ("DELETE", f"/api/moves/{move['id']}", None),
        ("PUT", "/api/moves/links/desktop/pause", {"move_id": move["id"]}),
        ("PUT", "/api/moves/idle/desktop", {"example": None}),
    ]
    for method, url, body in calls:
        assert operator.request(method, url, json=body).status_code == 403, url
    client.headers.pop("Authorization")
    for method, url, body in calls:
        assert client.request(method, url, json=body).status_code == 401, url


def test_the_files_are_private(client, settings):
    move = _add(client)
    assert client.put("/api/moves/idle/desktop", json={"example": _example()}).status_code == 204
    for path in (settings.data_dir / "moves.json", settings.data_dir / "moves" / f"{move['id']}.json",
                 settings.data_dir / "moves" / "idle-desktop.json"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path


def test_an_unreadable_file_is_kept_aside(tmp_path):
    (tmp_path / "moves.json").write_text("{broken")
    store = MoveStore(tmp_path)
    assert store.list()["moves"] == []
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("moves.json.unreadable")]


async def test_an_unreadable_examples_file_drops_only_that_move(tmp_path, caplog):
    store = MoveStore(tmp_path)
    a = await store.add("a", "desktop", [_example() for _ in range(5)])
    b = await store.add("b", "desktop", [_example() for _ in range(5)])
    await store.link("desktop", "pause", a["id"])
    await store.link("desktop", "resume", b["id"])
    (tmp_path / "moves" / f"{a['id']}.json").write_text("{broken")
    again = MoveStore(tmp_path)
    assert [m["id"] for m in again.list()["moves"]] == [b["id"]]
    assert again.list()["links"]["desktop"] == {"resume": b["id"]}
    assert [p.name for p in (tmp_path / "moves").iterdir() if p.name.startswith(f"{a['id']}.json.unreadable")]
    assert any(a["id"] in r.getMessage() for r in caplog.records)


async def test_an_unreadable_idle_file_is_dropped(tmp_path):
    store = MoveStore(tmp_path)
    await store.set_idle("desktop", _example())
    (tmp_path / "moves" / "idle-desktop.json").write_text("[]")
    again = MoveStore(tmp_path)
    assert again.list()["idle"]["desktop"] is False
    assert await again.get_idle("desktop") is None


async def test_unknown_link_keys_are_dropped_on_load(tmp_path, caplog):
    store = MoveStore(tmp_path)
    a = await store.add("a", "desktop", [_example() for _ in range(5)])
    await store.link("desktop", "pause", a["id"])
    meta = json.loads((tmp_path / "moves.json").read_text())
    meta["links"]["desktop"]["moonwalk"] = a["id"]
    meta["links"]["tablet"] = {"pause": a["id"]}
    (tmp_path / "moves.json").write_text(json.dumps(meta))
    again = MoveStore(tmp_path)
    assert [m["id"] for m in again.list()["moves"]] == [a["id"]]
    assert again.list()["links"] == {"desktop": {"pause": a["id"]}, "mobile": {}}
    assert not [p for p in tmp_path.iterdir() if "unreadable" in p.name]
    assert any("moonwalk" in r.getMessage() for r in caplog.records)


async def test_ready_needs_pause_and_resume_on_that_place(tmp_path):
    store = MoveStore(tmp_path)
    a = await store.add("a", "desktop", [_example() for _ in range(5)])
    assert not store.ready("desktop")
    await store.link("desktop", "pause", a["id"])
    assert not store.ready("desktop")
    await store.link("desktop", "resume", a["id"])
    assert store.ready("desktop") and not store.ready("mobile")


async def test_on_unready_is_called_when_pause_or_resume_goes(tmp_path):
    store = MoveStore(tmp_path)
    calls = []
    store.on_unready = calls.append
    examples = [_example() for _ in range(5)]
    a, b = await store.add("a", "desktop", examples), await store.add("b", "desktop", examples)
    await store.link("desktop", "pause", a["id"])
    await store.link("desktop", "resume", b["id"])
    await store.link("desktop", "pause", b["id"])  # relinked to another move: still ready
    await store.link("desktop", "zoom", None)
    assert calls == []
    await store.link("desktop", "resume", None)
    assert calls == ["desktop"]
    await store.link("desktop", "resume", a["id"])
    await store.delete(b["id"])  # held pause
    assert calls == ["desktop", "desktop"]
    await store.delete(a["id"])  # held resume: any Pause or Resume link cleared tells the broker
    assert calls == ["desktop", "desktop", "desktop"]


async def test_a_failed_save_changes_nothing(tmp_path):
    """The change is built on a copy and swapped in only once saved: a failed save leaves the store
    as it was (still ready, so nothing needs stopping) and a later change still tells."""
    store = MoveStore(tmp_path)
    calls = []
    store.on_unready = calls.append
    a = await store.add("a", "desktop", [_example() for _ in range(5)])
    await store.link("desktop", "pause", a["id"])
    await store.link("desktop", "resume", a["id"])
    real = store._write

    def failing(*args, **kw):
        raise OSError("disk full")

    store._write = failing
    with pytest.raises(OSError):
        await store.link("desktop", "pause", None)
    with pytest.raises(OSError):
        await store.delete(a["id"])
    with pytest.raises(OSError):
        await store.add("b", "desktop", [_example() for _ in range(5)])
    assert store.ready("desktop") and calls == []
    assert [m["id"] for m in store.list()["moves"]] == [a["id"]]
    assert sorted(p.name for p in (tmp_path / "moves").iterdir()) == [f"{a['id']}.json"]
    store._write = real
    await store.link("desktop", "pause", None)
    assert calls == ["desktop"] and not store.ready("desktop")
    assert not MoveStore(tmp_path).ready("desktop")


async def test_an_examples_file_that_cannot_be_removed_still_tells(tmp_path, monkeypatch):
    store = MoveStore(tmp_path)
    calls = []
    store.on_unready = calls.append
    a = await store.add("a", "desktop", [_example() for _ in range(5)])
    await store.link("desktop", "pause", a["id"])
    monkeypatch.setattr("pathlib.Path.unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(OSError("busy")))
    await store.delete(a["id"])
    assert calls == ["desktop"] and store.list()["moves"] == []
