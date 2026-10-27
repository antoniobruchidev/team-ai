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
