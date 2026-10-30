import asyncio
import json

import pytest

from app.store.tickets import (DESIGN_APPROVED_NOTE, TicketError, TicketLimit, TicketNotFound, TicketStateError,
                               TicketStore)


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


# ---- plan tickets ----

@pytest.fixture
def store(tmp_path):
    return TicketStore(tmp_path / "t")


async def _plan(store, body="# Design"):
    return await store.file("flow", "Codespaces node", "plan", body, None)


async def _designed(store):
    t = await _plan(store)
    await store.begin_approve(t["id"], 1)
    return await store.finish_design(t["id"], "feat/codespaces-node", "docs/superpowers/specs/d.md", "a" * 40)


async def _planned(store):
    t = await _designed(store)
    await store.revise("flow", t["id"], "Codespaces plan", "# Plan")
    await store.begin_approve(t["id"], 2)
    return await store.finish_plan(t["id"], "docs/superpowers/plans/p.md", "b" * 40)


async def test_file_plan_starts_at_design_with_the_big_limit(store):
    t = await _plan(store, "x" * 100_000)
    assert (t["kind"], t["stage"], t["status"]) == ("plan", "design", "open")


async def test_bug_keeps_the_small_limit(store):
    with pytest.raises(TicketError):
        await store.file("flow", "T", "bug", "x" * 20_001, None)


async def test_design_approval_commits_and_returns_to_the_operator(store):
    t = await _designed(store)
    assert (t["stage"], t["status"], t["branch"], t["design_commit"]) == ("plan", "returned", "feat/codespaces-node", "a" * 40)
    assert t["design_path"] == "docs/superpowers/specs/d.md"
    assert t["design"] == {"n": 1, "title": "Codespaces node", "body": "# Design"}
    assert t["returns"][-1]["notes"] == DESIGN_APPROVED_NOTE


async def test_plan_approval_makes_it_approved(store):
    t = await _planned(store)
    assert (t["status"], t["plan_commit"], t["plan_path"]) == ("approved", "b" * 40, "docs/superpowers/plans/p.md")


async def test_begin_approve_refuses_a_stale_revision(store):
    t = await _plan(store)
    await store.edit(t["id"], "Codespaces node", "# Edited")
    with pytest.raises(TicketStateError):
        await store.begin_approve(t["id"], 1)


async def test_second_begin_approve_is_refused(store):
    t = await _plan(store)
    got = await store.begin_approve(t["id"], 1)
    assert got["status"] == "committing"
    with pytest.raises(TicketStateError):
        await store.begin_approve(t["id"], 1)


async def test_begin_approve_refuses_other_kinds(store):
    t = await store.file("flow", "T", "bug", "x", None)
    with pytest.raises(TicketStateError):
        await store.begin_approve(t["id"], 1)


async def test_abort_approve_reopens(store):
    t = await _plan(store)
    await store.begin_approve(t["id"], 1)
    assert (await store.abort_approve(t["id"]))["status"] == "open"


async def test_bad_branch_path_or_commit_is_refused(store):
    t = await _plan(store)
    await store.begin_approve(t["id"], 1)
    for args in (("main", "docs/superpowers/specs/d.md", "a" * 40),
                 ("feat/x", "../etc/passwd.md", "a" * 40),
                 ("feat/x", "docs/superpowers/specs/d.md", "zz")):
        with pytest.raises(TicketError):
            await store.finish_design(t["id"], *args)


async def test_edit_after_plan_approval_drops_it(store):
    t = await _planned(store)
    got = await store.edit(t["id"], "Codespaces plan", "# Plan v2")
    assert got["status"] == "open" and got["plan_commit"] is None


async def test_reopen_design_restores_the_design_for_review(store):
    t = await _planned(store)
    got = await store.reopen_design(t["id"])
    assert (got["stage"], got["status"], got["plan_commit"]) == ("design", "open", None)
    assert got["revisions"][-1]["author"] == "owner"
    assert (got["revisions"][-1]["title"], got["body"]) == ("Codespaces node", "# Design")
    assert got["design"] is None
    assert (got["branch"], got["design_path"], got["plan_path"]) == (
        "feat/codespaces-node", "docs/superpowers/specs/d.md", "docs/superpowers/plans/p.md")


async def test_launch_cycle(store):
    t = await _planned(store)
    assert await store.begin_launch(t["id"]) == "approved"
    assert (store.get(t["id"]))["status"] == "launching"
    got = await store.finish_launch(t["id"], "routine", "https://claude.ai/code/s1")
    assert (got["status"], got["route"], got["session_url"]) == ("building", "routine", "https://claude.ai/code/s1")


async def test_second_begin_launch_is_refused(store):
    t = await _planned(store)
    await store.begin_launch(t["id"])
    with pytest.raises(TicketStateError):
        await store.begin_launch(t["id"])


async def test_finish_launch_refuses_other_urls(store):
    t = await _planned(store)
    await store.begin_launch(t["id"])
    with pytest.raises(TicketError):
        await store.finish_launch(t["id"], "routine", "https://evil.example/x")
    with pytest.raises(TicketError):
        await store.finish_launch(t["id"], "carrier-pigeon", "https://claude.ai/code/s1")


async def test_launch_unknown_then_relaunch(store):
    t = await _planned(store)
    await store.begin_launch(t["id"])
    got = await store.launch_unknown(t["id"], "actions", "x" * 400)
    assert (got["status"], got["route"], len(got["launch_error"])) == ("launch_unknown", "actions", 300)
    assert await store.begin_launch(t["id"]) == "launch_unknown"
    got = await store.finish_launch(t["id"], "actions", "https://github.com/o/r/actions/runs/1")
    assert got["status"] == "building" and got["launch_error"] is None


async def test_abort_launch_restores_the_status(store):
    t = await _planned(store)
    prev = await store.begin_launch(t["id"])
    assert (await store.abort_launch(t["id"], prev))["status"] == "approved"


async def test_mark_pr_open_once(store):
    t = await _planned(store)
    await store.begin_launch(t["id"])
    await store.finish_launch(t["id"], "routine", "https://claude.ai/code/s1")
    assert await store.mark_pr_open(t["id"], "https://github.com/o/r/pull/3") is True
    assert await store.mark_pr_open(t["id"], "https://github.com/o/r/pull/4") is False
    assert store.get(t["id"])["pr"] == "https://github.com/o/r/pull/3"


async def _building(store):
    t = await _planned(store)
    await store.begin_launch(t["id"])
    return await store.finish_launch(t["id"], "routine", "https://claude.ai/code/s1")


async def test_mark_merged_from_building(store):
    t = await _building(store)
    got = await store.mark_merged(t["id"], "https://github.com/o/r/pull/3", "feat", "c" * 40)
    assert got["status"] == "merged"


async def test_mark_pr_closed_from_building(store):
    t = await _building(store)
    got = await store.mark_pr_closed(t["id"], "https://github.com/o/r/pull/3")
    assert got["pr_closed_unmerged"] is True and got["status"] == "building"


async def test_dismiss_from_building(store):
    t = await _building(store)
    assert (await store.dismiss(t["id"], "not needed"))["status"] == "closed"


async def test_reset_stranded_handles_plan_states(store):
    a = await _plan(store)
    await store.begin_approve(a["id"], 1)
    b = await _planned(store)
    await store.begin_launch(b["id"])
    assert sorted(await store.reset_stranded()) == sorted([a["id"], b["id"]])
    assert store.get(a["id"])["status"] == "open"
    got = store.get(b["id"])
    assert (got["status"], got["launch_error"]) == ("launch_unknown", "the backend stopped during the launch")


async def test_a_plan_ticket_round_trips_through_the_file(store):
    t = await _plan(store)
    assert store.get(t["id"]) == t
    steps = [
        store.begin_approve(t["id"], 1),
        store.finish_design(t["id"], "feat/codespaces-node", "docs/superpowers/specs/d.md", "a" * 40),
        store.reopen_design(t["id"]),
        store.begin_approve(t["id"], 2),
        store.abort_approve(t["id"]),
        store.begin_approve(t["id"], 2),
        store.finish_design(t["id"], "feat/codespaces-node", "docs/superpowers/specs/d.md", "a" * 40),
        store.revise("flow", t["id"], "Plan", "# Plan"),
        store.begin_approve(t["id"], 3),
        store.finish_plan(t["id"], "docs/superpowers/plans/p.md", "b" * 40),
        store.begin_launch(t["id"]),
    ]
    for step in steps:
        got = await step
        if isinstance(got, dict):
            assert store.get(t["id"]) == got


async def test_list_drops_the_design_from_rows(store):
    await _designed(store)
    assert "design" not in store.list()[0]


async def test_a_bad_design_tail_makes_the_ticket_unreadable(store):
    t = await _designed(store)
    path = store.dir / t["file"]
    head, tail = path.read_text().split("\n---\n\n", 1)
    data = json.loads(tail)
    data["design"] = {"n": "1", "title": "x", "body": "y"}
    path.write_text(head + "\n---\n\n" + json.dumps(data))
    assert store.list()[0]["status"] == "unreadable"


async def test_launch_unknown_flattens_a_multi_line_error(store):
    t = await _planned(store)
    await store.begin_launch(t["id"])
    got = await store.launch_unknown(t["id"], "routine", "HTTP 500\r\nTraceback:\n  " + "y" * 400)
    assert "\n" not in got["launch_error"] and "\r" not in got["launch_error"]
    assert got["launch_error"].startswith("HTTP 500 Traceback: yyy") and len(got["launch_error"]) == 300
    assert store.get(t["id"]) == got


async def test_head_commit_follows_the_backend_commits(store):
    t = await _plan(store)
    assert t["head_commit"] is None
    t = await _designed(store)
    assert t["head_commit"] == "a" * 40
    t = await _planned(store)
    assert t["head_commit"] == "b" * 40


async def test_edit_and_reopen_keep_the_head_commit(store):
    t = await _planned(store)
    assert (await store.edit(t["id"], "Codespaces plan", "# Plan v2"))["head_commit"] == "b" * 40
    got = await store.reopen_design(t["id"])
    assert got["head_commit"] == "b" * 40 and store.get(t["id"])["head_commit"] == "b" * 40


async def test_a_ticket_file_without_head_commit_reads_as_none(store):
    t = await _designed(store)
    path = store.dir / t["file"]
    path.write_text(path.read_text().replace(f"head_commit: {'a' * 40}\n", ""))
    assert store.get(t["id"])["head_commit"] is None


async def test_a_plan_ticket_is_never_sent(store):
    t = await _plan(store)
    with pytest.raises(TicketStateError):
        await store.begin_send(t["id"])
    assert store.get(t["id"])["status"] == "open"


async def test_reopen_design_refuses_launch_unknown(store):
    t = await _planned(store)
    await store.begin_launch(t["id"])
    await store.launch_unknown(t["id"], "routine", "timed out")
    with pytest.raises(TicketStateError):
        await store.reopen_design(t["id"])


async def test_rename_workflow_rewrites_headers_only(store):
    a = await store.file("old", "One", "bug", "body one", None)
    b = await store.file("old", "Two", "capability", "body two", None)
    other = await store.file("other", "Three", "bug", "body three", None)
    before = {t["id"]: store.get(t["id"])["revisions"] for t in (a, b)}
    assert sorted(await store.rename_workflow("old", "new")) == sorted([a["id"], b["id"]])
    for id in (a["id"], b["id"]):
        t = store.get(id)
        assert t["workflow"] == "new" and t["filed_by"] == "operator:new"
        assert t["revisions"] == before[id]
    assert store.get(other["id"])["workflow"] == "other"


async def test_rename_workflow_without_a_folder(tmp_path):
    assert await TicketStore(tmp_path / "missing").rename_workflow("old", "new") == []
