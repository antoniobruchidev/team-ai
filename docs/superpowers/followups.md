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
