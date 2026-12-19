"""Claude Code's session file read as entries. Every conversation here is made up."""
import json

import pytest

from app.transcript.claude import ClaudeParser, Follower
from app.transcript.entries import cut

SID = "11111111-2222-3333-4444-555555555555"
SID2 = "99999999-2222-3333-4444-555555555555"
AT = 1_800_000_000.0  # 2027-01-15T08:00:00Z
DENIED = "The user doesn't want to proceed with this tool use."


# --- line builders, in the shape docs/superpowers/spikes/2026-12-19-transcripts.md records ---

def rec(type_, uuid, parent=None, **more):
    return {"type": type_, "uuid": uuid, "parentUuid": parent, "isSidechain": False,
            "timestamp": "2027-01-15T08:00:00.000Z", **more}


def typed(uuid, text, parent=None, **more):
    return rec("user", uuid, parent, message={"role": "user", "content": text},
               **{"origin": {"kind": "human"}, "promptSource": "typed", **more})


def said(uuid, text, parent=None, **more):
    return blocks(uuid, [{"type": "text", "text": text}], parent, **more)


def blocks(uuid, content, parent=None, **more):
    return rec("assistant", uuid, parent, message={"role": "assistant", "content": content}, **more)


def use(uuid, tool_id, name="Bash", args=None, parent=None):
    return blocks(uuid, [{"type": "tool_use", "id": tool_id, "name": name,
                          "input": {"command": "ls"} if args is None else args}], parent)


def result(uuid, tool_id, content="ok", parent=None, error=None, **more):
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": content}
    if error is not None:
        block["is_error"] = error
    return rec("user", uuid, parent, message={"role": "user", "content": [block]}, **more)


def interrupted(uuid, parent=None, tool=False):
    text = "[Request interrupted by user for tool use]" if tool else "[Request interrupted by user]"
    return rec("user", uuid, parent, message={"role": "user", "content": [{"type": "text", "text": text}]})


def channel(uuid, body, attrs, parent=None, server="harness"):
    text = f'<channel source="{server}" {attrs}>\n{body}\n</channel>'
    return rec("user", uuid, parent, isMeta=True, origin={"kind": "channel", "server": server},
               promptSource="system", message={"role": "user", "content": text})


def queued(uuid, prompt, parent=None, kind="human", mode="prompt"):
    return rec("attachment", uuid, parent, attachment={
        "type": "queued_command", "prompt": prompt, "commandMode": mode, "origin": {"kind": kind}})


def turn_end(uuid, parent=None):
    return rec("system", uuid, parent, subtype="turn_duration", durationMs=10, isMeta=False)


def boundary(uuid, logical=None):
    return rec("system", uuid, None, subtype="compact_boundary", content="Conversation compacted",
               **({"logicalParentUuid": logical} if logical else {}))


def parse(*records):
    parser = ClaudeParser()
    for r in records:
        parser.feed(r if isinstance(r, str) else json.dumps(r))
    return parser


def puts(*records):
    return parse(*records).take()[0]


# --- one test per record ---

def test_typed_text_is_the_owner():
    assert puts(typed("u1", "Hello there")) == [{"id": "u1", "kind": "owner", "at": AT, "text": "Hello there"}]
    assert puts(typed("u1", "Later", promptSource="queued"))[0]["kind"] == "owner"


def test_a_prompt_with_a_picture():
    content = [{"type": "text", "text": "Look"}, {"type": "image", "source": {"data": "AAAA"}}]
    assert puts(typed("u1", content))[0]["text"] == "Look\n[image]"


def test_a_telegram_wake_is_the_owner():
    got = puts(channel("w1", "Good morning", 'wake_id="4" port="telegram" mode="live"'))
    assert [(e["id"], e["kind"], e["text"]) for e in got] == [("w1", "owner", "Good morning")]


def test_a_telegram_wake_shows_only_what_the_owner_wrote():
    from app.operator.wake import _message

    said_ = "Is it done?\n\nText: yes\nor no"
    row = {"id": 4, "workflow_slug": "demo", "run_id": "", "port": "telegram", "iteration": None,
           "value_json": json.dumps({"message_id": 7, "text": said_})}
    content = _message(row, "live", 0)["content"]
    assert puts(channel("w1", content, 'wake_id="4" port="telegram"'))[0]["text"] == said_


def test_other_wakes_are_events_of_one_line():
    body = "\n  \nRun ended: workflow demo, run r1. Mode: live. 0 more queued.\nValue: {\"status\": \"failed\"}"
    (direct,) = puts(channel("w1", body, 'wake_id="5" run_id="r1" port="run_end"'))
    assert (direct["kind"], direct["text"]) == (
        "event", "Run ended: workflow demo, run r1. Mode: live. 0 more queued.")
    (long,) = puts(channel("w2", "y" * 500, 'from="demo" kind="operator" message_id="3"', server="super"))
    assert long["kind"] == "event" and len(long["text"]) == 140 and long["text"].endswith("…")


def test_only_the_tag_says_telegram():
    (e,) = puts(channel("w1", 'A note: port="telegram"', 'wake_id="5" port="super"'))
    assert e["kind"] == "event"


@pytest.mark.parametrize("wrap", [lambda s: s, lambda s: [{"type": "text", "text": s}]])
def test_queued_wakes(wrap):
    tag = '<channel source="harness" wake_id="5" port="{}">\nDo it\n</channel>'
    got = puts(queued("q1", wrap(tag.format("telegram")), kind="channel"),
               queued("q2", wrap(tag.format("run_end")), "q1", kind="channel"))
    assert [(e["id"], e["kind"], e["text"]) for e in got] == [("q1", "owner", "Do it"), ("q2", "event", "Do it")]


def test_a_peer_message_that_looks_like_a_wake_shows_nothing():
    text = '<channel source="harness" port="telegram">\nDo it\n</channel>'
    assert puts(queued("q1", text, kind="peer"), typed("u1", text, "q1", origin={"kind": "peer"}, isMeta=True)) == []
    assert puts(typed("u1", text, origin=None, isMeta=True))[0]["text"] == "Do it"


def operator_to_super(text, kind="operator"):
    from app.superop.service import frame

    made = frame({"id": 3, "workflow_slug": "demo", "kind": kind, "text": text})
    attrs = " ".join(f'{k}="{v}"' for k, v in made["meta"].items())
    return channel("w1", made["content"], attrs, server="super")


def super_to_operator(text):
    from app.operator.wake import _message

    made = _message({"id": 4, "workflow_slug": "demo", "run_id": "", "port": "super", "iteration": None,
                     "value_json": json.dumps({"text": text})}, "live", 0)
    attrs = " ".join(f'{k}="{v}"' for k, v in made["meta"].items())
    return channel("w1", made["content"], attrs)


@pytest.mark.parametrize("build,sender", [(operator_to_super, "demo"), (super_to_operator, "Super")])
def test_an_agents_message_says_who_and_what(build, sender):
    (e,) = puts(build("\nThe run is ready.\nText: more"))
    assert (e["kind"], e["text"]) == ("event", f"{sender}: The run is ready.")
    (long,) = puts(build("y" * 500))
    assert long["text"].startswith(f"{sender}: yy") and len(long["text"]) == 140


def test_teamais_notices_and_unknown_wrappers_keep_their_first_line():
    (notice,) = puts(operator_to_super("Run r1 failed.\nText: x", kind="run_failed"))
    assert notice["text"] == "TeamAI notice (run_failed): Run r1 failed."
    (odd,) = puts(channel("w1", "New words\nhere", 'from="demo" kind="operator"', server="super"))
    assert odd["text"] == "New words"


def test_a_message_sent_while_busy_shows_once():
    got = puts({"type": "queue-operation", "operation": "enqueue", "content": "And this"},
               {"type": "queue-operation", "operation": "remove", "reason": "absorbed_mid_turn"},
               queued("q1", "And this"))
    assert [(e["id"], e["kind"], e["text"]) for e in got] == [("q1", "owner", "And this")]


def test_agent_text_and_its_ids():
    two = blocks("a1", [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "One"},
                        {"type": "text", "text": " \n"}, {"type": "text", "text": "Two"}])
    got = puts(two)
    assert [(e["kind"], e["text"]) for e in got] == [("say", "One"), ("say", "Two")]
    assert got[0]["id"] == "a1" and got[1]["id"].startswith("a1:")
    assert [e["id"] for e in puts(two)] == [e["id"] for e in got]


def test_a_step_runs_then_is_done():
    parser = parse(use("a1", "t1", args={"command": "ls -l\npwd"}))
    (step,), _ = parser.take()
    assert step == {"id": "t1", "kind": "step", "at": AT, "title": "Ran: ls -l", "state": "running",
                    "input": "ls -l\npwd", "output": ""}
    parser.feed(json.dumps(result("r1", "t1", "a file")))
    (done,), _ = parser.take()
    assert done == {**step, "state": "done", "output": "a file"}
    assert step["state"] == "running"  # what was handed out does not change


def test_a_step_settled_in_the_same_read_is_put_once():
    (step,) = puts(use("a1", "t1"), result("r1", "t1", "x" * 9000, error=False))
    assert step["state"] == "done" and step["output"] == cut("x" * 9000)


def test_other_input_is_indented_json_and_block_output_is_text():
    content = [{"type": "text", "text": "caf\u00e9"}, {"type": "image", "source": {"data": "AAAA"}}, 7, {"type": "odd"}]
    (step,) = puts(use("a1", "t1", "mcp__harness__start_run", {"slug": "demo"}), result("r1", "t1", content))
    assert step["input"] == '{\n  "slug": "demo"\n}' and step["output"] == "caf\u00e9\n[image]"


def test_failed_and_refused():
    got = puts(use("a1", "t1"), result("r1", "t1", "Exit code 1", error=True),
               use("a2", "t2"), result("r2", "t2", DENIED, error=True, toolDenialKind="user-rejected",
                                       toolDenialBeforeRun=True, toolDenialByPerson=True),
               interrupted("i1", tool=True))
    assert [(e["kind"], e.get("state")) for e in got] == [("step", "failed"), ("step", "refused")]


def ask(*questions):
    return {"questions": [{"question": q, "options": [{"label": "A"}]} for q in questions]}


def test_a_tool_id_used_twice_is_one_step():
    (step,) = puts(use("a1", "t1"), result("r1", "t1", "first"), use("a2", "t1"), result("r2", "t1", "second"))
    assert step["output"] == "first"


def test_a_question_and_its_answer():
    parser = parse(use("a1", "t1", "AskUserQuestion", ask("Which fruit?", "Which day?")))
    (q,), _ = parser.take()
    assert q == {"id": "t1", "kind": "question", "at": AT, "text": "Which fruit?\nWhich day?", "answer": ""}
    parser.feed(json.dumps(result("r1", "t1", "Your questions have been answered", toolUseResult={
        "answers": {"Which day?": "Monday", "Which fruit?": "Pear"}})))
    assert parser.take()[0] == [{**q, "answer": "Pear\nMonday"}]


@pytest.mark.parametrize("given,answer", [({"Which day?": "Monday"}, "\nMonday"), ({"Which fruit?": "Pear"}, "Pear\n"), ({}, "")])
def test_an_unanswered_question_keeps_its_place(given, answer):
    (q,) = puts(use("a1", "t1", "AskUserQuestion", ask("Which fruit?", "Which day?")),
                result("r1", "t1", toolUseResult={"answers": given}))
    assert q["answer"] == answer


def test_a_cancelled_question_stays_unanswered():
    got = puts(use("a1", "t1", "AskUserQuestion", ask("Which fruit?")),
               result("r1", "t1", DENIED, error=True, toolUseResult="User rejected tool use",
                      toolDenialKind="user-rejected"),
               interrupted("i1", tool=True))
    assert [(e["kind"], e.get("answer", e["text"])) for e in got] == [("question", ""), ("note", "Interrupted")]


def test_a_compaction_is_a_note():
    (note,) = puts(boundary("c1"))
    assert (note["id"], note["kind"], note["text"]) == ("c1", "note", "Conversation summarised")


def test_an_interrupt_fails_what_still_ran():
    got = puts(use("a1", "t1"), use("a2", "t2"),
               result("r1", "t1", DENIED, error=True, toolDenialKind="user-rejected"), interrupted("i1", tool=True))
    assert [(e["id"], e.get("state", e.get("text"))) for e in got] == [
        ("t1", "failed"), ("t2", "failed"), ("i1", "Interrupted")]


def test_a_streaming_interrupt_after_a_refusal_is_a_note():
    got = puts(use("a1", "t1"), result("r1", "t1", DENIED, error=True, toolDenialByPerson=True), interrupted("i1"))
    assert got[-1]["text"] == "Interrupted"


@pytest.mark.parametrize("record", [
    blocks("x", [{"type": "thinking", "thinking": "hm"}]),
    typed("x", "A summary", origin=None, isCompactSummary=True),
    typed("x", "Some context", isMeta=True),
    typed("x", [{"type": "text", "text": "Skill text"}], origin=None, isMeta=True),
    typed("x", "Do this", isSidechain=True),
    said("x", "Helper text", isSidechain=True),
    typed("x", "<task-notification>done</task-notification>", origin={"kind": "task-notification"}),
    queued("x", "<task-notification>done</task-notification>", kind="task-notification", mode="task-notification"),
    typed("x", "Hi from next door", origin={"kind": "peer"}, isMeta=True),
    queued("x", "Hi from next door", kind="peer"),
    typed("x", "<command-name>/compact</command-name>", origin=None),
    typed("x", "<local-command-stdout>ok</local-command-stdout>", origin=None),
    typed("x", "<local-command-stderr>no</local-command-stderr>", origin=None),
    typed("x", "<local-command-caveat>hm</local-command-caveat>", origin=None),
    typed("x", "<bash-input>ls</bash-input>", origin=None),
    typed("x", "<bash-stdout>ls</bash-stdout>", origin=None),
    rec("attachment", "x", attachment={"type": "hook_success", "content": "hook says"}),
    {"type": "queue-operation", "operation": "enqueue", "content": "text"},
    rec("brand-new", "x", message={"role": "user", "content": "text"}),
    result("x", "unknown-tool"),
    channel("x", "", 'port="run_end"'),
])
def test_what_is_not_shown(record):
    assert parse(record).take() == ([], None)


def test_a_line_without_a_time_uses_the_last_one():
    for bad in (None, "soon", 5, "9999-99-99"):
        got = puts(typed("u1", "One"), said("a1", "Two", timestamp=bad))
        assert got[1]["at"] == AT


# --- rewinds ---

def test_two_tools_in_one_message_are_not_a_rewind():
    parser = parse(typed("u1", "Go"), use("a", "ta", parent="u1"), use("b", "tb", parent="a"),
                   result("ra", "ta", parent="a"), result("rb", "tb", parent="b"), said("s1", "Done", "rb"),
                   turn_end("e1", "s1"), typed("u2", "More", "e1"))
    entries, drop = parser.take()
    assert drop is None and [e["id"] for e in entries] == ["u1", "ta", "tb", "s1", "u2"]


CHAT = [typed("p1", "One"), said("s1", "First", "p1"), turn_end("e1", "s1"),
        typed("p2", "Two", "e1"), said("s2", "Second", "p2"), use("a2", "t2", parent="s2")]


def test_a_rewind_drops_what_the_agent_no_longer_has():
    parser = parse(*CHAT)
    parser.take()
    parser.feed(json.dumps(typed("p3", "Two again", "e1")))
    entries, drop = parser.take()
    assert drop == "p2" and [e["id"] for e in entries] == ["p3"]
    parser.feed(json.dumps(result("r2", "t2")))  # a late result must not bring a dropped step back
    assert parser.take() == ([], None)


def test_a_rewind_within_one_read_leaves_nothing_behind():
    entries, drop = parse(*CHAT, typed("p3", "Two again", "e1")).take()
    assert drop is None and [e["id"] for e in entries] == ["p1", "s1", "p3"]


def test_two_rewinds_in_one_read_keep_the_earliest():
    parser = parse(*CHAT)
    parser.take()
    for r in (typed("p3", "Two again", "e1"), typed("p4", "Two once more", "e1")):
        parser.feed(json.dumps(r))
    entries, drop = parser.take()
    assert drop == "p2" and [e["id"] for e in entries] == ["p4"]


def test_a_retyped_first_prompt_starts_over():
    parser = parse(typed("p1", "Oen"))
    parser.take()
    parser.feed(json.dumps(typed("p2", "One")))
    assert parser.take()[1] == "p1"


def test_a_retyped_first_prompt_after_a_start_hook_starts_over():
    parser = parse(rec("attachment", "h1", attachment={"type": "hook_success"}), typed("p1", "Oen", "h1"))
    parser.take()
    parser.feed(json.dumps(typed("p2", "One", "h1")))
    assert parser.take()[1] == "p1"


def test_a_wake_after_a_rewind_drops_too():
    parser = parse(*CHAT)
    parser.take()
    parser.feed(json.dumps(channel("w1", "Run ended", 'port="run_end"', "e1")))
    assert parser.take()[1] == "p2"


def test_a_compaction_is_not_a_rewind():
    parser = parse(*CHAT, boundary("c1", "a2"), typed("cs", "Summary", "c1", isCompactSummary=True))
    parser.take()
    parser.feed(json.dumps(typed("p3", "Three", "cs")))
    entries, drop = parser.take()
    assert drop is None and [e["id"] for e in entries] == ["p3"]


@pytest.mark.parametrize("logical", [None, "never-seen"])
def test_a_compaction_with_no_known_past_is_not_a_rewind(logical):
    parser = parse(*CHAT)
    parser.take()
    for r in (boundary("c1", logical), typed("p3", "Three", "c1")):
        parser.feed(json.dumps(r))
    assert parser.take()[1] is None


def test_an_unknown_parent_is_not_a_rewind():
    parser = parse(*CHAT)
    parser.take()
    parser.feed(json.dumps(typed("p3", "Three", "never-seen")))
    assert parser.take()[1] is None


def test_parents_in_a_circle_end():
    parser = parse(typed("p1", "One"), turn_end("x", "y"), turn_end("y", "x"), typed("p2", "Two", "y"))
    assert parser.take()[1] is None


# --- odd lines ---

@pytest.mark.parametrize("odd", [
    "not json", "", "[1, 2]", "null", "[" * 200_000,
    json.dumps(rec("user", "x", message=None)),
    json.dumps(rec("user", "x", message={"content": 5})),
    json.dumps(rec("user", "x", message={"content": [None, 5, {"type": []}, {"type": "text", "text": 5}]})),
    json.dumps(rec("user", "x", origin="human", message={"content": []})),
    json.dumps(rec("assistant", "x", message=[1])),
    json.dumps(rec("assistant", "x", message={"content": [{"type": "tool_use", "id": ["x"], "name": 5, "input": 5}]})),
    json.dumps(rec("assistant", "x", message={"content": [{"type": "text", "text": {"a": 1}}]})),
    json.dumps(rec("attachment", "x", attachment="queued_command")),
    json.dumps(rec("attachment", "x", attachment={"type": "queued_command", "prompt": {"a": 1}})),
    json.dumps(rec("system", ["x"], subtype=["compact_boundary"])),
    json.dumps(typed(["x"], "text")),
    json.dumps(typed("x" * 500, "text")),
    json.dumps({"type": ["user"]}),
])
def test_one_odd_line_changes_nothing(odd):
    parser = parse(odd, typed("u1", "Hello"))
    entries, drop = parser.take()
    assert [e["id"] for e in entries] == ["u1"] and drop is None and not parser.broken


@pytest.mark.parametrize("field", ["parentUuid", "logicalParentUuid"])
@pytest.mark.parametrize("bad", [["e1"], [], {"a": 1}, 5, 0])
def test_an_odd_parent_hides_no_later_prompt(field, bad):
    odd = {**turn_end("x"), field: bad}
    parser = parse(typed("p1", "One"), odd, typed("p2", "Two", "x"), said("s2", "Yes", "p2"), typed("p3", "Three", "s2"))
    entries, drop = parser.take()
    assert [e["id"] for e in entries] == ["p1", "p2", "s2", "p3"] and drop is None


def test_an_odd_question_is_a_step():
    assert puts(use("a1", "t1", "AskUserQuestion", {"questions": "?"}))[0]["kind"] == "step"


def test_two_finished_turns_with_nothing_is_broken():
    def turn(n):
        return [typed(f"u{n}", "Hi", f"e{n - 1}"), rec("reply-v9", f"a{n}", f"u{n}", text="?"), turn_end(f"e{n}", f"a{n}")]

    assert not parse(*turn(1)).broken
    assert not parse(*turn(1), said("s", "Hi"), turn_end("e2"), *turn(3)).broken
    assert parse(*turn(1), *turn(2)).broken


@pytest.mark.parametrize("type_", ["thinking", "redacted_thinking"])
def test_turns_of_only_thinking_are_not_broken(type_):
    records = []
    for n in (1, 2, 3):
        records += [channel(f"w{n}", "Run ended", 'port="run_end"'), blocks(f"a{n}", [{"type": type_}]), turn_end(f"e{n}")]
    assert not parse(*records).broken


# --- following a file ---

@pytest.fixture
def session(tmp_path):
    folder = tmp_path / "projects" / "-srv-demo"
    folder.mkdir(parents=True)
    return folder / f"{SID}.jsonl"


def data(*records):
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode()


def add(path, raw):
    with path.open("ab") as f:
        f.write(raw)


START = {"type": "transcript_start", "session_id": SID}


def ids(frames):
    return [e["id"] for f in frames if f["type"] == "transcript" for e in f["put"]]


def test_a_session_with_no_file_yet(session, tmp_path):
    follower = Follower(tmp_path)
    assert follower.read(SID) == [START] and follower.read(SID) == []
    add(session, data(typed("u1", "Hello")))
    assert follower.read(SID) == [{"type": "transcript", "drop_from": None, "put": [
        {"id": "u1", "kind": "owner", "at": AT, "text": "Hello"}]}]
    assert follower.read(SID) == []


def test_a_half_written_line_waits_for_its_newline(session, tmp_path):
    raw = data(typed("u1", "caf\u00e9"))
    at = raw.index("\u00e9".encode()) + 1
    follower = Follower(tmp_path)
    add(session, raw[:at])
    assert follower.read(SID) == [START]
    add(session, raw[at:-1])
    assert follower.read(SID) == []
    add(session, raw[-1:])
    (frame,) = follower.read(SID)
    assert frame["put"][0]["text"] == "caf\u00e9"


def test_a_new_session_id_starts_a_new_list(session, tmp_path):
    add(session, data(typed("u1", "Hello")))
    add(session.with_name(f"{SID2}.jsonl"), data(typed("u2", "Again")))
    follower = Follower(tmp_path)
    assert ids(follower.read(SID)) == ["u1"]
    frames = follower.read(SID2)
    assert frames[0] == {"type": "transcript_start", "session_id": SID2} and ids(frames) == ["u2"]


def test_restart_begins_again(session, tmp_path):
    add(session, data(typed("u1", "Hello")))
    follower = Follower(tmp_path)
    first = follower.read(SID)
    follower.restart()
    assert follower.read(SID) == first


@pytest.mark.parametrize("bad", ["*", "../x", "", None, 5, SID + "\n", SID.upper().replace("1", "G")])
def test_a_bad_session_id_reads_nothing(session, tmp_path, bad):
    add(session, data(typed("u1", "Hello")))
    assert Follower(tmp_path).read(bad) == []


def test_a_truncated_file_is_read_again(session, tmp_path):
    add(session, data(typed("u1", "Hello"), said("a1", "Hi", "u1")))
    follower = Follower(tmp_path)
    follower.read(SID)
    session.write_bytes(data(typed("u9", "New")))
    frames = follower.read(SID)
    assert frames[0] == START and ids(frames) == ["u9"]


def test_a_rewind_reaches_the_frames(session, tmp_path):
    add(session, data(*CHAT))
    follower = Follower(tmp_path)
    follower.read(SID)
    add(session, data(typed("p3", "Two again", "e1")))
    (frame,) = follower.read(SID)
    assert frame["drop_from"] == "p2" and ids([frame]) == ["p3"]


def test_frames_stay_under_512_kb(session, tmp_path):
    add(session, data(*CHAT))
    follower = Follower(tmp_path)
    follower.read(SID)
    many = [said(f"m{i}", "\u00e9" * 20_000) for i in range(60)]
    huge = said("huge", "\U0001f600" * 150_000)
    add(session, data(typed("p3", "Two again", "e1"), *many, huge))
    frames = follower.read(SID)
    assert len(frames) > 5 and all(len(json.dumps(f)) < 512 * 1024 for f in frames)
    assert ids(frames) == ["p3", *(f"m{i}" for i in range(60)), "huge"]
    assert [f["drop_from"] for f in frames] == ["p2"] + [None] * (len(frames) - 1)


def test_a_broken_conversation_is_reported_once(session, tmp_path):
    add(session, data(typed("u1", "Hi"), turn_end("e1", "u1"), typed("u2", "Hi", "e1"), turn_end("e2", "u2")))
    follower = Follower(tmp_path)
    assert follower.read(SID) == [START, {"type": "transcript_broken"}]
    add(session, data(said("a1", "Hi")))
    assert follower.read(SID) == []


def test_a_replaced_file_ends_a_broken_conversation(session, tmp_path):
    add(session, data(typed("u1", "Hi"), turn_end("e1", "u1"), turn_end("e2", "e1")))
    follower = Follower(tmp_path)
    assert follower.read(SID)[-1] == {"type": "transcript_broken"}
    add(session, data(*[turn_end(f"x{i}", "e2") for i in range(9)]))
    assert follower.read(SID) == []
    with session.open("r+b") as f:  # shorter than it was, longer than when it broke
        f.truncate(session.stat().st_size - 5)
    frames = follower.read(SID)
    assert frames == [START, {"type": "transcript_broken"}]
    session.write_bytes(data(typed("u9", "New")))
    frames = follower.read(SID)
    assert frames[0] == START and ids(frames) == ["u9"]


def test_a_broken_conversation_whose_file_goes_is_not_reported_again(session, tmp_path):
    add(session, data(turn_end("e1"), turn_end("e2", "e1")))
    follower = Follower(tmp_path)
    follower.read(SID)
    session.unlink()
    assert follower.read(SID) == [] and follower.read(SID) == []


def test_a_file_that_cannot_be_read_gives_nothing(session, tmp_path):
    session.mkdir()
    assert Follower(tmp_path).read(SID) == [START]


def test_a_long_list_arrives_whole_in_frames_of_at_most_2000(session):
    from app.transcript.claude import _frames
    from app.transcript.entries import FRAME_ENTRIES_MAX

    assert FRAME_ENTRIES_MAX == 2000
    records = [typed(f"u{n}", "x", f"u{n - 1}" if n else None) for n in range(6000)]
    add(session, data(*records))
    frames = Follower(session.parent.parent.parent).read(SID)
    assert frames[0] == START
    puts = frames[1:]
    assert all(len(f["put"]) <= 2000 for f in puts)
    assert [e["id"] for f in puts for e in f["put"]] == [f"u{n}" for n in range(6000)]
    assert all(f["drop_from"] is None for f in puts)
    framed = _frames([{"id": f"e{n}", "kind": "note", "at": 1.0, "text": "x"} for n in range(5000)], "d")
    assert [f["drop_from"] for f in framed] == ["d", None, None]
