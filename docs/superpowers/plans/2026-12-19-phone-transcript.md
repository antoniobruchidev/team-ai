# The Conversation on the Phone: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The phone app shows an Operator's or Super's conversation as text wrapped to the phone, with tool calls in a row on one line and the live terminal a tap away.

**Architecture:**
- A new backend package `app/transcript` turns each agent's records into one list of entries, held in memory by a `TranscriptStore`.
- Claude Code Operators: the harness MCP server (inside the session, as the Operator's user) follows the conversation file, parses it and sends entries over the channel socket it already holds. Super: the backend follows the file itself with the same code. OpenCode and Codex: their adapters make entries from their servers.
- The phone reads one new socket per pane. The newest entries, older pages and step details all come over it, so its one access check covers everything and no HTTP request refreshes the shell unlock.
- The terminal stays mounted under the conversation, because menus are still read off its screen.

**Tech Stack:** FastAPI, asyncio, websockets, httpx (backend); Expo SDK 57, React Native, zustand, jest (phone). No new dependency.

**Spec:** docs/superpowers/specs/2026-12-19-phone-transcript-design.md

## Global Constraints

- Tests run **only** through `scripts/test.sh` (backend; paths relative to `backend/`) and `scripts/test-mobile.sh` (paths relative to `mobile/`), one run at a time. Never bare `pytest` or `jest`. Test temp files never go to /tmp.
- Commit after every task with the message the task gives, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Work on branch `feat/phone-transcript`.
- A file added or changing purpose updates `FILETREE.md` in the same commit (`/filetree:update`). The one CHANGELOG line goes in with Task 10.
- The repo is public. Fixtures are made-up conversations in the recorded shape: no real conversation, host, path, token or account.
- Conversation text is held in memory only: never in the database, on disk or in a log line, and never in an exception message that gets logged.
- The Operator's home stays closed to the backend. Raw file lines never leave the Operator's side.
- Frames from an Operator are untrusted: check kind, types and sizes, and drop what doesn't fit.
- Step input and output: 4096 characters each, then the line `… cut here; the terminal has the rest`. Store ceiling: 16 MB (16 * 1024 * 1024) per session, counting what each entry takes in memory.
- A finished message or step reaches an open phone pane within about 2 seconds: the file is checked every 0.5 s.
- Copy, exactly: `Conversation`, `Terminal`, `Working…`, `Waiting for you`, `May be waiting for you`, `No messages yet`, `Open the terminal to see the question`, `Conversation summarised`, `Interrupted`, `Earlier messages are no longer shown`.
- `mobile/` is PolyForm Noncommercial 1.0.0; the parser and the feed are backend code (AGPL).
- Do not stage the owner's files: `config/models.yaml`, `frontend/public/assets/gestures/pose_landmarker_full.task`, `team-ai-ticket-server-local-services.md`, `piexl7pro-*.mp4`.

## Review Focus

1. **The file is read mid-write.** The last line may be half written. It must be kept until its newline comes, not dropped or parsed. Task 3 tests a line split across two reads, including inside a UTF-8 character.
2. **A message sent while the agent is busy** appears in several records. It must show once. Task 3 tests the queued and delivered records together.
3. **Switching workflow, or a reconnect, while older entries load.** An answer for the previous list must not land in the new one. Each list has an epoch number. Task 8 tests a late `older` answer.
4. **A menu whose question can't be found.** The buttons must never appear with nothing to say what they answer. Task 9 tests the fallback line.
5. **The shell unlock lapses while Super's conversation is open.** The feed closes with 4423 before anything more is sent. Task 5 tests it.

## The entry and the socket

These shapes are shared by most tasks.

**Entry** (a dict; `id` is stable for the same record):

| Field | Kinds | Meaning |
|---|---|---|
| `id` | all | string, at most 128 characters |
| `kind` | all | `owner`, `event`, `say`, `step`, `question`, `note` |
| `at` | all | seconds since 1970, float |
| `text` | all but `step` | the text; for `question`, the question |
| `title` | `step` | short plain words, at most 120 characters, one line |
| `state` | `step` | `running`, `done`, `failed`, `refused` |
| `input`, `output` | `step` | cut text; **never** sent in a list, only for one opened step |
| `answer` | `question` | the owner's answer, or `""` while open |

**Agent side to backend**, on `/ws/operator/{slug}/channel`:
- `{"type": "transcript_start"}`: a new list begins.
- `{"type": "transcript", "put": [Entry], "drop_from": id | null}`: `drop_from` removes that entry and all after it, before the puts. Frames stay under 512 KB.
- `{"type": "transcript_broken"}`: the parser can't read this conversation.

**Backend to phone**, on `/ws/operator/{slug}/transcript` and `/ws/super/transcript`:
- `{"type": "start", "epoch": int, "available": bool, "entries": [...], "more": bool, "trimmed": bool}`: the newest 100, oldest first. Sent on connect, and again after a new session, a `drop_from` or a broken report. It ends any `older` request under way, also when its epoch is unchanged: that happens on a reconnect, and in place of a long backlog or of a put with over 100 entries. The phone replaces its whole list with it, with one exception: the epoch is unchanged, it is available with `more: true`, and the phone holds its oldest entry (the same id and the same `at`). Then the phone keeps what it holds before that entry, with its own `more` and `trimmed`, and the start's entries replace everything from there on. After a Stop it comes with epoch 0, `available: false` and no entries.
- `{"type": "put", "epoch": int, "entries": [...]}`: new or changed entries.
- `{"type": "older", "epoch": int, "before": id, "entries": [...], "more": bool, "trimmed": bool}` answers the phone's `{"older": id, "epoch": int}`: the 100 before that entry. `before` repeats the id asked about: the phone drops an answer whose `before` isn't its oldest entry. A request that a new `start` overtakes may get no answer.
- `{"type": "step", "epoch": int, "id": str, "input": str, "output": str, "dropped"?: true}` answers `{"step": id, "epoch": int}`. Unknown id: both empty. `dropped` is there only when the details went for the memory ceiling, alone or with their entry; an older phone ignores it. An id over 128 characters, or one that can't be encoded, gets no answer here or for `older`.

---

### Task 1: Record what the agents really write

No product code. The result is `docs/superpowers/spikes/2026-12-19-transcripts.md`, which later tasks read.

**Files:**
- Create: `docs/superpowers/spikes/2026-12-19-transcripts.md`
- Create: `scripts/spike-codex-history.py`

Already known, to write down first (seen in Claude Code 2.1.345 to 2.1.353):
- Lines with `type` `user` or `assistant` carry `message.content` (a string or blocks), `uuid`, `parentUuid`, `timestamp`, `isMeta`, `isSidechain`.
- The owner's typed text: `type: user`, not `isMeta`, `origin: {"kind": "human"}` or no origin.
- A TeamAI wake: `type: user`, `isMeta: true`, `origin: {"kind": "channel", "server": ...}`, text starting `<channel source="...`. One that arrives while the agent is busy: `type: attachment`, `attachment.type: queued_command`, `attachment.prompt` starting `<channel `.
- `queue-operation` lines repeat queued text: ignore them all.
- Compaction: `type: system`, `subtype: compact_boundary`, with `parentUuid: null` and `logicalParentUuid`; the summary is a `user` line with `isCompactSummary: true`.
- A finished turn: `type: system`, `subtype: turn_duration`.
- Thinking blocks are stored with empty text.
- OpenCode 2.3.0's `/openapi.json`: `GET /api/session/{id}/message` with `limit`, `order`, `cursor` returns `user`, `synthetic`, `assistant` (content `text`, `reasoning`, `tool` with `state.status` `streaming`, `running`, `completed`, `error`), `compaction`, `idle` and others.

- [ ] **Step 1: Record one Claude Code session** in an empty scratch folder through a PTY, on the owner's subscription, with the cheapest model. Cover: a question tool call answered, a permission refused, a permission allowed, two tool calls in one message, a message sent while busy, an interrupt, and a rewind followed by a new message. End the whole process group afterwards.
- [ ] **Step 2: Write down, for each case,** the record's fields and where the next `parentUuid` points. Shapes only, no content.
- [ ] **Step 3: Write `scripts/spike-codex-history.py`.** It starts a Codex app server as the Operator user, the way `codex.py` does, resumes a given thread id, and prints only the counts of `thread.turns[*].items[*].type` and whether `commandExecution` items carry `command` and `aggregatedOutput`. It prints no text and no account data, and starts no turn.
- [ ] **Step 4: Ask the owner to run it** on a Codex Operator that has run commands. This may wait; only Task 7's history depends on it.
- [ ] **Step 5: Commit** `docs: what each agent's conversation records hold`

### Task 2: Entries and the store

**Files:**
- Create: `backend/app/transcript/__init__.py` (empty), `backend/app/transcript/entries.py`, `backend/app/transcript/store.py`
- Test: `backend/tests/transcript/test_entries.py`, `backend/tests/transcript/test_store.py`

**Interfaces:**
- Produces, in `entries.py`:
  - `KINDS: frozenset[str]`, `STATES: frozenset[str]`, `DETAIL_MAX = 4096`
  - `cut(text: str, limit: int = DETAIL_MAX) -> str`
  - `clean(raw: object) -> dict | None`: the checked entry with only known fields, or None
  - `brief(entry: dict) -> dict`: without `input` and `output`
  - `step_title(tool: str, args: object) -> str`
- Produces, in `store.py`:
  - `class TranscriptStore(bus: Bus, *, max_bytes: int = 16 * 1024 * 1024)`
  - `start(key: str) -> None`, `put(key, entries: list, drop_from: str | None = None) -> None`, `broken(key) -> None`, `forget(key) -> None`
  - `page(key, before: str | None = None, limit: int = 100) -> dict` with `entries, more, trimmed`
  - `head(key) -> dict`: the `start` frame; `step(key, id) -> dict`; `epoch(key) -> int`
  - `bus` publishes ready-to-send `start` and `put` frames under `key`. The Bus is `app.store.bus.Bus`.

- [ ] **Step 1: Write the failing tests.** In `test_entries.py`:

```python
@pytest.mark.parametrize("tool,args,title", [
    ("Read", {"file_path": "/srv/app/config.py"}, "Read config.py"),
    ("Edit", {"file_path": "/srv/app/config.py"}, "Changed config.py"),
    ("Write", {"file_path": "/srv/app/new.py"}, "Wrote new.py"),
    ("Bash", {"command": "npm test\necho done"}, "Ran: npm test"),
    ("mcp__harness__start_run", {}, "Start run"),
    ("SomethingNew", {"x": 1}, "SomethingNew"),
    ("Read", None, "Read"),
    ("Bash", {"command": ["not", "text"]}, "Bash"),
])
def test_step_titles(tool, args, title):
    assert step_title(tool, args) == title

def test_a_long_title_is_one_short_line():
    t = step_title("Bash", {"command": "x" * 500})
    assert len(t) <= 120 and "\n" not in t and t.endswith("…")

def test_cut_says_so():
    assert cut("a" * 4096) == "a" * 4096
    assert cut("a" * 5000) == "a" * 4096 + "\n… cut here; the terminal has the rest"

@pytest.mark.parametrize("raw", [
    None, [], {"kind": "say"}, {"id": "a", "kind": "html", "at": 1, "text": "x"},
    {"id": "a" * 129, "kind": "say", "at": 1, "text": "x"}, {"id": "a", "kind": "say", "at": 1, "text": 5},
    {"id": "a", "kind": "say", "at": float("nan"), "text": "x"},
    {"id": "a", "kind": "step", "at": 1, "title": "t", "state": "maybe"}])
def test_clean_drops_what_does_not_fit(raw):
    assert clean(raw) is None

def test_clean_keeps_known_fields_only_and_cuts_details():
    got = clean({"id": "a", "kind": "step", "at": 1, "title": "t", "state": "done", "input": "i" * 9000, "evil": 1})
    assert "evil" not in got and got["input"] == cut("i" * 9000) and got["output"] == ""
```

In `test_store.py`, with `say(id, text="x")` and `step(id, **kw)` helpers:

```python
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
```

Also: an unknown key gives an empty, unavailable head; `broken` gives `available: False` and publishes a `start`; epochs never repeat after `forget` then `start`; a `before` id that is gone gives an empty page with `more: False`.

- [ ] **Step 2:** Run `scripts/test.sh tests/transcript`. Expected: fails, module not found.
- [ ] **Step 3: Implement.** `step_title` for `mcp__<server>__<tool>` is the tool's name with underscores as spaces and a capital first letter. Sizes count the encoded text of an entry. `say`, `owner` and `question` text is cut at 100,000 characters. Epochs come from one counter in the store.
- [ ] **Step 4:** Run it again. Expected: passes.
- [ ] **Step 5: Commit** `feat(transcript): the entries of a conversation and their store`

### Task 3: Read Claude Code's file

**Files:**
- Create: `backend/app/transcript/claude.py`
- Test: `backend/tests/transcript/test_transcript_claude.py`, with line builders in the test file

**Interfaces:**
- Consumes: `step_title`, `cut`.
- Produces:
  - `class ClaudeParser`: `feed(line: str) -> None`; `take() -> tuple[list[dict], str | None]`, the puts and `drop_from` since the last take; `broken: bool`
  - `class Follower(claude_dir: Path)`: `read(session_id: str) -> list[dict]`. Returns the channel frames to send now (`transcript_start`, `transcript`, `transcript_broken`), and keeps its place between calls. A changed session id starts a new list. `restart()` makes the next read begin again.
  - This module imports only the standard library and `app.transcript.entries`, because it runs inside the Operator's MCP server.

Rules the tests pin:

| Record | Entry |
|---|---|
| typed text | `owner` |
| `<channel ... port="telegram">` | `owner`, the body without its tag and without the sentences TeamAI puts around the owner's text |
| any other channel message, direct or queued | `event`: the body's first non-empty line, at most 140 characters. A message between an Operator and Super: `<sender>: <its text's first line>` |
| `queued_command` from the owner | `owner`, once |
| assistant `text` block | `say` |
| `tool_use` | `step`, `running`, until its `tool_result`: `done`, or `failed` when `is_error` |
| a refused permission (`toolDenialByPerson` is true) | the step's state is `refused`; any other denial or interrupt is `failed` |
| the question tool | `question`, with `answer` from its result's `toolUseResult.answers` |
| `compact_boundary` | `note` "Conversation summarised" |
| `[Request interrupted by user...` | `note` "Interrupted"; steps still running become `failed`. No note for `... for tool use]` right after a refused step |
| thinking, `isCompactSummary`, other `isMeta`, `isSidechain`, task notifications, messages from other sessions, hook output, `queue-operation`, slash and `!` commands with their output (`<command-name>`, `<local-command-...>`, `<bash-...>`), unknown kinds | nothing |

- [ ] **Step 1: Write the failing tests:** one per table row, and:
  - `test_a_half_written_line_waits_for_its_newline`: write the bytes of one line in two parts, split inside `é`; the first read gives nothing, the second gives the entry.
  - `test_two_tools_in_one_message_are_not_a_rewind`: tool uses A then B, result A with parent A, result B with parent B, then the next text. Nothing is dropped.
  - `test_a_rewind_drops_what_the_agent_no_longer_has`: prompts P1, P2 with replies, then P3 whose ancestors include P1 but not P2. `drop_from` is P2's id.
  - `test_a_compaction_is_not_a_rewind`: a prompt after `compact_boundary` reaches the earlier prompts through `logicalParentUuid`.
  - `test_an_unknown_parent_is_not_a_rewind`.
  - `test_one_odd_line_changes_nothing`: not JSON, a list, `message: null`, content of the wrong type; each is skipped and the next good line still works.
  - `test_two_finished_turns_with_nothing_is_broken`; one such turn is not.
  - `test_a_new_session_id_starts_a_new_list`, and `test_a_session_with_no_file_yet` gives `transcript_start` only.
  - `test_frames_stay_under_512_kb` for a file that makes several megabytes of entries.
  - `test_a_truncated_file_is_read_again`: the file becomes shorter than the place kept; a new list starts.
- [ ] **Step 2:** Run `scripts/test.sh tests/transcript/test_transcript_claude.py`. Expected: fails.
- [ ] **Step 3: Implement.** The file is the one match of `projects/*/{session_id}.jsonl`, and the session id must match `[0-9a-f-]{36}` before it goes into a glob. Keep the byte offset and the unfinished tail. The rewind rule, which the tests don't fully determine: keep `uuid -> parentUuid or logicalParentUuid` for every line. On each new prompt (typed or wake), walk up its ancestors to the nearest prompt already shown. If other shown prompts came after that one, drop from the first of them. If the walk reaches an unknown id, drop nothing. Take details from Task 1's record where it differs from this table, and correct the table.
- [ ] **Step 4:** Run it again. Expected: passes.
- [ ] **Step 5: Commit** `feat(transcript): read Claude Code's conversation file as entries`

### Task 4: An Operator's conversation reaches the phone's socket

**Files:**
- Modify: `backend/app/operator/mcp_server.py` (`WsChannel`), `backend/app/api/operator.py`, `backend/app/operator/service.py`, `backend/app/operator/replies.py`, `backend/app/main.py`
- Create: `backend/app/api/transcript.py`
- Test: `backend/tests/operator/test_mcp_server.py`, `backend/tests/api/test_transcript_api.py`

**Interfaces:**
- Consumes: `Follower`, `TranscriptStore`, `clean`.
- Produces:
  - `app.state.transcripts: TranscriptStore`, keyed by workflow slug; Super's key is `superop.service.KEY`, kept apart in its own store `app.state.super_transcript`, so no slug can collide with it.
  - `async def serve(ws: WebSocket, store: TranscriptStore, key: str, allowed: Callable[[], bool] | None = None, every_s: float = 5.0) -> None` in `api/transcript.py`: the whole phone side of one socket. When `allowed` returns False it closes with 4423 before sending anything more.
  - `OperatorService(..., transcripts=None)` with `transcript(slug: str, frame: dict) -> None`, ignored when no session of that workflow is live.

- [ ] **Step 1: Write the failing tests.**
  - MCP server: after connect it sends `transcript_start`, then the entries; a line added to the file is sent within 1 s; after the socket drops and reconnects the whole conversation is sent again; an unreadable file doesn't stop the wakes.
  - Access to `/ws/operator/{slug}/transcript`: the owner gets `start`; Operator, box and TV tokens, and a device pending or denied, are refused with the same codes as the terminal. Parametrise it over both paths so they can't drift apart.
  - An Operator's frame can't reach another workflow's list, and a malformed frame (not a list, 10,000 entries, bad kinds) leaves the good entries and the socket working.
  - The feed: `start`, then `put` after a new entry; `older` and `step` answers carry the epoch; an `older` with an old epoch is ignored; a client frame that isn't JSON is ignored.
  - Nothing is lost or doubled between the `start` frame and the first `put` (subscribe before the snapshot, as the terminal does).
  - Stop forgets the list; the store is empty after a session ends by itself.
  - `test_a_reply_missing_from_the_entries_marks_it_broken`: a reply posted for a Claude Code Operator whose text isn't in the last `say` 5 seconds later gives `available: False`. Compare with whitespace collapsed; the reply may hold more than the last `say`.
- [ ] **Step 2:** Run `scripts/test.sh tests/api/test_transcript_api.py tests/operator/test_mcp_server.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** A second loop beside `_report_loop` calls `Follower.read` in a thread every 0.5 s, with the session id from the latest report, and `restart()` on each new connection. Websocket sends from two loops share one lock. `_channel_acks` hands frames of the three transcript types to `OperatorService.transcript`. Put at most 2,000 entries per frame.
- [ ] **Step 4:** Run them again, then `scripts/test.sh` in full. Expected: passes.
- [ ] **Step 5: Commit** `feat(transcript): an Operator's conversation over its own socket`

### Task 5: Super's conversation

**Files:**
- Modify: `backend/app/superop/service.py`, `backend/app/api/superop.py`
- Test: `backend/tests/api/test_super_api.py`, `backend/tests/api/test_super_remote.py`

**Interfaces:**
- Consumes: `Follower`, `TranscriptStore`, `serve`, `_desk_or_unlocked`, `shell_allowed(..., refresh=False)`.
- Produces: `/ws/super/transcript`. The service follows the file while its session lives, reading `settings.claude_sessions_dir.parent` as the Claude folder.

- [ ] **Step 1: Write the failing tests:** this machine gets the feed; a remote device without the unlock is closed with 4423, or 4403 with shell handoffs off; an unlock that lapses closes the feed with 4423 and an entry added after the lapse is never sent; watching and opening a step don't refresh the idle timer; the Super token itself, Operator tokens and TV tokens are refused; Stop ends the follower; messages from Operators and TeamAI are `event` entries.
- [ ] **Step 2:** Run those files. Expected: the new tests fail.
- [ ] **Step 3: Implement.** Feed the follower's frames through the same `clean` path as an Operator's.
- [ ] **Step 4:** Run them again. Expected: passes.
- [ ] **Step 5: Commit** `feat(transcript): Super's conversation, behind the shell unlock`

### Task 6: OpenCode's conversation

**Files:**
- Create: `backend/app/transcript/opencode.py`
- Modify: `backend/app/operator/agents/opencode_client.py`, `backend/app/operator/agents/opencode.py`, `backend/app/operator/agents/base.py`, `backend/app/operator/service.py`
- Test: `backend/tests/transcript/test_opencode.py`, `backend/tests/operator/test_opencode_client.py`, `backend/tests/operator/fake_opencode.py`, `backend/tests/operator/test_agents.py`

**Interfaces:**
- Produces:
  - `OpenCodeClient.messages(sid: str, *, order: str, limit: int = 100, cursor: str | None = None) -> tuple[list[dict], str | None]`
  - `entries_of(message: dict) -> list[dict]`
  - `LaunchContext.transcript: Any = None`: an object with `start()`, `put(entries, drop_from=None)`, `broken()`, bound to the workflow. Task 7 uses it too.

- [ ] **Step 1: Write the failing tests:** `user` gives `owner`; `synthetic` gives `event`, or `owner` when its metadata says the wake came from Telegram; `assistant` gives `say` per text part and `step` per tool part, in order, with `running`, `done` and `failed` from the state, and the error's message as output; `reasoning` gives nothing; a completed `compaction` gives the note; an `idle` with outcome `interrupted` gives the note; unknown types give nothing. Adapter: a resumed session sends its whole history across several pages; a running tool turns `done` without a duplicate; a failing messages call leaves replies, wakes and status working.
- [ ] **Step 2:** Run `scripts/test.sh tests/transcript/test_opencode.py tests/operator/test_opencode_client.py`. Expected: fails.
- [ ] **Step 3: Implement.** On launch, page through in ascending order. After that each poll reads the newest 20 in descending order and puts those that changed. When the newest message sent is no longer in the session, start the list again.
- [ ] **Step 4:** Run them and `scripts/test.sh tests/operator`. Expected: passes.
- [ ] **Step 5: Commit** `feat(transcript): an OpenCode Operator's conversation`

### Task 7: Codex's conversation

**Files:**
- Create: `backend/app/transcript/codex.py`
- Modify: `backend/app/operator/agents/codex.py`, `backend/tests/operator/fake_codex.py`
- Test: `backend/tests/transcript/test_codex.py`, and the Codex adapter's tests

**Interfaces:**
- Consumes: `LaunchContext.transcript`.
- Produces: `entry_of(item: dict, *, running: bool) -> dict | None`.

- [ ] **Step 1: Write the failing tests:** `userMessage` gives `owner`, or `event` when it starts with the prefix the adapter puts on wakes; `agentMessage` gives `say` for both phases; `commandExecution` gives a `step` with `Ran: <command>`, output `aggregatedOutput`, `failed` when `exitCode` isn't 0; an MCP tool item uses `step_title`; `reasoning` gives nothing; `item/started` then `item/completed` with one id gives one entry; a side thread's items give nothing; a turn interrupted gives the note.
- [ ] **Step 2:** Run them. Expected: fails.
- [ ] **Step 3: Implement the live part** in `_event`.
- [ ] **Step 4: History.** If Task 1's script showed that `thread/resume` returns old items with their tool calls, send `thread.turns[*].items[*]` at launch and test it with the fake in that shape. **If it doesn't, stop here and ask the owner** before choosing another source or a partial history: the spec promises the whole conversation. If the owner hasn't run the script yet, commit the live part, say so, and go on with Task 8.
- [ ] **Step 5:** Run `scripts/test.sh` in full. Expected: passes.
- [ ] **Step 6: Commit** `feat(transcript): a Codex Operator's conversation`

### Task 8: The phone's feed

**Files:**
- Create: `mobile/src/transcript.ts` (pure), `mobile/src/transcriptFeed.ts` (the socket)
- Modify: `mobile/src/terminalFeed.ts`, to share its reconnecting socket
- Test: `mobile/src/transcript.test.ts`, `mobile/src/transcriptFeed.test.ts`

**Interfaces:**
- Produces, in `transcript.ts`:
  - `type Entry`, as the table above without `input` and `output`
  - `interface Talk { epoch: number; available: boolean; entries: Entry[]; more: boolean; trimmed: boolean; loaded: boolean }`, `emptyTalk: Talk`
  - `applyFrame(talk: Talk, frame: unknown): Talk`: the same object when nothing changed
  - `type Row = { type: 'entry'; key: string; entry: Entry } | { type: 'steps'; key: string; steps: Entry[]; failed: number }`
  - `rowsOf(entries: Entry[]): Row[]`, `stepsLine(steps: Entry[]): string`
- Produces, in `transcriptFeed.ts`: `connectTranscript(target: { path: string; unlock?: boolean }, handlers: { onFrame(frame: unknown): void; onClosed(code: number): void }): { close(): void; send(message: object): void }`

- [ ] **Step 1: Write the failing tests:**

```ts
const step = (id: string, title: string, state = 'done') => ({ id, kind: 'step', at: 1, title, state }) as Entry;
const say = (id: string) => ({ id, kind: 'say', at: 1, text: id }) as Entry;

test('steps in a row share one row, and anything between splits them', () => {
  const rows = rowsOf([say('a'), step('b', 'Read x'), step('c', 'Ran: y'), say('d'), step('e', 'Read z')]);
  expect(rows.map((r) => (r.type === 'steps' ? r.steps.map((s) => s.id).join() : r.entry.id))).toEqual(['a', 'b,c', 'd', 'e']);
});
test('a row of steps keeps its key while it grows', () => {
  expect(rowsOf([step('b', 'x')])[0]!.key).toBe(rowsOf([step('b', 'x'), step('c', 'y')])[0]!.key);
});
test('the line counts, then names', () => {
  expect(stepsLine([step('a', 'Read config.py')])).toBe('Read config.py');
  expect(stepsLine([step('a', 'Read a'), step('b', 'Ran: t'), step('c', 'Read c')])).toBe('3 steps: Read a, Ran: t, Read c');
});
test('a late older page of another epoch is dropped', () => {
  const talk = applyFrame(emptyTalk, { type: 'start', epoch: 2, available: true, entries: [say('x')], more: true, trimmed: false });
  expect(applyFrame(talk, { type: 'older', epoch: 1, entries: [say('old')], more: false, trimmed: false })).toBe(talk);
});
```

  Also: `put` updates by id in place and appends the rest; `older` goes in front without doubling an id; `failed` counts `failed` and `refused`; a frame that isn't an object, or entries of an unknown kind, change nothing. Feed: it reconnects and gates as the terminal's feed does, sends the unlock, and `send` does nothing while closed. Every existing `terminalFeed` test still passes unchanged.
- [ ] **Step 2:** Run `scripts/test-mobile.sh src/transcript`. Expected: fails.
- [ ] **Step 3: Implement.** Move the socket's open, retry, background and final-code handling out of `terminalFeed.connect` into one function both feeds use. A 404 or a refused handshake on a path an older TeamAI doesn't have looks like an unclean close: after 3 closes without one frame, call `onClosed(0)`.
- [ ] **Step 4:** Run `scripts/test-mobile.sh`. Expected: passes.
- [ ] **Step 5: Commit** `feat(mobile): the conversation feed`

### Task 9: What the pane says when the agent waits

**Files:**
- Modify: `mobile/src/menu.ts`, `mobile/src/useScreenMenu.ts`, `mobile/src/stores/operator.ts`, `mobile/src/stores/superStatus.ts`
- Create: `mobile/src/stateLine.ts`
- Test: `mobile/src/menu.test.ts`, `mobile/src/stateLine.test.ts`

**Interfaces:**
- Produces:
  - `menuQuestion(lines: string[]): string | null`
  - `useScreenMenu` also returns `question: string | null` and `changedAt: number`, the time of the last screen change (0 before the first)
  - both stores also give `state: 'stopped' | 'starting' | 'idle' | 'busy' | 'disconnected'`
  - `STILL_MS = 10_000`; `stateLine(a: { state: string; menu: boolean; changedAt: number; now: number }): 'Working…' | 'Waiting for you' | 'May be waiting for you' | null`

- [ ] **Step 1: Write the failing tests.** `menuQuestion`: the lines of the menu's own block above its first choice, up to the nearest full-width rule or box edge, without the box's characters, at most 12 lines; a permission prompt gives the command and its question; a menu at the very top of the screen, or with only blank lines above, gives null; text above the rule is never included. `stateLine`:

```ts
const at = { state: 'busy', menu: false, changedAt: 100_000, now: 101_000 };
test.each([
  [at, 'Working…'],
  [{ ...at, menu: true }, 'Waiting for you'],
  [{ ...at, now: 110_000 }, 'May be waiting for you'],
  [{ ...at, state: 'starting', now: 110_000 }, 'May be waiting for you'],
  [{ ...at, state: 'idle', now: 999_000 }, null],
  [{ ...at, changedAt: 0, now: 999_000 }, 'Working…'],
  [{ ...at, state: 'disconnected' }, null],
])('%o', (a, want) => expect(stateLine(a)).toBe(want));
```

- [ ] **Step 2:** Run `scripts/test-mobile.sh src/menu src/stateLine`. Expected: fails.
- [ ] **Step 3: Implement.** Take the screens of a real permission prompt and question from Task 1's recording, with made-up text.
- [ ] **Step 4:** Run `scripts/test-mobile.sh`. Expected: passes.
- [ ] **Step 5: Commit** `feat(mobile): the question above the menu buttons, and a line for a waiting agent`

### Task 10: The conversation in both panes

**Files:**
- Create: `mobile/src/ConversationView.tsx`, `mobile/src/SessionView.tsx`
- Modify: `mobile/src/OperatorPane.tsx`, `mobile/src/SuperPane.tsx`, `mobile/src/Choices.tsx`, `mobile/src/stores/ui.ts`, `mobile/src/stores/reset.ts`, `docs/guide/mobile-app.md`, `CHANGELOG.md`
- Test (new): `mobile/src/stores/ui.test.ts`

**Interfaces:**
- Consumes: everything from Tasks 8 and 9; `Markdown`, `TerminalView`, `Choices`.
- Produces:
  - `useUi` gains `view: { operator: 'conversation' | 'terminal'; super: 'conversation' | 'terminal' }` and `setView(pane, view)`; sign-out resets it.
  - `SessionView({ target: MenuTarget, terminalPath, transcriptPath, unlock, state, offered, question, changedAt, onScreen, onAnswered, onClosed })`: both layers, the switch and the buttons, used by both panes so they can't differ.
  - `Choices` gains `question?: string | null`.

- [ ] **Step 1: Write the failing store tests:** both panes default to `conversation`; setting one leaves the other; sign-out resets both. Run them. Expected: fails.
- [ ] **Step 2: Implement the view**, following mockup #565 variant A:
  - The terminal stays mounted at full size **under** the opaque conversation layer, so its screen is still read. It isn't hidden with zero size, opacity or `display`.
  - An inverted list: newest at the bottom, older pages asked for as the top nears, `maintainVisibleContentPosition` so it stays put when the owner has scrolled up, and a "jump to the latest" button then.
  - `owner`: a bubble on the right. `event` and `note`: small grey, centred. `say`: `Markdown`. `question`: the text with the answer under it. `steps`: one line of at least 44 px, with `(n failed)`, `(n refused)` or `(n failed, n refused)` in red; a tap lists them; a tap on one asks for its details and shows them in the fixed-width font.
  - The `Terminal` / `Conversation` button sits at the pane's top right, at least 44 px high.
  - With a menu up: the question, or `Open the terminal to see the question`, above the buttons. With `May be waiting for you`: a `Terminal` button beside it.
  - Unavailable, or `onClosed(0)`: the terminal, with one line saying why: `Update TeamAI on your computer to see the conversation here.` when its socket never gave a start while the terminal's works, `This agent's conversation can't be read, so here is its terminal.` when the list says it is broken, and `The conversation can't be shown here, so this is the terminal` for any other end.
  - At most 8 lines of question before it scrolls, so the buttons stay on screen.
- [ ] **Step 3:** Run `scripts/test-mobile.sh` and `npx tsc --noEmit` in `mobile/`. Expected: both pass.
- [ ] **Step 4: Write the guide** ("The Operator pane", "Super") and the CHANGELOG line under Added: `The phone app shows the Operator's and Super's conversation as text that fits the phone, with tool calls on one line. A button switches to the live terminal.`
- [ ] **Step 5: Commit** `feat(mobile): the conversation in the Operator's and Super's panes`

### Task 11: Check it against the real thing

- [ ] **Step 1:** Run both suites in full: `scripts/test.sh`, then `scripts/test-mobile.sh`.
- [ ] **Step 2: Feed a real file.** Run the parser over this machine's own large Claude Code session files and print only counts per kind, the time taken and `broken`. No text. It must not raise, must not be `broken`, and must read a 50 MB file in under 5 seconds.
- [ ] **Step 3: Live check** on ports other than 7440 and 7441, with a throwaway data folder: start a Claude Code Operator, follow `/ws/operator/{slug}/transcript`, and time a finished message from file to socket. Expected: under 2 seconds. End the whole process group.
- [ ] **Step 4: File the Eyeball tasks**, one claim each, after the commit: text keeps its size when the laptop pane is widened; steps share a line and open; scrolling back past a Stop and Start; the question above the buttons; `May be waiting for you`; Super behind the unlock; the switch to the terminal and back.
- [ ] **Step 5:** Tell the owner what to do, in order: restart the backend, build the app, install, try. Push and open the PR only after they say it works.
