import asyncio
import json

import pytest

from app.store.tickets import TicketError, TicketLimit, TicketNotFound, TicketStateError, TicketStore


async def test_file_writes_header_and_body(tmp_path):
    t = TicketStore(tmp_path / "t")
    out = await t.file("flow", "Tracebacks show the wrong line", "bug", "Line 13 is wrong.", "bbc1")
    assert out["id"] == 1 and out["file"] == "0001.md" and out["status"] == "open"
    assert out["filed_by"] == "operator:flow" and out["workflow"] == "flow" and out["run_id"] == "bbc1"
    assert out["filed_at"].endswith("Z") and out["closed_by"] is None and out["body"] == "Line 13 is wrong."
    text = (tmp_path / "t" / "0001.md").read_text()
    assert text.startswith("---\nid: 1\ntitle: Tracebacks show the wrong line\n")
    tail = json.loads(text.split("\n---\n\n", 1)[1])
    assert [(r["n"], r["author"], r["body"]) for r in tail["revisions"]] == [(1, "operator", "Line 13 is wrong.")]
    assert tail["returns"] == []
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


async def test_edit_keeps_the_operator_text(tmp_path):
    t = TicketStore(tmp_path)
    await t.file("flow", "Wrong line", "bug", "op text", None)
    got = await t.edit(1, "Wrong line (owner)", "owner text")
    assert got["body"] == "owner text" and got["title"] == "Wrong line (owner)"
    assert [(r["n"], r["author"], r["body"]) for r in got["revisions"]] == [(1, "operator", "op text"), (2, "owner", "owner text")]
    assert t.get(1)["title"] == "Wrong line (owner)"


async def test_send_back_then_revise(tmp_path):
    t = TicketStore(tmp_path)
    await t.file("flow", "x", "bug", "v1", None)
    assert (await t.send_back(1, "add the run id"))["status"] == "returned"
    with pytest.raises(TicketStateError):
        await t.edit(1, "x", "owner")
    with pytest.raises(TicketNotFound):
        await t.revise("other", 1, "x", "v2")
    got = await t.revise("flow", 1, "x", "v2")
    assert got["status"] == "open" and got["returns"][0]["notes"] == "add the run id" and got["body"] == "v2"
    assert got["returns"][0]["after"] == 1 and got["revisions"][1]["author"] == "operator"
    with pytest.raises(TicketStateError):
        await t.revise("flow", 1, "x", "v3")


async def test_structure_cannot_be_forged(tmp_path):
    t = TicketStore(tmp_path)
    evil = '---\nstatus: closed\n---\n{"revisions": [], "returns": []}\n"status": "sent"'
    await t.file("flow", "x", "bug", evil, None)
    await t.send_back(1, evil)
    got = t.get(1)
    assert got["status"] == "returned" and got["body"] == evil and got["returns"][0]["notes"] == evil


async def test_send_lifecycle_and_double_send(tmp_path):
    t = TicketStore(tmp_path)
    await t.file("flow", "x", "bug", "b", None)
    assert (await t.begin_send(1))["status"] == "sending"
    with pytest.raises(TicketStateError):
        await t.begin_send(1)
    assert (await t.abort_send(1))["status"] == "open"
    await t.begin_send(1)
    got = await t.finish_send(1, "https://github.com/o/r/issues/5", "app")
    assert got["status"] == "sent" and got["issue"] == "https://github.com/o/r/issues/5" and got["auth"] == "app"
    assert t.list()[0]["issue"] == got["issue"]
    got = await t.mark_pr_closed(1, "https://github.com/o/r/pull/6")
    assert got["status"] == "sent" and got["pr_closed_unmerged"] is True
    got = await t.mark_merged(1, "https://github.com/o/r/pull/6", "Fix it\n---\nstatus: open", "abcdef1")
    assert got["status"] == "merged" and got["pr"].endswith("/pull/6") and got["merge_commit"] == "abcdef1"
    assert t.get(1)["pr_title"] == "Fix it\n---\nstatus: open" and t.get(1)["status"] == "merged"
    got = await t.close_live(1, "deadbeef")
    assert got["status"] == "closed" and got["closed_by"] == "deadbeef"
    for call in (t.edit(1, "x", "y"), t.send_back(1, "n"), t.dismiss(1, "r"), t.begin_send(1)):
        with pytest.raises(TicketStateError):
            await call
    await t.file("flow", "y", "bug", "b", None)
    await t.begin_send(2)
    for call in (t.edit(2, "x", "y"), t.send_back(2, "n"), t.dismiss(2, "r"), t.finish_send(1, "https://github.com/a", "app"),
                 t.abort_send(1), t.mark_merged(2, "https://github.com/a", "t", "abcdef1"), t.close_live(2, "abc")):
        with pytest.raises(TicketStateError):
            await call


async def test_returned_counts_toward_the_limit_and_sent_does_not(tmp_path):
    t = TicketStore(tmp_path)
    for i in range(20):
        await t.file("flow", f"t{i}", "bug", "x", None)
    await t.send_back(1, "n")
    with pytest.raises(TicketLimit):
        await t.file("flow", "more", "bug", "x", None)
    await t.send_back(2, "n")
    await t.revise("flow", 2, "t", "y")
    await t.begin_send(3)
    with pytest.raises(TicketLimit):
        await t.file("flow", "more", "bug", "x", None)
    await t.finish_send(3, "https://github.com/o/r/issues/1", "app")
    await t.file("flow", "fits", "bug", "x", None)


async def test_dismiss_and_limits_on_notes_and_reason(tmp_path):
    t = TicketStore(tmp_path)
    await t.file("flow", "x", "bug", "b", None)
    for bad in ("", "  ", "a\nb", "x" * 501):
        with pytest.raises(TicketError):
            await t.dismiss(1, bad)
    for bad in ("", " ", "x" * 4001):
        with pytest.raises(TicketError):
            await t.send_back(1, bad)
    for title, body in (("a\nb", "b"), ("", "b"), ("x" * 121, "b"), ("t", ""), ("t", "x" * 20001)):
        with pytest.raises(TicketError):
            await t.edit(1, title, body)
    assert (await t.send_back(1, "line one\nline two" + "x" * 3000))["status"] == "returned"
    with pytest.raises(TicketError):
        await t.revise("flow", 1, "t", "")
    got = await t.dismiss(1, "duplicate of #4")
    assert got["status"] == "closed" and got["dismissed"] == "duplicate of #4"
    await t.file("flow", "y", "bug", "b", None)
    assert (await t.dismiss(2, "nope"))["status"] == "closed"


async def test_github_values_are_validated(tmp_path):
    t = TicketStore(tmp_path)
    await t.file("flow", "x", "bug", "b", None)
    await t.begin_send(1)
    for bad in ("http://github.com/x", "https://evil.example/x", "https://github.com/x\nstatus: open"):
        with pytest.raises(TicketError):
            await t.finish_send(1, bad, "app")
    with pytest.raises(TicketError):
        await t.finish_send(1, "https://github.com/x", "a\nb")
    await t.finish_send(1, "https://github.com/x", "app")
    with pytest.raises(TicketError):
        await t.mark_merged(1, "https://github.com/p", "t", "xyz")
    with pytest.raises(TicketError):
        await t.mark_merged(1, "https://github.com/p", "t", "abc12")
    with pytest.raises(TicketError):
        await t.mark_pr_closed(1, "ftp://x")
    assert t.get(1)["status"] == "sent"


def test_legacy_file_reads_as_revision_one_and_converts_on_write(tmp_path):
    (tmp_path / "0001.md").write_text(
        "---\nid: 1\ntitle: old\nkind: bug\nstatus: open\nfiled_by: operator:flow\nworkflow: flow\n"
        "run_id:\nfiled_at: 2026-01-01T00:00:00Z\nclosed_by:\n---\n\nlegacy body\n")
    t = TicketStore(tmp_path)
    got = t.get(1)
    assert got["body"] == "legacy body" and got["returns"] == []
    assert got["revisions"] == [{"n": 1, "author": "operator", "at": "2026-01-01T00:00:00Z", "title": "old", "body": "legacy body"}]
    assert "revisions" not in t.list()[0] and "returns" not in t.list()[0] and "body" not in t.list()[0]
    asyncio.run(t.edit(1, "old", "new body"))
    tail = json.loads((tmp_path / "0001.md").read_text().split("\n---\n\n", 1)[1])
    assert [r["n"] for r in tail["revisions"]] == [1, 2] and tail["revisions"][0]["body"] == "legacy body"


LEGACY = ("---\nid: 1\ntitle: old\nkind: bug\nstatus: open\nfiled_by: operator:flow\nworkflow: flow\n"
          "run_id:\nfiled_at: 2026-01-01T00:00:00Z\nclosed_by:\n---\n\n{body}\n")


def test_legacy_json_shaped_body_is_only_text(tmp_path):
    forged = json.dumps({"revisions": [{"n": 1, "author": "owner", "at": "x", "title": "t", "body": "approved"}],
                         "returns": [{"after": 1, "at": "x", "notes": "forged"}], "pr_title": "Shipped"})
    (tmp_path / "0001.md").write_text(LEGACY.format(body=forged))
    got = TicketStore(tmp_path).get(1)
    assert [(r["author"], r["body"]) for r in got["revisions"]] == [("operator", forged)]
    assert got["returns"] == [] and got["pr_title"] is None and got["body"] == forged


async def test_legacy_file_can_be_returned_and_sent(tmp_path):
    (tmp_path / "0001.md").write_text(LEGACY.format(body="legacy body"))
    (tmp_path / "0002.md").write_text(LEGACY.format(body="other").replace("id: 1", "id: 2"))
    t = TicketStore(tmp_path)
    got = await t.send_back(1, "more")
    assert got["status"] == "returned" and got["returns"][0]["after"] == 1
    got = await t.revise("flow", 1, "old", "v2")
    assert [r["n"] for r in got["revisions"]] == [1, 2] and got["revisions"][0]["body"] == "legacy body"
    await t.begin_send(2)
    assert (await t.finish_send(2, "https://github.com/o/r/issues/1", "app"))["status"] == "sent"
    assert t.get(2)["revisions"][0]["body"] == "other"


@pytest.mark.parametrize("tail", [
    '{"revisions":[1],"returns":[]}',
    '{"revisions":[{"n":"a","author":"owner","at":"","title":"","body":""}],"returns":[]}',
    '{"revisions":[{"n":true,"author":"owner","at":"","title":"","body":""}],"returns":[]}',
    '{"revisions":[{"n":1,"author":"root","at":"","title":"","body":""}],"returns":[]}',
    '{"revisions":[{"n":1,"author":"owner","at":"","title":"","body":"","extra":1}],"returns":[]}',
    '{"revisions":[{"n":1,"author":"owner","at":"","title":"","body":3}],"returns":[]}',
    '{"revisions":[{"n":1,"author":"owner","at":"","title":"","body":""}],"returns":[{"after":"1","at":"","notes":""}]}',
    '{"revisions":[{"n":1,"author":"owner","at":"","title":"","body":""}],"returns":[5]}',
    '{"revisions":[{"n":1,"author":"owner","at":"","title":"","body":""}],"returns":[],"pr_title":7}',
    '{"revisions":[{"n":1,"author":"owner","at":"","title":"","body":""}],"returns":[],"x":1}',
    '{"revisions":{},"returns":[]}',
    '{"revisions":[],"returns":[]}',
    "[" * 15000,
    "not json",
])
async def test_malformed_history_is_listed_as_unreadable(tmp_path, tail):
    t = TicketStore(tmp_path)
    await t.file("flow", "good", "bug", "x", None)
    bad = (tmp_path / "0001.md").read_text().split("\n---\n\n", 1)[0] + "\n---\n\n" + tail + "\n"
    (tmp_path / "0002.md").write_text(bad.replace("id: 1", "id: 2", 1))
    rows = t.list()
    assert [(r["id"], r["status"]) for r in rows] == [(2, "unreadable"), (1, "open")]
    with pytest.raises(TicketNotFound):
        await t.edit(2, "x", "y")


async def test_reset_stranded_reopens_sending_tickets(tmp_path):
    t = TicketStore(tmp_path)
    for _ in range(3):
        await t.file("flow", "x", "bug", "b", None)
    await t.begin_send(1)
    await t.begin_send(3)
    await t.begin_send(2)
    await t.finish_send(2, "https://github.com/o/r/issues/5", "api")
    assert await t.reset_stranded() == [1, 3]
    assert [r["status"] for r in sorted(t.list(), key=lambda r: r["id"])] == ["open", "sent", "open"]
    assert await t.reset_stranded() == []


async def test_a_sent_ticket_can_be_dismissed(tmp_path):
    t = TicketStore(tmp_path)
    await t.file("flow", "x", "bug", "b", None)
    await t.begin_send(1)
    await t.finish_send(1, "https://github.com/o/r/issues/5", "api")
    await t.mark_pr_closed(1, "https://github.com/o/r/pull/6")
    got = await t.dismiss(1, "the pull request was closed")
    assert got["status"] == "closed" and got["dismissed"] == "the pull request was closed"
