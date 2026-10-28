# Follow-ups

Open items found after a stage merged, not yet planned. Move an item into a plan when one takes it.

## Phone

- **Layout when the phone is upright** (2026-10-27, eyeball #24): the side panels cover most
  of the screen, leaving about half as canvas, and the minimap covers most of that.
- **Export through the phone's share menu** (`navigator.share` with the file) instead of a
  download.

## Workflows

- **Rename from the UI.** Delete is in the workflow menus; renaming still means editing the
  file.

## Operator terminal pane

- **`server:harness - no MCP server configured with that name` at startup** (2026-10-26, when
  running as harness-operator). Cosmetic: wakes still arrive (the run-end wake and the
  approval page both reached the operator in the walk-through). Probable cause: a startup
  race, since the harness-operator cannot write `__pycache__` into the repo and its MCP
  server compiles from source on every start. Not verified.

## Node library

- **Sandbox, next stage.** Library and Python code, and package install steps, run as the
  backend's user. Library code already goes through one execution path (`run_python`) for the
  sandbox to wrap.
- **Prompt-injection detection node.** Until it exists, every write call waiting for the owner
  is the filter.
- **A trust switch per workflow** (or per node) to skip the write approval for a node the owner
  trusts.
