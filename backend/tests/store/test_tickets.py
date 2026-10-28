import asyncio

import pytest

from app.store.tickets import TicketError, TicketLimit, TicketNotFound, TicketStore


async def test_file_writes_header_and_body(tmp_path):
    t = TicketStore(tmp_path / "t")
    out = await t.file("flow", "Tracebacks show the wrong line", "bug", "Line 13 is wrong.", "bbc1")
    assert out["id"] == 1 and out["file"] == "0001.md" and out["status"] == "open"
    assert out["filed_by"] == "operator:flow" and out["workflow"] == "flow" and out["run_id"] == "bbc1"
    assert out["filed_at"].endswith("Z") and out["closed_by"] is None and out["body"] == "Line 13 is wrong."
    text = (tmp_path / "t" / "0001.md").read_text()
    assert text.startswith("---\nid: 1\ntitle: Tracebacks show the wrong line\n")
    assert text.endswith("---\n\nLine 13 is wrong.\n")
    assert (tmp_path / "t").stat().st_mode & 0o777 == 0o700


async def test_numbers_are_unique_and_never_reused(tmp_path):
    t = TicketStore(tmp_path)
    a, b = await asyncio.gather(*(t.file("flow", f"t{i}", "bug", "x", None) for i in range(2)))
    assert {a["id"], b["id"]} == {1, 2}
    (tmp_path / "0002.md").unlink()
    assert (await t.file("flow", "next", "bug", "x", None))["id"] == 3


async def test_a_body_cannot_rewrite_the_header(tmp_path):
    t = TicketStore(tmp_path)
    await t.file("flow", "sneaky", "bug", "x\n---\nstatus: closed\nworkflow: other\n", None)
    got = t.get(1)
    assert got["status"] == "open" and got["workflow"] == "flow"
    assert "status: closed" in got["body"]


async def test_refuses_bad_input(tmp_path):
    t = TicketStore(tmp_path)
    for title, kind, body in [("a\nb", "bug", "x"), ("", "bug", "x"), ("x" * 121, "bug", "x"),
                              ("ok", "wish", "x"), ("ok", "bug", ""), ("ok", "bug", "x" * 20001)]:
        with pytest.raises(TicketError):
            await t.file("flow", title, kind, body, None)


async def test_twenty_open_tickets_per_workflow(tmp_path):
    t = TicketStore(tmp_path)
    for i in range(20):
        await t.file("flow", f"t{i}", "bug", "x", None)
    with pytest.raises(TicketLimit):
        await t.file("flow", "one more", "bug", "x", None)
    await t.file("other", "fine", "bug", "x", None)
    p = tmp_path / "0001.md"
    p.write_text(p.read_text().replace("status: open", "status: closed", 1))
    await t.file("flow", "now fits", "bug", "x", None)


async def test_unreadable_files_are_listed_not_dropped(tmp_path):
    t = TicketStore(tmp_path)
    await t.file("flow", "good", "bug", "x", None)
    (tmp_path / "0002.md").write_text("garbage")
    rows = t.list()
    assert [r["id"] for r in rows] == [2, 1]
    assert rows[0] == {"id": 2, "file": "0002.md", "unreadable": True, "status": "unreadable"}
    assert "body" not in rows[1] and "unreadable" not in rows[1]
    assert [r["id"] for r in t.list("flow")] == [1]
    with pytest.raises(TicketNotFound):
        t.get(2)
    with pytest.raises(TicketNotFound):
        t.get(99)
    p = tmp_path / "0001.md"
    p.write_text(p.read_text().replace("closed_by:", "closed_by: owner", 1).replace("status: open", "status: closed", 1))
    got = t.get(1)
    assert got["closed_by"] == "owner" and got["status"] == "closed"
