# Follow-ups

Open items found after a stage merged, not yet planned. Move an item into a plan when one takes it.

## Top bar

- **Workflow picker for live workflows** (asked 2026-10-27). A picker in the top bar
  (`frontend/src/components/TopBar.tsx`) listing the workflows that have an operator running
  or a run in progress, so the owner can jump between them (on the phone too) without editing
  `?workflow=` by hand. Today `GET /workflows` (`backend/app/api/workflows.py`) lists every
  workflow without that state, so the list needs it added, or a separate endpoint, and the
  picker should update live as operators start and stop and runs begin and end.

## Operator terminal pane

- **Mouse selection does not copy text** (found 2026-10-26, Stage 2b walk-through). Dragging
  over the operator's output in the canvas terminal (`frontend/src/components/TerminalPane.tsx`,
  xterm.js) selects nothing, while the same gesture works in eyeball's terminal. Likely cause:
  Claude Code turns on terminal mouse tracking (its scrolling and "Jump to bottom" use it), and
  xterm.js then forwards mouse events to the app instead of selecting. Shift+drag does not help:
  with Shift held, cut and copy stay disabled. Candidate fixes: add a
  "Copy transcript" action that copies the scrollback via `term.selectAll()` + `getSelection()`
  or the buffer API, and copy-on-select with `navigator.clipboard` (needs a secure context:
  works on localhost and behind `tailscale serve`, not on a plain-http LAN address).
  Not blocking.

- **`server:harness - no MCP server configured with that name` at startup** (2026-10-26, when
  running as harness-operator). Cosmetic: wakes still arrive (the run-end wake and the
  approval page both reached the operator in the walk-through). Probable cause: a startup
  race, since the harness-operator cannot write `__pycache__` into the repo and its MCP
  server compiles from source on every start. Not verified.

## Stage 2b known later items

- `on_paired` pages inline on the Telegram poller.
- Relay uses the snapshot `input_type`.
- A tripped Guard emits no `node_finished`.
- Operator status stays frozen at the last MCP report if the MCP server dies.
- The remote token shows in the uvicorn access log for `/login?token=`.
