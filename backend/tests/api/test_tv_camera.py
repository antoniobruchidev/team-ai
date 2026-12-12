import asyncio

import pytest

from app.engine.graph import Workflow
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.tv.camera import Camera, CameraError, TvCasts, back, find, focus, message, open_box, reconcile, zoom_out

GOAL = {"id": "goal", "type": "goal", "config": {"objective": "o", "criteria": ["c"]}}


def _text(nid, title=""):
    return {"id": nid, "type": "text", "title": title, "config": {"text": "hi"}}


def _box(bid, title, nodes):
    return {"id": bid, "type": "group", "title": title,
            "config": {"nodes": nodes, "edges": [], "inputs": [], "outputs": []}}


def _wf(*extra):
    nodes = [GOAL, _text("plan", "Plan"), _text("plan_review", "Plan review"),
             _text("s9a", "s9a · Hazard finder + its pick"),
             _box("b1", "Prep", [_text("render", "Render")]), *extra]
    return Workflow.model_validate({"name": "Flow", "slug": "flow", "nodes": nodes, "edges": []})


@pytest.fixture
def reg():
    r = Registry()
    register_builtin(r)
    return r


@pytest.fixture
def wf():
    return _wf()


def test_find_exact_wins_over_contains(wf, reg):
    assert find(wf, reg, "plan").id == "plan"


def test_find_contains_ignores_case_and_spacing(wf, reg):
    assert find(wf, reg, "  hazard   FINDER ").id == "s9a"


def test_find_ambiguous_lists_candidates(reg):
    wf = _wf(_text("code_review", "Code review"))
    with pytest.raises(CameraError) as e:
        find(wf, reg, "review")
    assert e.value.code == "ambiguous"
    assert {c["id"] for c in e.value.detail["candidates"]} == {"plan_review", "code_review"}


def test_find_no_match(wf, reg):
    with pytest.raises(CameraError) as e:
        find(wf, reg, "zzz")
    assert e.value.code == "no_match"


def test_find_falls_back_to_the_type_title(reg):
    wf = Workflow.model_validate({"name": "F", "slug": "f", "nodes": [GOAL, _text("t")], "edges": []})
    assert find(wf, reg, reg.get("text").title).id == "t"


def test_find_boxes_only(wf, reg):
    assert find(wf, reg, "prep", boxes_only=True).box
    with pytest.raises(CameraError):
        find(wf, reg, "plan", boxes_only=True)


def test_find_descends_into_boxes(wf, reg):
    assert find(wf, reg, "render").id == "b1.render"


def test_focus_inside_a_box_opens_it(wf, reg):
    assert focus(wf, reg, "render") == Camera(path=("b1",), focus="b1.render")


def test_open_box(wf, reg):
    assert open_box(wf, reg, "prep") == Camera(path=("b1",))


def test_open_box_matches_among_boxes_only(reg):
    wf = Workflow.model_validate({"name": "F", "slug": "f", "edges": [], "nodes": [
        GOAL, _text("cr", "Code review"), _box("rl", "Review loop", [_text("x", "X")])]})
    assert open_box(wf, reg, "review") == Camera(path=("rl",))


def test_find_words_ignore_order_and_punctuation(reg):
    wf = Workflow.model_validate({"name": "F", "slug": "f", "edges": [], "nodes": [
        GOAL, _text("hf", "Hazard-finder"), _text("pl", "Planner")]})
    assert find(wf, reg, "hazard finder").id == "hf"
    assert find(wf, reg, "finder hazard").id == "hf"
    assert find(wf, reg, "Hazard-Finder").id == "hf"
    with pytest.raises(CameraError) as e:
        find(wf, reg, "an")
    assert e.value.code == "no_match"


def test_open_box_refuses_a_plain_node(wf, reg):
    with pytest.raises(CameraError) as e:
        open_box(wf, reg, "plan review")
    assert e.value.code == "not_a_box"


def test_nested_boxes(reg):
    inner = _box("in", "Inner", [_text("x", "Deep")])
    wf = Workflow.model_validate({"name": "F", "slug": "f", "nodes": [GOAL, _box("out", "Outer", [inner])],
                                  "edges": []})
    assert focus(wf, reg, "deep") == Camera(path=("out", "in"), focus="out.in.x")
    assert open_box(wf, reg, "inner") == Camera(path=("out", "in"))
    assert message(Camera(("out", "in")), wf, reg)["boxes"][1]["node"] == "out.in"


def test_back_clears_focus_then_leaves_the_box():
    cam = Camera(("b1",), "b1.render")
    assert back(cam) == Camera(("b1",))
    assert back(Camera(("b1",))) == Camera()
    assert back(Camera()) is None


def test_zoom_out_keeps_the_level():
    assert zoom_out(Camera(("b1",), "b1.render")) == Camera(("b1",))


def test_reconcile_keeps_a_valid_camera(wf, reg):
    cam = Camera(("b1",), "b1.render")
    assert reconcile(cam, wf, reg) == cam


def test_reconcile_focus_deleted_zooms_out(reg):
    wf = Workflow.model_validate({"name": "F", "slug": "f", "nodes": [GOAL, _box("b1", "Prep", [_text("other")])],
                                  "edges": []})
    assert reconcile(Camera(("b1",), "b1.render"), wf, reg) == Camera(("b1",))
    assert reconcile(Camera((), "plan"), wf, reg) == Camera()


def test_reconcile_box_deleted_goes_to_top(reg):
    wf = Workflow.model_validate({"name": "F", "slug": "f", "nodes": [GOAL, _text("plan", "Plan")], "edges": []})
    assert reconcile(Camera(("b1",), "b1.render"), wf, reg) == Camera()


def test_message_carries_open_boxes_and_prefixed_ports(wf, reg):
    m = message(Camera(("b1",)), wf, reg)
    assert m["type"] == "camera" and m["path"] == ["b1"] and m["focus"] is None
    assert m["boxes"][0]["node"] == "b1"
    assert "b1.render" in m["ports"]
    assert message(Camera(), wf, reg)["boxes"] == []


def test_casting_counts_feeds():
    casts = TvCasts()
    q1, q2 = casts.open("a"), casts.open("a")
    casts.close("a", q1)
    assert casts.casting("a")
    casts.close("a", q2)
    assert not casts.casting("a")


def test_last_close_resets_the_camera():
    casts = TvCasts()
    q = casts.open("a")
    casts.set("a", Camera(("b1",)))
    assert casts.camera("a") == Camera(("b1",))
    casts.close("a", q)
    assert casts.camera("a") == Camera()
    casts.open("a")
    assert casts.camera("a") == Camera()


def test_set_reaches_every_open_queue():
    casts = TvCasts()
    q1, q2 = casts.open("a"), casts.open("a")
    other = casts.open("b")
    casts.set("a", Camera(("b1",)))
    casts.set("a", Camera(("b1",)))  # equal: no-op
    assert q1.qsize() == q2.qsize() == 1 and other.empty()
    assert asyncio.run(q1.get()) == Camera(("b1",))
