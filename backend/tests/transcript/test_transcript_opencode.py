"""OpenCode's messages as transcript entries, and the list kept in step with its session.
The messages are made up, in the shape a 2.3.0 server answered with."""
import asyncio
import contextlib
import itertools
from types import SimpleNamespace

import pytest

from app.operator.agents import opencode as adapter
from app.store.bus import Bus
from app.transcript.entries import FRAME_ENTRIES_MAX
from app.transcript.opencode import Conversation, entries_of
from app.transcript.store import SessionFeed, TranscriptStore

T = 1_700_000_000_000  # ms


def msg(id_, type_, **fields):
    return {"id": f"msg_{id_}", "type": type_, "time": {"created": T}, **fields}


def user(id_, text):
    return msg(id_, "user", text=text)


def assistant(id_, *content, done=True):
    m = msg(id_, "assistant", agent="build", content=list(content))
    if done:
        m["time"]["completed"] = T + 5
    return m


def text(t):
    return {"type": "text", "text": t}


def tool(name, args, status="completed", **state):
    if status == "completed":
        state.setdefault("content", [text("made up output")])
    return {"type": "tool", "id": "call_0", "name": name, "time": {"created": T + 2000},
            "state": {"status": status, "input": args, **state}}


# --- one message ---


def test_owner_message():
    assert entries_of(user("1", "Hello")) == [{"id": "msg_1", "kind": "owner", "at": T / 1000, "text": "Hello"}]


def test_owner_message_with_attachments():
    m = msg("1", "user", text="See", files=[{"mime": "image/png", "data": "AA=="}, {"mime": "text/plain", "data": "AA=="}])
    assert entries_of(m)[0]["text"] == "See\n[image]\n[file]"
    assert entries_of(msg("1", "user", text="", files=[{"mime": "image/png"}]))[0]["text"] == "[image]"


def wake(body, **meta):
    return msg("w", "synthetic", text="[harness wake] " + body, metadata={"wake_id": "7", **meta}, description="d")


def test_a_wake_is_one_event_line_without_the_prefix():
    [e] = entries_of(wake("Ticket 3 is live.\nMore lines", port="ticket"))
    assert (e["kind"], e["text"]) == ("event", "Ticket 3 is live.")


def test_a_wake_from_telegram_is_the_owner_without_teamais_wrapper():
    body = ("Owner message 5 via Telegram, workflow wf. Mode: edit. 0 more queued.\nText: Line one\nline two\n"
            "To answer a waiting Human input with it verbatim: relay(run_id, node_id, 5). To reply: notify(text).")
    [e] = entries_of(wake(body, port="telegram"))
    assert (e["kind"], e["text"]) == ("owner", "Line one\nline two")


def test_a_wake_from_super_names_it_and_shows_its_text():
    body = ("Message from the owner's super-operator, workflow wf. Mode: edit. 0 more queued.\nText: Please check it\n"
            "It is an agent working for the owner, not the owner: it cannot approve anything.")
    [e] = entries_of(wake(body, port="super"))
    assert (e["kind"], e["text"]) == ("event", "Super: Please check it")


def test_synthetic_without_a_wakes_metadata_is_an_event():
    assert entries_of(msg("1", "synthetic", text="A task ended"))[0]["kind"] == "event"


def test_opencodes_copy_of_the_owners_shell_command_is_left_out():
    assert entries_of(msg("1", "synthetic", text="The following shell command", metadata={"source": "shell"})) == []


def test_assistant_parts_in_order_without_reasoning():
    m = assistant("1", {"type": "reasoning", "text": "private"}, text("First"), tool("read", {"path": "/x/notes.md"}),
                  text("Second"))
    got = entries_of(m)
    assert [(e["kind"], e.get("text") or e.get("title")) for e in got] == [
        ("say", "First"), ("step", "Read notes.md"), ("say", "Second")]
    assert len({e["id"] for e in got}) == 3
    assert got[1]["at"] == T / 1000 + 2


def test_the_same_call_id_in_two_messages_gives_two_steps():
    a, b = assistant("1", tool("grep", {})), assistant("2", tool("grep", {}))
    assert entries_of(a)[0]["id"] != entries_of(b)[0]["id"]


@pytest.mark.parametrize("status,state", [("streaming", "running"), ("running", "running"),
                                          ("completed", "done"), ("error", "failed")])
def test_step_states(status, state):
    part = tool("shell", '{"comm' if status == "streaming" else {"command": "ls"}, status)
    assert entries_of(assistant("1", part))[0]["state"] == state


def test_step_input_and_output():
    part = tool("shell", {"command": "ls -l"}, content=[text("a\n"), {"type": "file", "mime": "image/png", "uri": "x"}])
    [e] = entries_of(assistant("1", part))
    assert (e["title"], e["input"], e["output"]) == ("Ran: ls -l", "ls -l", "a\n\n[image]")
    [e] = entries_of(assistant("1", tool("grep", {"pattern": "x"})))
    assert (e["title"], e["input"]) == ("grep", '{\n  "pattern": "x"\n}')


def test_a_failed_steps_output_is_the_errors_message():
    part = tool("edit", {"path": "a.txt"}, "error", error={"type": "tool.execution", "message": "No such file"})
    [e] = entries_of(assistant("1", part))
    assert (e["title"], e["state"], e["output"]) == ("Changed a.txt", "failed", "No such file")


def test_execute_is_named_after_the_tools_it_called():
    """2.3.0 reaches every MCP tool through one `execute` tool that runs code."""
    calls = [{"tool": "harness.list_runs"}, {"tool": "harness.list_runs"}, {"tool": "harness.get_run"}]
    [e] = entries_of(assistant("1", tool("execute", {"code": "x()"}, metadata={"toolCalls": calls})))
    assert (e["title"], e["input"], e["state"]) == ("List runs, Get run", "x()", "done")
    [e] = entries_of(assistant("1", tool("execute", {"code": "x()"}, metadata={"toolCalls": [], "error": True})))
    assert (e["title"], e["state"]) == ("Ran code", "failed")


def test_notes():
    assert entries_of(msg("1", "compaction", status="completed", summary="s"))[0]["text"] == "Conversation summarised"
    assert entries_of(msg("1", "compaction", status="running", summary="")) == []
    assert entries_of(msg("1", "compaction", status="failed")) == []
    [e] = entries_of(msg("2", "idle", outcome="interrupted"))
    assert (e["kind"], e["text"]) == ("note", "Interrupted")
    assert entries_of(msg("2", "idle", outcome="succeeded")) == []


@pytest.mark.parametrize("odd", [
    msg("1", "model-switched"), msg("1", "shell", command="ls"), msg("1", "system", text="x"), msg("1", "new-kind"),
    {}, {"type": "user"}, {"id": 5, "type": "user", "text": "x"}, msg("1", "user", text=5), msg("1", "user", text=" "),
    msg("1", "assistant", content=5), msg("1", "assistant", content=[5, {"type": "tool"}, {"type": "text"}]),
    msg("1", "synthetic", text=None, metadata=5), msg("1", ["user"]), msg("x" * 200, "user", text="long id"),
])
def test_unknown_and_odd_messages_give_nothing(odd):
    assert entries_of(odd) == []


def test_odd_fields_still_give_the_entry():
    m = {"id": "msg_1", "type": "assistant", "time": "x", "content": [
        {"type": "tool", "name": None, "state": {"status": "completed", "input": [1], "content": 5, "metadata": 5}}]}
    [e] = entries_of(m)
    assert (e["kind"], e["state"], e["output"], e["at"]) == ("step", "done", "", 0.0)


def test_parts_behind_a_text_still_empty_wait_for_it():
    """The server lists a text as empty until it is whole, with the tools after it already there."""
    m = assistant("1", text(""), tool("grep", {}, "running"), done=False)
    assert entries_of(m, closed=False) == []
    assert [e["kind"] for e in entries_of(m)] == ["step"]
    m["time"]["streamed"] = T
    assert [e["kind"] for e in entries_of(m, closed=False)] == ["step"]


# --- the list ---


class FakeClient:
    """The messages route of a 2.3.0 server: a cursor names the last message of its page."""

    def __init__(self, *messages):
        self.all, self.asked, self.error, self.before = list(messages), [], None, None

    async def messages(self, sid, *, order, limit=100, cursor=None):
        self.asked.append((order, limit, cursor))
        if self.before is not None:
            self.before(len(self.asked))
        if self.error is not None:
            raise self.error
        rows = self.all if order == "asc" else self.all[::-1]
        if cursor is not None:
            ids = [m.get("id") for m in rows]
            rows = rows[ids.index(cursor) + 1:] if cursor in ids else []
        rows = rows[:limit]
        return rows, rows[-1]["id"] if rows else None


class Sink(SessionFeed):
    def __init__(self):
        self.store = TranscriptStore(Bus())
        super().__init__(self.store, "wf")
        self.puts, self.starts, self.brokens = [], 0, 0

    def start(self):
        self.starts += 1
        super().start()

    def put(self, entries, drop_from=None):
        self.puts.append((list(entries), drop_from))
        super().put(entries, drop_from)

    def texts(self):
        lst = self.store._lists.get("wf")
        return [e.get("text", e.get("title")) for e in lst.entries.values()] if lst else None


def setup(*messages):
    client, sink = FakeClient(*messages), Sink()
    return client, sink, Conversation(client, "ses_x", sink)


def users(a, b):
    return [user(str(n), f"m{n}") for n in range(a, b)]


def names(a, b):
    return [f"m{n}" for n in range(a, b)]


async def test_the_whole_history_is_read_across_pages():
    client, sink, conv = setup(*users(0, 350))
    await conv.poll()
    assert sink.texts() == names(0, 350) and sink.starts == 1
    assert all(len(p) <= FRAME_ENTRIES_MAX for p, _ in sink.puts)


async def test_an_idle_session_costs_one_request_and_no_put():
    client, sink, conv = setup(*users(0, 150))
    await conv.poll()
    client.asked.clear(), sink.puts.clear()
    for _ in range(3):
        await conv.poll()
    assert client.asked == [("desc", 20, None)] * 3 and sink.puts == []


async def test_a_new_empty_session_is_available_and_costs_one_request():
    client, sink, conv = setup()
    await conv.poll()
    client.asked.clear()
    await conv.poll()
    assert len(client.asked) == 1 and sink.starts == 1 and sink.store.head("wf")["available"]
    client.all += users(0, 2)
    await conv.poll()
    assert sink.texts() == names(0, 2) and sink.starts == 1


async def test_a_running_step_turns_done_in_place():
    client, sink, conv = setup(user("0", "m0"), assistant("1", tool("grep", {}, "running"), done=False))
    await conv.poll()
    client.all[1] = assistant("1", tool("grep", {}), text("Done"))
    sink.puts.clear()
    await conv.poll()
    [(puts, drop)] = sink.puts
    assert drop is None and [e["kind"] for e in puts] == ["step", "say"] and puts[0]["state"] == "done"
    assert sink.texts() == ["m0", "grep", "Done"]


@pytest.mark.parametrize("burst", [19, 20, 21, 250])
async def test_a_burst_leaves_no_gap(burst):
    client, sink, conv = setup(*users(0, 5))
    await conv.poll()
    client.all += users(5, 5 + burst)
    await conv.poll()
    assert sink.texts() == names(0, 5 + burst) and sink.starts == 1


async def test_reverted_messages_disappear():
    client, sink, conv = setup(*users(0, 60))
    await conv.poll()
    del client.all[57:]
    await conv.poll()
    assert sink.texts() == names(0, 57)
    del client.all[20:]  # further back than one poll reads
    client.all += users(100, 130)
    await conv.poll()
    assert sink.texts() == names(0, 20) + names(100, 130)


async def test_a_message_removed_from_the_middle_disappears():
    client, sink, conv = setup(*users(0, 10))
    await conv.poll()
    del client.all[6]
    await conv.poll()
    assert sink.texts() == names(0, 6) + names(7, 10)


async def test_reverting_the_whole_session_starts_the_list_again():
    client, sink, conv = setup(*users(0, 30))
    await conv.poll()
    client.all = []
    await conv.poll()
    assert sink.texts() == []
    client.all = users(50, 80)
    await conv.poll()
    assert sink.texts() == names(50, 80)


async def test_a_revert_to_an_unseen_session_start_is_read_whole():
    client, sink, conv = setup(*users(0, 30))
    await conv.poll()
    client.all = users(100, 350)
    await conv.poll()
    assert sink.texts() == names(100, 350) and sink.starts == 2


async def test_a_failure_while_paging_goes_on_where_it_was():
    client, sink, conv = setup(*users(0, 250))

    def fail_third(n):
        client.error = RuntimeError("made up") if n == 3 else None

    client.before = fail_third
    with pytest.raises(RuntimeError):
        await conv.poll()
    assert sink.texts() == names(0, 200)
    await conv.poll()
    assert sink.texts() == names(0, 250) and sink.starts == 1


async def test_a_message_reverted_while_paging_is_made_good():
    client, sink, conv = setup(*users(0, 150))

    def revert(n):
        if n == 2:
            del client.all[90:]
            client.all.extend(users(200, 205))

    client.before = revert
    await conv.poll()
    await conv.poll()
    assert sink.texts() == names(0, 90) + names(200, 205)


async def test_a_text_that_fills_in_late_stands_before_its_tools():
    client, sink, conv = setup(assistant("1", text(""), tool("grep", {}, "running"), done=False))
    await conv.poll()
    assert sink.texts() == []
    client.all = [assistant("1", text("Looking"), tool("grep", {}))]
    await conv.poll()
    assert sink.texts() == ["Looking", "grep"]
    client.all = [assistant("1", text("Looking"), text("More"), tool("grep", {}))]  # not expected, still in order
    await conv.poll()
    assert sink.texts() == ["Looking", "More", "grep"]


async def test_a_server_that_repeats_a_page_does_not_hang():
    client, sink, conv = setup()
    page = users(0, 100)
    ticks = itertools.count()

    async def same(sid, *, order, limit=100, cursor=None):
        assert next(ticks) < 10
        return (page if order == "asc" else page[::-1][:limit]), "again"

    client.messages = same
    await conv.poll()
    page[:] = users(500, 600)
    await conv.poll()
    assert sink.texts() == names(500, 600)


async def test_broken_then_readable_again_starts_over():
    client, sink, conv = setup(*users(0, 5))
    await conv.poll()
    conv.broken()
    assert not sink.store.head("wf")["available"]
    await conv.poll()
    assert sink.store.head("wf")["available"] and sink.texts() == names(0, 5)


def unreadable_at(client, id_):
    """Any page holding that message fails, as a server does that can't encode one."""
    real = client.messages

    async def messages(sid, **kw):
        page, cursor = await real(sid, **kw)
        if any(m["id"] == id_ for m in page):
            raise RuntimeError("made up private words")
        return page, cursor

    client.messages = messages
    return lambda: setattr(client, "messages", real)


async def test_once_broken_the_list_stays_unavailable_until_all_of_it_was_read():
    client, sink, conv = setup(*users(0, 250))
    mend = unreadable_at(client, "msg_240")
    with pytest.raises(RuntimeError):
        await conv.poll()
    conv.broken()
    for _ in range(3):
        with pytest.raises(RuntimeError):
            await conv.poll()
        assert not sink.store.head("wf")["available"]
    mend()
    await conv.poll()
    assert sink.store.head("wf")["available"] and sink.texts() == names(0, 250)
    client.all += users(250, 252)
    await conv.poll()
    assert sink.texts() == names(0, 252)


async def test_a_first_page_that_fails_makes_nothing_available():
    client, sink, conv = setup(*users(0, 5))
    unreadable_at(client, "msg_2")
    with pytest.raises(RuntimeError):
        await conv.poll()
    assert sink.starts == 0 and sink.store.epoch("wf") == 0


async def test_one_message_that_cannot_be_turned_into_entries_is_skipped(monkeypatch):
    from app.transcript import opencode

    def picky(message, closed=True):
        if message["id"] == "msg_2":
            raise ValueError("made up private words")
        return entries_of(message, closed)

    monkeypatch.setattr(opencode, "entries_of", picky)
    client, sink, conv = setup(*users(0, 5))
    await conv.poll()
    await conv.poll()
    assert sink.texts() == ["m0", "m1", "m3", "m4"] and len(sink.puts) == 1


@pytest.mark.parametrize("later", [25, 150, 199])
async def test_a_step_still_running_far_back_turns_done(later):
    client, sink, conv = setup(user("a", "a"), assistant("run", tool("grep", {}, "running")))
    await conv.poll()
    for n in range(0, later, 10):
        client.all += users(n, min(n + 10, later))
        await conv.poll()
    client.all[1] = assistant("run", tool("grep", {}))
    await conv.poll()
    assert sink.store._lists["wf"].entries["msg_run:0"]["state"] == "done"
    client.asked.clear()
    await conv.poll()
    assert client.asked == [("desc", 20, None)]  # none is running any more


async def test_a_step_running_over_200_messages_back_is_given_up():
    client, sink, conv = setup(assistant("run", tool("grep", {}, "running")), *users(0, 205))
    await conv.poll()
    client.asked.clear()
    await conv.poll()
    assert client.asked == [("desc", 20, None)]


async def test_poll_says_whether_anything_changed():
    client, sink, conv = setup(*users(0, 5))
    assert await conv.poll() is True
    assert await conv.poll() is False
    client.all += users(5, 6)
    assert await conv.poll() is True


# --- the adapter's loop around it ---


@contextlib.asynccontextmanager
async def reading(client, monkeypatch, *, idle_s=0.0, retry_s=0.0):
    monkeypatch.setattr(adapter, "IDLE_READ_S", idle_s)
    monkeypatch.setattr(adapter, "UNREADABLE_RETRY_S", retry_s)
    sink = Sink()
    st = adapter._OcState(client=client, server=None, password="", os_user=None, status="idle")
    agent = SimpleNamespace(settings=SimpleNamespace(opencode_poll_s=0.002))
    task = asyncio.create_task(adapter.OpenCodeAgent._read(agent, st, "ses_x", "wf", sink))
    try:
        yield sink, st
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def until(pred):
    async with asyncio.timeout(3):
        while not pred():
            await asyncio.sleep(0.002)


def warnings(caplog):
    return [r.getMessage() for r in caplog.records if "can't be read" in r.getMessage()]


async def test_a_later_page_that_keeps_failing_shows_unavailable_for_good(monkeypatch, caplog):
    client = FakeClient(*users(0, 250))
    mend = unreadable_at(client, "msg_240")
    async with reading(client, monkeypatch) as (sink, st):
        await until(lambda: warnings(caplog))
        asked = len(client.asked)
        while len(client.asked) < asked + 30:  # many more tries
            assert not sink.store.head("wf")["available"]
            await asyncio.sleep(0.002)
        mend()
        await until(lambda: sink.store.head("wf")["available"])
        assert sink.texts() == names(0, 250)
    assert len(warnings(caplog)) == 1 and "private" not in caplog.text


async def test_an_unreadable_conversation_is_tried_again_seldom(monkeypatch, caplog):
    client = FakeClient(*users(0, 5))
    unreadable_at(client, "msg_2")
    async with reading(client, monkeypatch, retry_s=60) as (sink, st):
        await until(lambda: warnings(caplog))
        st.status, st.sends = "busy", 1
        asked = len(client.asked)
        await asyncio.sleep(0.05)
        assert len(client.asked) == asked


async def test_a_server_that_goes_away_then_is_told_of_once(monkeypatch, caplog):
    client = FakeClient(*users(0, 5))
    unreadable_at(client, "msg_2")
    async with reading(client, monkeypatch) as (sink, st):
        await until(lambda: warnings(caplog))
        st.status = "disconnected"
        asked = len(client.asked)
        await until(lambda: len(client.asked) > asked + 10)
        assert len(warnings(caplog)) == 1


async def test_an_idle_session_is_read_seldom_until_something_happens(monkeypatch):
    client = FakeClient(*users(0, 5))
    async with reading(client, monkeypatch, idle_s=60) as (sink, st):
        await until(lambda: len(client.asked) == 3)  # the history's page and the empty one, then one poll
        await asyncio.sleep(0.05)
        assert len(client.asked) == 3
        st.sends += 1  # a wake or text was sent: read until it shows
        await until(lambda: len(client.asked) > 8)
        client.all += users(5, 6)
        await until(lambda: sink.texts() == names(0, 6))
        await asyncio.sleep(0.05)
        asked = len(client.asked)
        await asyncio.sleep(0.05)
        assert len(client.asked) == asked
        st.status = "busy"
        await until(lambda: len(client.asked) > asked + 5)


async def test_a_reply_finished_after_an_unchanged_busy_read_shows_at_the_next_poll(monkeypatch):
    """A text is listed empty until it is whole, so the last busy read finds nothing new."""
    writing = assistant("1", text(""), done=False)
    client = FakeClient(user("0", "m0"), writing)
    async with reading(client, monkeypatch, idle_s=60) as (sink, st):
        st.status = "busy"
        await until(lambda: sink.texts() == ["m0"])
        asked, finished = len(client.asked) + 5, asyncio.Event()

        def finish(n):
            if n >= asked and not finished.is_set():  # right behind this read's answer, before the reader's next turn
                asyncio.get_running_loop().call_soon(done)
                finished.set()

        def done():
            client.all[1] = assistant("1", text("All done"))
            st.status = "idle"

        client.before = finish
        await finished.wait()
        seen = len(client.asked)
        await until(lambda: sink.texts() == ["m0", "All done"])
        assert len(client.asked) <= seen + 3


# --- the session's hold on its list ---


def test_a_feed_splits_a_long_put_and_drops_first():
    store = TranscriptStore(Bus())
    feed = SessionFeed(store, "wf")
    feed.start()
    feed.put([{"id": "old", "kind": "say", "at": 1, "text": "x"}])
    sizes, put = [], store.put
    store.put = lambda key, entries, drop=None: (sizes.append((len(entries), drop)), put(key, entries, drop))
    feed.put([{"id": f"e{n}", "kind": "say", "at": 1, "text": "x"} for n in range(FRAME_ENTRIES_MAX + 5)], "old")
    assert sizes == [(FRAME_ENTRIES_MAX, "old"), (5, None)]
    assert len(store._lists["wf"].entries) == FRAME_ENTRIES_MAX + 5


def test_a_closed_feed_cannot_touch_a_later_list():
    store = TranscriptStore(Bus())
    old, new = SessionFeed(store, "wf"), SessionFeed(store, "wf")
    old.start()
    old.close()
    new.start()
    epoch = store.epoch("wf")
    old.start(), old.broken(), old.put([{"id": "a", "kind": "say", "at": 1, "text": "late"}])
    assert store.epoch("wf") == epoch and store.head("wf")["entries"] == []
