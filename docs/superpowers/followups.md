# Follow-ups

Open items found after a stage merged, not yet planned. Move an item into a plan when one takes it.

## Phone

- **Layout when the phone is upright** (2026-10-27, eyeball #24): the side panels cover most
  of the screen, leaving about half as canvas, and the minimap covers most of that.
- **Export through the phone's share menu** (`navigator.share` with the file) instead of a
  download.

## Workflows

- **Rename and delete from the UI.** `DELETE /workflows/{slug}` exists (it removes only the
  user's copy, so an example comes back) but nothing calls it.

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
