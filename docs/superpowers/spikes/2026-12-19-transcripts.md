# What each agent's conversation records hold (spike, 2026-12-19)

Task 1 of the phone-transcript plan. The parser (Task 3) and the menu question (Task 9) are written from this.
Shapes only: every example here is made up or reduced to field names.

## How it was recorded

- Claude Code 2.1.353, driven under a PTY (110 x 40), model `haiku`, owner's subscription (no variable starting
  `CLAUDE` or `ANTHROPIC` passed), `--strict-mcp-config --setting-sources ''` so no MCP server, plugin or helper ran.
  Three short sessions in empty scratch folders. The session file is
  `~/.claude/projects/<folder-name>/<session-id>.jsonl`; only the three sessions' own files were opened.
- Screens were drawn by a small terminal emulator of my own (cursor moves, erase, scroll; no colour), as `pyte` is not installed.
- The shell process group was ended (SIGTERM, then SIGKILL) after each session; nothing was left running.
- Interactive default permission mode: a new session started in "auto mode" here (from the machine's own
  configuration, not the repo's), and was switched to "manual mode" with Shift+Tab (`\x1b[Z`) before the cases.
  An agent in auto mode shows no permission prompt at all.
- Every line also carries bookkeeping keys (`sessionId`, `cwd`, `version`, `gitBranch`, `slug`, `entrypoint`,
  `userType`, `timestamp`, ...). They are not listed below unless they matter.

### What could not be produced (said plainly)

- **A TeamAI wake** (`origin.kind: channel`, `queued_command` starting `<channel `): needs the channel MCP server, which
  `--strict-mcp-config` keeps off. Not recorded; the brief's description stands, unverified here.
- **An owner typing while busy that arrives as `queued_command` with a `<channel ` prompt**: same reason.
- **Several megabytes, `isSidechain: true` lines, a sub-agent**: not run (cost). Every line seen had `isSidechain: false`.
- **A permission prompt for a queued message**, a `Yes` answer with edits ("tab to amend"), a plan-mode exit: not run.
- **The session status while the CLI is still starting** (before the first prompt): not read.
- Rewind: done through Esc Esc, "Restore conversation". The rewound-to prompt's text came back in the input box,
  so the message sent after it was that text plus mine (a new typed prompt either way).

## Line types seen (top-level `type`)

Carry the conversation: `user`, `assistant`, `attachment`, `system`.
Bookkeeping, ignore: `queue-operation`, `mode`, `permission-mode`, `session-owner`, `atis-latch`,
`api-request-route`, `api-request-shape`, `api-request-blob`, `api-request`, `data-flow-records`, `file-history-snapshot`,
`last-prompt`, `ai-title`, `tools-used`, `cost-state`, `derived-from`, `call-started`, `declined-call`.
Bookkeeping lines have **no `uuid` and no `parentUuid`**, so they never take part in the parent chain.
`attachment` lines (`attachment.type`): `environment`, `model`, `deferred_tools_delta`, `agent_listing_delta`,
`mcp_instructions_delta`, `skill_listing`, `plan_mode_exit`, `total_tokens_reminder`, `session_context`, `date`,
`credential_org`, `remote_session_change`, `prompt_snapshot`, and `queued_command`. **Only `queued_command` matters.**

## Common fields

`user` and `assistant`: `uuid`, `parentUuid` (string or null), `timestamp` (ISO string, `...Z`), `isSidechain`,
`sessionId`, `message{role, content}`. `assistant` also `requestId` and `message{id, model, stop_reason, usage}`.
`user` lines of a turn carry `promptId` (shared by the prompt and the tool results it caused).

- **One content block per `assistant` line.** One API message with thinking + text + two tool uses is four `assistant`
  lines with the same `requestId` and `message.id`, each with its own `uuid` and a `parentUuid` pointing to the line before.
- Thinking block: `{"type":"thinking","thinking":"","signature":...}`: the text is empty.
- Tool use: `{"type":"tool_use","id","name","input":{...},"caller":{...}}`.
- Tool result is a **`user` line** with `message.content` a list of `{"type":"tool_result","tool_use_id","content": str,"is_error"?: bool}`
  (`content` was always a string here), and the top-level keys `toolUseResult` (a dict, or a string for errors),
  `sourceToolAssistantUUID` (the `uuid` of the assistant line holding the `tool_use`, i.e. what `parentUuid` is too).
- The owner's typed text: `user`, `message.content` a **string**, `origin: {"kind":"human"}`, `promptSource: "typed"`,
  `turnOrigin: "human"`. No `isMeta` key.
- Tool results and the interrupt notes have **no `origin`** and `content` is a list.

## Case by case

U = `uuid`, P = `parentUuid`. "Chain" means P points to the line right before in file order, ignoring bookkeeping lines.
Between a prompt and the first assistant line, about a dozen `attachment` lines (`environment`, `model`, ..., `prompt_snapshot`)
are chained in: **the assistant line's P is the last attachment, not the prompt.** Likewise after a tool result a
`prompt_snapshot` and `total_tokens_reminder` attachment come before the next assistant line. Walk up through them.

| Case | Records written | Where the next `parentUuid` points |
|---|---|---|
| Typed prompt | `user`, string, `origin.human`, `promptSource: typed` | P = the previous turn's `system turn_duration` line (or the very last line of the previous turn); null for the first prompt of the session |
| Finished turn | `system`, `subtype: turn_duration`, `durationMs`, `messageCount`, `isMeta: false` | P = the last assistant line. The next prompt's P = this line |
| Question tool answered | `assistant` `tool_use` name `AskUserQuestion`, `input.questions[{question, header, multiSelect, options[{label, description}]}]`. Then a `user` tool_result: `content` string `Your questions have been answered: ...`, `toolUseResult{questions, answers{<question text>: <label>}, annotations}`, no `is_error` | result P = the tool_use line. Answer is `toolUseResult.answers`, keyed by the question text |
| Question cancelled (Esc) | tool_result with `is_error: true`, `content` "The user doesn't want to proceed with this tool use...", `toolUseResult: "User rejected tool use"`, `toolDenialKind: "user-rejected"`; then a `user` line `[Request interrupted by user for tool use]` | result P = the tool_use; interrupt line P = the result |
| Permission refused ("No") | `declined-call` bookkeeping line (no uuid) with `call{id, name, input}`; tool_result `is_error: true`, same text, `toolUseResult: "User rejected tool use"`, **`toolDenialKind: "user-rejected"`, `toolDenialBeforeRun: true`, `toolDenialByPerson: true`**; then `user` `[Request interrupted by user for tool use]`. **The agent then stops: no more assistant lines, no `turn_duration`.** | result P = tool_use; interrupt note P = result; the next prompt's P = the interrupt note |
| Permission allowed ("Yes") | `call-started` bookkeeping line (`toolUseId`, `name`, `input`), then tool_result (`is_error` absent or false), `toolUseResult{stdout, stderr, interrupted, isImage, noOutputExpected}`, `permissionDecision{decision: "accept", ...}` | result P = tool_use |
| A command that fails | tool_result `is_error: true`, `content` `Exit code 1\n<stderr>`, `toolUseResult` a **string** `Error: Exit code 1...`; NO `toolDenial*` keys; the agent carries on | result P = tool_use |
| Two tool uses in one message, both needing a permission (rec 2) | `assistant` tool_use A, `assistant` tool_use B (**P = the tool_use A line**), result A (P = tool_use A), result B (P = tool_use B). Both results arrive after both uses | next line after (attachment, then assistant) P = **result B**; result A is a dead-end side line. This is the shape of Task 3's `test_two_tools_in_one_message_are_not_a_rewind` |
| Two tool uses in one message, both auto-allowed (rec 1) | `tool_use A`, result A, **`tool_use B` with P = result A**, result B. A plain chain | all P = the line before. Same `requestId` on both uses |
| A message sent while busy, absorbed mid-turn (a tool was running) | `queue-operation` `enqueue` (`content` = the text), then `queue-operation` `remove` (`reason: absorbed_mid_turn`, `commandUuid`, `deliveryId`), and an **`attachment`** `queued_command`: `{prompt, source_uuid, delivery_id, commandMode: "prompt", origin:{kind:"human"}, timestamp, humanTurn: true}` with a `uuid`. **No `user` line is ever written for it** (searched the whole file) | attachment P = the last tool_result line; the next line (an attachment, then the assistant reply) P = this attachment. `source_uuid`/`delivery_id` are not the attachment's own `uuid` |
| A message sent while busy, NOT absorbed (the turn was plain text with no tool in it) | `queue-operation` `enqueue`, then `queue-operation` `dequeue` (no reason). **No attachment.** After the turn's `turn_duration`, a **`user` line**, string, `origin.human`, **`promptSource: "queued"`** | user P = the `turn_duration` line, like any new prompt. So a queued message appears exactly once: either as the attachment or as the `user` line, never both |
| Interrupt while a tool runs (Esc) | the same records as a refusal, **except**: no `declined-call` line, and the tool_result has `toolDenialKind: "user-rejected"` but **no `toolDenialBeforeRun` and no `toolDenialByPerson`**. Then `user` `[Request interrupted by user for tool use]` | as a refusal. **A refusal and an interrupt of a running tool look alike in the text; tell them apart by `toolDenialByPerson`** |
| Interrupt while text streams (Esc) | the text so far is an `assistant` text line; then `user`, content `[{"type":"text","text":"[Request interrupted by user]"}]` (no `for tool use`), `rowSource: "harness"`; no `turn_duration` | note P = the last assistant text line |
| Esc before any reply (thinking) | **nothing for the interrupt.** The prompt line stays in the file; the screen puts the text back in the input. A retyped prompt is a new `user` line whose P = **the same P as the abandoned one** (rec 3, three times), or **null when the abandoned one was the first prompt of the session** (rec 2: two prompts with P null) | see "Rewind rule" below |
| Rewind (Esc Esc, "Restore conversation") | Nothing written at rewind time (a `file-history-snapshot` bookkeeping line). The old branch stays in the file. The next typed prompt is a normal `user` line | **new prompt P = the P of the prompt that was rewound to** (the line before it, a `turn_duration`), so it is a sibling branch. Walking up from it reaches the old prompts before the rewound-to one, never those after |
| Compaction (`/compact`) | `system` `compact_boundary` (`content: "Conversation compacted"`, `compactMetadata{trigger, preTokens, postTokens, ..., preservedSegment{headUuid, anchorUuid, tailUuid}}`) with **P null and `logicalParentUuid`** = the last line of the old turn. Then `user` `isCompactSummary: true` (P = the boundary), `user` `isMeta: true` `<local-command-caveat>...`, `user` string `<command-name>/compact</command-name>...`, `user` string `<local-command-stdout>...Compacted...`, then more attachments | the summary's P = the boundary; the next prompt's chain reaches the boundary, whose `logicalParentUuid` leads to the earlier prompts. Not a rewind |
| Backgrounded command (a `sleep` ran past the limit) | tool_result `content` "Command was moved to the background (ID: ...)", `is_error: false`, `toolUseResult{..., backgroundTaskId, backgroundOutputPath, ...}`. Later a `user` line string `<task-notification>...`, `origin{kind: "task-notification", producer: "session-task"}`, `promptSource: "system"` | the notification's P = the last `turn_duration`; the agent answers it, so an assistant reply follows |

## Where reality differs from Task 3's table (and what to do)

1. **A refusal and an interrupt of a running tool share their text.** Both tool_results say "The user doesn't want to
   proceed" with `toolUseResult: "User rejected tool use"`, and both are followed by `[Request interrupted by user for tool use]`.
   Distinguish with `toolDenialByPerson`/`toolDenialBeforeRun` (set only for a refused prompt). The table says refused permission -> `refused` and the
   interrupt note -> `note` "Interrupted" with running steps `failed`: the `[Request interrupted by user for tool use]` line follows **both**. For a refusal the
   step is already settled (`refused`) when that line arrives, so "running steps become failed" does nothing, but a note "Interrupted" is also
   written, which would read oddly after a refusal. Suggest: skip the "for tool use" note when it directly follows a `refused` result, and treat a `toolDenialKind: user-rejected` result without `toolDenialByPerson` as `failed` (an interrupt).
   `[Request interrupted by user]` (streaming) has no tool result before it.
2. **`queued_command` has no matching `user` line** when absorbed mid-turn, but a not absorbed queued message IS a `user` line
   (`promptSource: "queued"`, no attachment). The table's "`queued_command` from the owner -> `owner`, once" is right; a typed `user` line is too. They do not both occur.
   Dedup on the text is not needed, but harmless. `origin.kind` of the attachment is a dict `{"kind":"human"}`; the wake's was described as `channel`.
3. **Slash commands are `user` lines the table does not cover.** `<command-name>/compact</command-name>...` and `<local-command-stdout>...` are strings
   with **no `isMeta` and no `origin`**: they would pass "typed text -> owner". Skip a `user` string starting `<command-name>`,
   `<local-command-stdout>` or `<local-command-caveat>` (the caveat does have `isMeta: true`).
   Likewise `<task-notification>` is a `user` string with `origin.kind: "task-notification"` (no `isMeta`): `origin.kind` must be `human` or absent to count as the owner's text.
4. **Parallel tool calls come in two shapes** (see the table): results after both uses (B's P = use A), or a plain chain (B's P = result A). Neither is a rewind.
5. **Rewind rule check (Task 3 Step 3).** The recorded rewind matches the planned rule: the new prompt's ancestors reach the prompt before the rewound-to one; later prompts are not ancestors; drop from the first later one. Two more cases:
   - Esc before a reply leaves the abandoned prompt in the file, with no marker. The retyped prompt has the **same P**; the rule drops the abandoned one (right).
   - When the abandoned prompt was the **first prompt of the session**, the retyped one has **P null** and no `logicalParentUuid`. The walk reaches nothing, so the planned rule ("unknown id: drop nothing") would keep the abandoned prompt. Suggest: a prompt line with P null while earlier prompts are shown (and no `compact_boundary` involved) means the shown list restarts: drop from the first shown entry.
6. **Interrupt note "Interrupted"** also covers the "Esc during a question" case (a cancelled question has `is_error` and ends with the "for tool use" note). The `question` entry's `answer` stays `""`.
7. **`system` `compact_boundary` has `parentUuid: null` and `logicalParentUuid`**, as the brief says; the summary line's P is the boundary. The `<command-name>` lines after it are in the chain, so the ancestors of a prompt after compaction include those `user` lines (not prompts to show).
8. **A step's state is only known from the result**: `tool_use` has no status. A tool_use with no result and then an interruption line: failed. A tool_use backgrounded is "done" at its "moved to the background" result.
9. **Records can be written out of order in the file** (a `call-started` or `queue-operation` line appears a few lines before the assistant line it concerns). Order by file position for display, and by `parentUuid` only for the rewind rule.

## Session status file

`~/.claude/sessions/<pid>.json`, fields among others `pid`, `sessionId`, `status`, `statusUpdatedAt`, `waitingFor`, `kind`, `entrypoint`, `version`:

| Moment | `status` | `waitingFor` |
|---|---|---|
| Idle at the prompt | `idle` | absent / null |
| Thinking, a tool running, text streaming, a message queued | `busy` | absent / null |
| Permission prompt up | `waiting` | `permission prompt` |
| Question menu up (AskUserQuestion) | `waiting` | `input needed` |

(The rewind menu and the folder-trust prompt were not checked.)

## Screens, for Task 9 (made-up text; the emulator's own drawing, 110 columns)

Where the menu sits: the block starts after a full-width rule (`─` x110), above it are the prompt and the step line.
A permission prompt has two boxes (`╌` x110 rules) around the command; the question menu has none, and its choices have a second indented line (description).
The first choice is marked `❯`, written `❯ 1. Yes` (permission) or `  ❯ 1. Apple` (question). The permission prompt's title (`Bash command`, then a one-line description) comes right under the full-width rule.

A permission prompt (Bash tool):

```
❯ Run the shell command: echo first > first.txt  (use the Bash tool, nothing else)

● Bash(echo first > first.txt)
  ⎿  Waiting…

──────────────────────────────────────────────────────────────────────────────────────────────────────────────
 Bash command
 Write "first" into first.txt in the working directory

╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 echo first > first.txt
╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌

 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and always allow access to
      /home/user/project from this project
   3. Yes, and switch to auto mode · auto mode handles these prompts for you
   4. No

 tab to amend · ctrl+x r to report unwanted prompt · esc to cancel
```

A question prompt (AskUserQuestion):

```
❯ Use the AskUserQuestion tool to ask which fruit I like: apple or pear. Then reply with one short sentence.

──────────────────────────────────────────────────────────────────────────────────────────────────────────────
  Ask · Fruit

  Which fruit do you like: apple or pear?
  ❯ 1. Apple
       The apple.
    2. Pear
       The pear.
    3. Type something else

  ↑/↓ to navigate · enter to select · esc to cancel
```

Under both, nothing else is drawn: the menu is the last thing on the screen (the input box and the mode line are replaced while it is up).

## OpenCode and Codex

- OpenCode: nothing recorded here; the brief's `/openapi.json` reading of 2.3.0 stands (Task 7 reads it).
- Codex: the owner ran `scripts/spike-codex-history.py THREAD_ID` (it starts no turn and prints no text) on 2026-12-19,
  Codex 0.169.0, a thread of 67 turns that had run commands. **`thread/resume` answers the whole history** in
  `thread.turns[*].items[*]`, tool calls and their output included. Every item has `type`, `id`, `startedAtMs` and
  `completedAtMs`; each type had the same fields on every one of its items:

  | `type` | Items | Other fields |
  |---|---|---|
  | `userMessage` | 90 | `clientId`, `content` |
  | `agentMessage` | 131 | `text`, `phase`, `questions`, `moderation`, `delivery`, `memoryCitation` |
  | `commandExecution` | 53 | `command` (a string in all), `cwd`, `status`, `commandActions`, `aggregatedOutput` (a string in 50), `exitCode`, `durationMs`, `source`, `processId`, `pluginId`, `scriptPath` |
  | `mcpToolCall` | 248 | `server`, `tool`, `status`, `arguments`, `result`, `error`, `readOnlyHint`, `appContext`, `mcpAppUi`, `pluginId`, `durationMs` |
  | `webSearch` | 30 | `query`, `action`, `results` |
  | `reasoning` | 88 | `summary`, `content` |
  | `sleep` | 6 | `durationMs` |

  Not recorded: the values' inner shapes, the fields of a turn, whether an item's `id` here equals its `id` in the live
  notifications, what a rollback or a compaction leaves in the history, and `fileChange` items (the thread had none).
- Codex, a question with choices (read from the same thread on 2026-12-20): an `agentMessage` with `delivery` `async` and
  `questions[{title, options[string]}]`; its `text` held the title and every option too. The turn does not wait for the
  answer: it ended 3 s later. Nothing in the question's item, its turn or the thread has a field for the answer.
