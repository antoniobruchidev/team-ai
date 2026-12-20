# The conversation on the phone: design

Date: 2026-12-19. Status: for the owner's approval.

## Why

The phone app shows an Operator's live terminal. A terminal session has one width, and the agent breaks its lines for that width, so every window that shows it gets the same lines. When the owner widens the pane on the laptop, the phone has to shrink its text to fit. The owner wants each screen to keep its own size: "the phone keeps its size, the laptop its own, localhost its own".

The phone can do that only if it gets the conversation as text and wraps it itself. The owner has asked for this transcript many times.

## What the owner decided

- The phone shows **the conversation, with tool calls collapsed to one line**.
- **Tool calls in a row share one line** (variant A of the mockup, Eyeball #565). A tap lists them.
- They accepted the rest of the mockup with "nothing missing":
  - The conversation opens first. A `Terminal` button switches to the live terminal, and `Conversation` switches back.
  - The owner's own messages, typed or spoken, are bubbles on the right.
  - Run results and other TeamAI messages to the Operator are small grey lines.
  - The agent's private thinking isn't shown.
  - A line with a failed step says so in red without being opened.
  - The agent's questions are buttons at the bottom, with the question above them.
  - Super's pane works the same way.

## Goals

1. Text on the phone stays at a normal reading size and wraps to the phone, whatever size any other window has.
2. A finished message or step shows on the phone within about 2 seconds while the pane is open.
3. The owner can scroll back through the whole conversation of the current session, including the part from before a Stop and a Start that resumed it.
4. It works for Claude Code, OpenCode and Codex Operators, and for Super.
5. Everything the phone does today still works: recording and sending, menu buttons, the waiting card, starting and stopping.

## Non-goals

- Changing the desktop or the phone's web page. They keep the live terminal, and two terminals open at once still share one width.
- Showing the conversation on the TV. The entries below should be usable for it later.
- Text appearing word by word. Claude Code writes a piece of text to its file when that piece is complete, so it appears in whole pieces.
- Typing on the phone, searching, exporting, or older sessions than the current one.
- The steps of a subagent. Its call is one step, like any other tool call.

## Anti-goals (a failure even if it works)

- Opening the Operator's home folder to the backend. It stays closed.
- Letting anyone read a conversation who may not watch that session's terminal.
- Writing conversation text to the backend's database, disk or logs. It is held in memory only.
- Menu buttons on the phone with no sign of what they answer.
- A changed file format in a new agent version leaving a blank or frozen pane. The terminal must stay reachable.

## How it works

### What the phone gets

The backend turns every agent's records into the same list of entries, in order. Each has an id that stays the same when the entry is sent again or updated.

| Entry | Holds |
|---|---|
| `owner` | the text of a message from the owner |
| `event` | one line about something TeamAI told the agent |
| `say` | the agent's text, as markdown |
| `step` | one tool call: a short title, its state (running, done, failed) |
| `question` | a question the agent asked through its question tool, and the owner's answer once given |
| `note` | one line such as "Conversation summarised" or "Interrupted" |

- **A step's details** (its input and output) are fetched only when the owner opens that step. *My call:* input and output are each cut at 4 KB, with a line saying so; the terminal has the rest.
- **Step titles** are plain words made from the tool and its main argument, without calling a model: "Read config.py", "Ran: npm test", "Started a run". An unknown tool shows its name.
- **Owner or event.** Text typed or dictated into the session is `owner`. *My call:* a message the owner sent through Telegram is `owner` too. Every other wake (run results, waits, tickets, guards, messages from Super) is an `event`.
- **Left out:** thinking, system reminders, skill texts, hook output, and the summary Claude Code writes when it compacts. A compaction leaves a `note`, and what came before it stays readable.
- **Answered questions stay readable.** *My call:* a question the agent asked stays in the conversation with the answer under it, not folded into a step. A permission the owner refused shows on its step as "refused", in red. One they allowed leaves no extra line; the step simply runs.
- **A question Codex asks** (seen 2026-12-20) is a message with choices that its turn doesn't wait for, and no menu is on its screen. The owner expected buttons: the `say` entry carries `ask` (`{title, options}`, one question only), the phone shows a button per choice until the owner writes something, and a tap sends the choice as the owner's message.
- **Going back in a conversation.** *My call:* when the owner rewinds a Claude Code session, the phone shows only the part the agent still has. The feed therefore needs a way to say "start over from here".
- **A message sent while the agent is busy** is recorded by Claude Code first as queued and later as delivered. It must show once.

### Where it comes from

- **Claude Code Operators.** The harness MCP server already runs inside the session as the Operator's user, knows the session's id, and holds the channel socket to the backend. It follows the session's conversation file, makes the entries there, and sends them over that socket. Raw file lines never leave the Operator's side. After the socket reconnects it sends the conversation again. A backend restart stops every Operator, so the next Start resumes the session and reads its file from the beginning.
- **Super.** It runs as the owner's user, so the backend follows its file itself, with the same parser.
- **OpenCode and Codex Operators.** Their adapters already talk to the agent's own server for replies and status. Today they read only the final reply text; reading tool calls and earlier messages is new work. They make the same entries, and read the earlier ones when a session is resumed.
  - Codex may not give back old tool calls when it resumes a session. The plan tests this for both agents before anything is built on it. If one can't, goal 3 can't be met in full for that agent, and that comes back to the owner before it is built another way.
- **A new session.** When the session id changes (a fresh Start, or `/clear`), the list starts again empty.
- **What an Operator sends is untrusted.** It can only fill its own workflow's conversation, as it can already draw anything in its terminal. The backend checks each entry's kind and size and drops what doesn't fit.
- **Memory.** *My call:* the backend holds up to 16 MB per session. Past that, the oldest step details go first, then the oldest entries, and the top of the list then says that earlier messages are no longer shown.

### Who may read it

The same rules as the terminal it replaces, checked by the same code:

- An Operator's conversation: the owner, on an approved device. Operator, box and TV tokens are refused.
- Super's conversation: the owner, on this machine or on a device whose shell unlock holds. When the unlock lapses, the feed closes and the pane offers `Unlock to watch`, as today. Watching doesn't keep the unlock alive. Opening a step follows the same rule, so it needs a check that doesn't refresh the unlock, unlike today's HTTP checks.

### The phone app

- **The feed.** The phone gets the newest part first, then new and changed entries as they happen. Older ones load as the owner scrolls up.
- **Steps.** Steps with no other entry between them share one line: a count, then short titles, and how many failed, in red. A tap lists them. *My call:* a tap on a listed step opens its input and output; the mockup didn't show this, but I told the owner it could work this way.
- **Agent text** uses the app's existing markdown view, so nothing in it loads from the network or can be tapped, and it can be selected and copied.
- **Scrolling.** The view follows new entries while it is at the bottom. If the owner has scrolled up, it stays put and shows a button to jump to the latest.
- **The state line** under the last entry says "Working…" while the agent is busy and "Waiting for you" while a menu is up.
- **Menus.** The conversation records don't reliably hold a menu that is on screen, so the phone keeps reading menus from the live terminal. The terminal therefore stays connected, unseen, behind the conversation. Above the buttons, the phone shows the question as text: the lines of the menu's own block on the screen. If it can't find them, it says "Open the terminal to see the question", with the `Terminal` button beside it.
- **A prompt the phone can't read.** The menu reader knows only numbered menus. *My call:* if the agent isn't idle and its screen hasn't changed for 10 seconds, the state line says "May be waiting for you", with the `Terminal` button beside it. A working agent's screen changes every second or so, so a still one means it is waiting or stuck. The plan checks that against each agent's screen.
- **Terminal and Conversation.** The button sits in the pane. *My call:* the choice lasts until the app closes, separately for the Operator and Super, and the conversation is the default each time.
- **When the conversation isn't available** (an older TeamAI, a format the parser doesn't know), the pane shows the terminal, with one line saying why.
- **A session with no messages yet** shows "No messages yet". Menus at startup still show as buttons.
- The waiting card and strip, recording and sending, and Start and Stop stay as they are.

### When Claude Code changes its file

The format isn't documented and changes between versions. The parser skips kinds it doesn't know and never fails on one odd line. *My call:* when two finished turns in a row give no agent text and no step, or the reply TeamAI already receives at the end of a turn is missing from the entries, the session reports the conversation as unavailable and the pane falls back to the terminal. Super's replies are checked the same way: its Stop hook reports each one, and TeamAI only compares it (owner, 2026-12-20).

## Constraints

- Tests run through `scripts/test.sh` and `scripts/test-mobile.sh` only.
- Parser tests use made-up conversations in the recorded shape. The repo is public: no real conversation, host or path goes into a fixture.
- mobile/ is PolyForm Noncommercial 1.0.0; the rest is AGPL. The parser and the feed are backend code.
- The guide, CHANGELOG and FILETREE are updated in the same commits. The owner checks what it looks like through Eyeball tasks.
- It needs a new phone build.

## Left to the builder

- The route names, the shape of the messages, and page sizes.
- How the file is followed (poll or watch), within the 2-second goal.
- The exact wording of step titles and of `event` lines.
- How a wake, a Telegram message and typed text are told apart in each agent's records. The plan starts by recording a short real session of each agent and reading what it holds.
- The visual details beyond the mockup (Eyeball #565).
