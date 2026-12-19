import json

from app.store.bus import Bus
from app.transcript.store import TranscriptStore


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


def test_last_say():
    s = store(); s.start("k"); assert s.last_say("k") == ""
    s.put("k", [say("a", "one"), step("b"), say("c", "two")]); assert s.last_say("k") == "two"


def test_surrogates_do_not_break_a_put():
    s = store(max_bytes=100); s.start("k")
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
    assert lst.total == sum(len(v.encode()) for e in lst.entries.values() for v in e.values() if isinstance(v, str))
    s.put("k", [say("a", "y")]); s.put("k", [say("c")], drop_from="b")
    expect = sum(len(v.encode()) for e in lst.entries.values() for v in e.values() if isinstance(v, str))
    assert lst.total == expect


def test_under_the_ceiling_nothing_is_rescanned():
    s = store(max_bytes=10_000); s.start("k")
    s.put("k", [step(str(i), output="o" * 1000) for i in range(30)])
    lst = s._lists["k"]
    assert lst.total <= 10_000 and not lst.trimmed
    assert all(not lst.entries[i]["output"] for i in list(lst.entries)[:21])
    assert set(lst.detailed) == {i for i, e in lst.entries.items() if e["output"]}
