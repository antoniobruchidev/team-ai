import gc
import json
import tracemalloc

import pytest

from app.store.bus import Bus
from app.transcript.store import TranscriptStore, _size


def store(**kw):
    return TranscriptStore(Bus(), **kw)


def say(id, text="x"):
    return {"id": id, "kind": "say", "at": 1, "text": text}


def step(id, **kw):
    return {"id": id, "kind": "step", "at": 1, "title": "t", "state": "done", **kw}


def test_a_page_is_the_newest_oldest_first():
    s = store(); s.start("k"); s.put("k", [say(str(i)) for i in range(250)])
    p = s.page("k")
    assert [e["id"] for e in p["entries"]] == [str(i) for i in range(150, 250)] and p["more"]
    p = s.page("k", before="50")
    assert [e["id"] for e in p["entries"]] == [str(i) for i in range(50)] and not p["more"]


def test_the_same_id_updates_in_place():
    s = store(); s.start("k"); s.put("k", [step("a", state="running"), say("b")]); s.put("k", [step("a", state="done")])
    assert [(e["id"], e.get("state")) for e in s.page("k")["entries"]] == [("a", "done"), ("b", None)]


def test_lists_never_carry_step_details():
    s = store(); s.start("k"); s.put("k", [step("a", input="secret", output="out")])
    assert "secret" not in json.dumps(s.head("k"))
    assert s.step("k", "a") == {"id": "a", "input": "secret", "output": "out"}


def test_drop_from_removes_the_tail_and_starts_a_new_epoch():
    s = store(); s.start("k"); s.put("k", [say("a"), say("b"), say("c")]); before = s.epoch("k")
    s.put("k", [say("d")], drop_from="b")
    assert [e["id"] for e in s.page("k")["entries"]] == ["a", "d"] and s.epoch("k") > before


def test_past_the_ceiling_details_go_first_then_the_oldest():
    s = store(max_bytes=20_000); s.start("k")
    s.put("k", [step("a", output="o" * 4096), say("b", "keep")]); s.put("k", [step(str(i), output="o" * 4096) for i in range(5)])
    assert s.step("k", "a")["output"] == "" and s.page("k")["entries"][0]["id"] == "a" and not s.page("k")["trimmed"]
    s.put("k", [say(f"t{i}", "t" * 4000) for i in range(8)])
    assert s.page("k")["trimmed"] and s.page("k")["entries"][-1]["id"] == "t7"


def test_an_unknown_key_is_empty_and_unavailable():
    h = store().head("nope")
    assert h["type"] == "start" and h["entries"] == [] and h["available"] is False and not h["more"]


def test_broken_is_unavailable_and_published():
    s = store(); q = s.bus.subscribe("k"); s.start("k"); s.broken("k")
    assert s.head("k")["available"] is False
    frames = [q.get_nowait() for _ in range(q.qsize())]
    assert [f["type"] for f in frames] == ["start", "start"] and frames[1]["available"] is False


def test_epochs_never_repeat_after_forget():
    s = store(); s.start("k"); e1 = s.epoch("k"); s.forget("k"); s.start("k")
    assert s.epoch("k") > e1


def test_forget_tells_whoever_watches():
    s = store(); s.start("k"); s.put("k", [say("a")])
    q = s.bus.subscribe("k")
    s.forget("k")
    assert q.get_nowait() == {"type": "start", "epoch": 0, "available": False, "entries": [], "more": False,
                              "trimmed": False}
    s.forget("k")
    assert q.empty()  # there was nothing to forget


def test_a_gone_before_id_gives_an_empty_page():
    s = store(); s.start("k"); s.put("k", [say("a")])
    assert s.page("k", before="zzz") == {"entries": [], "more": False, "trimmed": False}


def test_put_cleans_and_ignores_unstarted_keys():
    s = store(); q = s.bus.subscribe("k")
    s.put("k", [say("a")])
    assert q.empty() and s.page("k")["entries"] == []
    s.start("k"); s.put("k", [say("a"), {"id": "b", "kind": "html"}, {**say("c"), "evil": 1}])
    assert [e["id"] for e in s.page("k")["entries"]] == ["a", "c"] and "evil" not in s.page("k")["entries"][1]


def test_frames_are_ready_to_send():
    s = store(); q = s.bus.subscribe("k"); s.start("k")
    s.put("k", [step("a", input="secret")], drop_from=None)
    start, put = q.get_nowait(), q.get_nowait()
    assert start["type"] == "start" and put["type"] == "put" and put["epoch"] == s.epoch("k")
    assert "secret" not in json.dumps(put)
    s.put("k", [say("b")], drop_from="a")
    assert q.get_nowait()["type"] == "start" and q.empty()


def test_surrogates_do_not_break_a_put():
    s = store(); s.start("k")
    s.put("k", [say("a", "x\ud800"), say("b")])
    assert [e["id"] for e in s.page("k")["entries"]] == ["a", "b"]


def test_a_bad_drop_from_is_an_id_that_is_not_there():
    s = store(); s.start("k"); s.put("k", [say("a")])
    s.put("k", [say("b")], drop_from=["a"])
    s.put("k", [say("c")], drop_from=5)
    assert [e["id"] for e in s.page("k")["entries"]] == ["a", "b", "c"]


def test_after_broken_puts_are_ignored_until_start():
    s = store(); s.start("k"); s.broken("k"); s.put("k", [say("a")])
    assert s.page("k")["entries"] == []
    s.start("k"); s.put("k", [say("a")])
    assert len(s.page("k")["entries"]) == 1


def test_asking_before_an_entry_trimmed_away_tells_so():
    s = store(max_bytes=20_000); s.start("k")
    s.put("k", [say(f"t{i}", "t" * 4000) for i in range(8)])
    oldest = s.page("k")["entries"][0]["id"]
    assert oldest != "t0"
    told = {"entries": [], "more": False, "trimmed": True}
    assert s.page("k", before="t0") == told and s.page("k", before="zzz") == told and s.page("k", before=oldest) == told


def test_the_byte_total_follows_replace_drop_and_trim():
    s = store(); s.start("k")
    s.put("k", [say("a", "x" * 100), step("b", output="o" * 50)])
    lst = s._lists["k"]
    assert lst.total == sum(map(_size, lst.entries.values()))
    s.put("k", [say("a", "y")]); s.put("k", [say("c")], drop_from="b")
    assert lst.total == sum(map(_size, lst.entries.values()))
    s = store(max_bytes=8_000); s.start("k")
    s.put("k", [step(str(i), output="o" * 1000) for i in range(30)])
    lst = s._lists["k"]
    assert lst.trimmed and 0 < lst.total == sum(map(_size, lst.entries.values())) <= 8_000


def test_many_tiny_entries_reach_the_ceiling():
    s = store(); s.start("k")
    for at in range(0, 60_000, 2000):
        s.put("k", [say(f"{i:06}", "") for i in range(at, at + 2000)])
    page = s.page("k", limit=60_000)
    assert 10_000 < len(page["entries"]) < 60_000 and page["trimmed"] and page["entries"][-1]["id"] == "059999"


@pytest.mark.parametrize("make", [
    lambda i: say(f"{i:06}", ""),
    lambda i: {**say(f"{i:06}", ""), "kind": "question", "answer": ""},
    lambda i: step(f"{i:06}", title=f"é{i}", input=f"→{i}", output=f"日{i}"),
    lambda i: say(f"{i:06}", f"{i} \U0001f600" + "a" * 400),
], ids=["empty", "question", "step", "wide text"])
def test_the_counted_size_is_not_below_the_real_one(make):
    n = 5_500  # just after the index grew, when it has the most room to spare
    raw = json.dumps([make(i) for i in range(n)])
    s = store(); s.start("k")
    gc.collect()
    tracemalloc.start()
    try:
        s.put("k", json.loads(raw))
        gc.collect()
        real = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    assert real <= s._lists["k"].total < 3 * real


def test_under_the_ceiling_nothing_is_rescanned():
    s = store(max_bytes=30_000); s.start("k")
    s.put("k", [step(str(i), output="o" * 1000) for i in range(30)])
    lst = s._lists["k"]
    assert lst.total <= 30_000 and not lst.trimmed
    assert not lst.entries["0"]["output"] and lst.entries["29"]["output"]
    assert set(lst.detailed) == {i for i, e in lst.entries.items() if e["output"]}


def test_a_step_says_when_its_details_were_dropped_for_memory():
    s = store(max_bytes=20_000); s.start("k")
    s.put("k", [step("a", output="o" * 4096), step("none")])
    assert "dropped" not in s.step("k", "a") and "dropped" not in s.step("k", "none")
    s.put("k", [step(str(i), output="o" * 4096) for i in range(5)])
    assert s.step("k", "a") == {"id": "a", "input": "", "output": "", "dropped": True}
    assert "dropped" not in s.step("k", "none") and "dropped" not in json.dumps(s.head("k"))
    s.put("k", [step("a", output="again")])
    assert s.step("k", "a") == {"id": "a", "input": "", "output": "again"}
    s.put("k", [say(f"t{i}", "t" * 4000) for i in range(8)])
    assert s.step("k", "a") == {"id": "a", "input": "", "output": "", "dropped": True}  # the whole entry went


def test_the_ceiling_counts_what_a_message_asks():
    from app.transcript.store import _size
    plain = {"id": "a", "kind": "say", "at": 1.0, "text": "t"}
    assert _size({**plain, "ask": {"title": "x" * 1000, "options": ["y" * 400] * 3}}) > _size(plain) + 2200
