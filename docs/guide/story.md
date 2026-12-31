# Why TeamAI exists

TeamAI is a ComfyUI-style canvas for agentic workflows. This page explains why it was started and what went wrong while it was built.

## The why

Language models explain less and less of what they do. Hand one a long, complex task and you mostly get the result, with very little about the intermediate steps that led there.

One example pushed Antonio to start TeamAI. While making the motion mark for Time SXave's logo sting, he asked Claude to put a trapdoor under the "l" of "Time Slave". Claude put the trapdoor in the centre instead, so the text-to-video model had to drop the "S" as well. Had he seen that intermediate step, he could have caught it before paying for the video model's call.

Hence TeamAI: a workflow is a graph on a canvas, and every intermediate step is a node you can see. You can check a step, change it or stop the run before the expensive call goes out. Calls that write to the outside world wait for your approval on every run.

## What went wrong along the way

Work began on 2026-10-25. These are the problems the history records, what caused each one, and what changed because of it.

### An uncapped test suite crashed the machine

- **What broke:** running the test suite without limits brought the development machine down.
- **Why:** nothing bounded the suite's memory or the number of workers.
- **What changed:** tests run only through `scripts/test.sh` and `scripts/test-web.sh`, which cap memory at 3 GB and workers at 4, and every plan repeats the rule. The first cap used `ulimit -v`, which broke the frontend suite in cloud sessions because Node's WebAssembly memory reservations failed under it. Where `systemd-run` is missing, the script now caps the V8 heaps instead.

### The Operator could become the owner

- **What broke:** the Operator is a resident Claude Code session that owns a workflow's graph. In the first stage it ran as the owner's OS user, and that setup has since been removed. A session that deliberately read the owner token past its deny rules would have become the owner, with full access to every workflow and secret. The Operator's own token file also started out inside the repo folder.
- **Why:** deny rules in a session's settings depend on the session behaving. Nothing at the OS level stopped it.
- **What changed:** enforcement now comes in layers:
  - **Monitor mode.** In `monitor` the API refuses every write the Operator attempts. The mode is stored in the backend's database, not in the workflow file, so rewriting the workflow cannot flip it, and only the owner can change it.
  - **Session permissions.** Each mode gets its own deny rules.
  - **Its own OS user.** From the second stage the Operator runs as its own OS user, `harness-operator`, which cannot read the owner's token, workflows or secrets.
  - **Tokens outside the repo.** The Operator's token moved out of the repo.
  
  Features that hold credentials were then gated on that last layer: while the Operator could still run as the owner, the GitHub dialog refused a token and Send was refused. Those guards were removed once the Operator always ran as its own user.
- **Knock-on fixes:** the separate user broke things that had worked:
  - **Resuming a conversation.** A session could not be resumed across OS users, so the backend now refuses to resume one that belongs to another user.
  - **The MCP server.** Claude Code ignores `cwd` in `mcp.json`, so the server could not find the backend until it was given `PYTHONPATH`.
  - **The Operator's own git repos.** They were first created group-writable, against the design, and are now created read-only for the group. Cloning them failed until the owner's new group membership was active, and a `file://` URL fixed that.
- **Still open:** code the Operator writes and the owner approves now runs in a sandbox, but the sandbox shares the kernel with the backend. The advice stays: use `monitor` while away.

### Copying from the terminal pane

- **What broke:** text dragged over in the Operator's terminal pane would not copy. Once copying worked, `Copy all` from a popped-out pane pasted lines broken at a fixed width.
- **Why:** the blue highlight was Claude Code's own selection, which it hands over with the OSC 52 escape sequence, and the terminal widget ignored it. The scrollback had been drawn for the session's terminal size, but a new viewer replayed it at its own width.
- **What changed:** the pane now puts OSC 52 writes on the clipboard. The terminal socket sends the drawing size before the scrollback, and the pane replays the scrollback at that size before fitting it to its window. Both were found by a human checking the UI by eye. That check is required for every UI change, because tests alone did not catch either problem.

### Phone and voice

Talking to the Operator from the phone took a series of fixes, some of them found in live use:

- **The microphone on iOS:** iOS refused to record unless the microphone was requested inside the tap itself; once the request moved into the tap, recording worked. The recorder also releases the microphone whenever the browser ends a recording on its own.
- **Lost Enter:** the transcribed words are typed into the Operator's session. Claude Code could read an Enter that arrived in the same chunk as a paste as part of the paste, so the message was never sent. The paste and the Enter now go as two separate writes.
- **The desktop layout on the phone:** a switch to the canvas left the phone stuck in the desktop layout. The phone now always gets the phone view. The workflow list was also hidden behind the terminal pane until the phone header got its own layer.
- **Replies in Italian:** voice messages are often in Italian, and the Operator answered in kind. Its system prompt and skill now say to always answer in English.
- **Still open:** the layout when the phone is held upright, and the desktop dialogs (human input, write approvals) that do not appear on the phone.

### GitHub and pull requests

- **Self-approval:** on 2026-10-28 `main` was protected: no direct pushes, and a pull request needs an approval. A one-owner repo cannot approve its own pull requests, so the Claude sessions that build tickets had to open their pull requests as Claude's GitHub app, not as the owner. At first the session only offered a "Create PR" link, which would have made the owner the author; a fix made the session run `gh pr create` itself, authenticated as the app.
- **`gh pr create` blocked in cloud sessions:** cloud sessions on claude.ai/code reach GitHub through a proxy that blocks GraphQL, and `gh pr create` uses GraphQL. The cloud build route therefore opens its pull request through the REST API (`gh api repos/<owner>/<repo>/pulls`), and the Routine prompt says so.
- **The third build route, removed:** for a while `Start build` could also run in a GitHub Codespace. Its tool rules, copied from the Actions workflow, still allowed `gh pr create` while the prompt asked for `gh api`. The route needed a Claude token saved in TeamAI, so it was removed after 0.4.0.

### A typo in a workflow's name

- **What broke:** a workflow was created as `combo-fees-italy` instead of `condo-fees-italy`. A name could not be changed, and deleting and recreating the workflow would have lost its runs, memory and Operator conversation, all keyed on the name.
- **What changed:** `Rename…` in both workflow menus moves everything keyed on the old name in one call: database rows, tickets, library credit and the phone's replies. It is refused while anything is live.
- **What went wrong after the merge:** the menu item did not show up. The backend serves a built copy of the frontend, and nothing rebuilt it after the pull. The fix was to run the frontend build after every pull that changes the frontend. The setup page's Production section shows how.

## What's next

From the follow-ups list:

- **A prompt-injection detection node.** Until it exists, the owner's approval of each write is the filter.
- **An installer that does the Operator setup**, so the Operator's OS user is created by the install rather than by a manual script.
- **More node kinds and providers:** classify, rank and evaluate nodes, a native OpenAI provider and a local GPU provider.
- **The phone:** the upright layout and exporting through the phone's share menu.
