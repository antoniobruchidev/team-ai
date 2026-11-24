import os
import stat

from app.operator.handed import KEEP, HandedFiles, kind_of


def test_put_then_list_newest_first(tmp_path):
    h = HandedFiles(tmp_path)
    a = h.put("flow", "/x/a.md", "A", b"# a")
    b = h.put("flow", "/x/b.txt", "B", b"b")
    assert [e["id"] for e in h.list("flow")] == [b["id"], a["id"]]
    assert set(a) == {"id", "title", "path", "kind", "size", "handed_at"}
    assert a["kind"] == "md" and a["size"] == 3
    entry, data = h.content("flow", a["id"])
    assert entry == a and data == b"# a"
    assert h.list("other") == []


def test_same_path_replaces_and_moves_to_top(tmp_path):
    t = iter(range(100, 200))
    h = HandedFiles(tmp_path, clock=lambda: next(t))
    first = h.put("flow", "/x/a.md", "A", b"old")
    h.put("flow", "/x/b.md", "B", b"b")
    again = h.put("flow", "/x/a.md", "A", b"new")
    listed = h.list("flow")
    assert [e["path"] for e in listed] == ["/x/a.md", "/x/b.md"]
    assert again["handed_at"] > first["handed_at"]
    assert h.content("flow", again["id"])[1] == b"new"
    assert not (tmp_path / "flow" / first["id"]).exists() or first["id"] == again["id"]


def test_keep_drops_the_oldest_past_50(tmp_path):
    h = HandedFiles(tmp_path)
    made = [h.put("flow", f"/x/{i}.txt", "t", b"x") for i in range(KEEP + 3)]
    listed = h.list("flow")
    assert len(listed) == KEEP
    assert [e["id"] for e in listed] == [e["id"] for e in reversed(made[3:])]
    assert not (tmp_path / "flow" / made[0]["id"]).exists()


def test_kind_of():
    assert kind_of("a.md", b"x") == "md"
    assert kind_of("A.HTM", b"<p>") == "html"
    assert kind_of("x.webp", b"\x00") == "image"
    assert kind_of("notes.log", "héllo".encode()) == "text"
    assert kind_of("blob.bin", b"\xff\xfe\x00") is None


def test_survives_a_new_instance(tmp_path):
    e = HandedFiles(tmp_path).put("flow", "/x/a.md", "A", b"hi")
    h = HandedFiles(tmp_path)
    assert h.list("flow") == [e]
    assert h.content("flow", e["id"]) == (e, b"hi")
    assert h.remove("flow", e["id"]) is True
    assert h.remove("flow", e["id"]) is False
    assert HandedFiles(tmp_path).list("flow") == []


def test_files_are_0600_and_dirs_0700(tmp_path):
    h = HandedFiles(tmp_path / "handed")
    e = h.put("flow", "/x/a.md", "A", b"hi")
    d = tmp_path / "handed" / "flow"
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(d / e["id"]).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(d / "index.json").st_mode) == 0o600
