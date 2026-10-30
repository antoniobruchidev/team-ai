# Workflow rename: fix a workflow's name in place

## Intent

A workflow's name is fixed when it is created, and its slug (the file name, the `?workflow=` in
the address, the key for everything the backend keeps about it) is made from that name. A typo
stays forever: the owner created `combo-fees-italy` meaning `condo-fees-italy`. Deleting and
creating it again loses the runs, the memory, the Operator's conversation and everything else
keyed on the slug. The owner wants to correct the name from the UI and keep all of it.

## Goals

- `Rename…` in both workflow menus, next to `Delete…`: the canvas menu
  (`frontend/src/components/CanvasMenu.tsx`) and the top-bar picker
  (`frontend/src/components/WorkflowPicker.tsx`).
- It asks for the new name and moves the workflow to the slug made from it, with everything
  keyed on the old slug, in one backend call. The canvas then reloads at the new address.
- The next `Start` of the Operator resumes the same conversation under the new name.

## Non-goals

- No rename of the Operator's own repos (`/var/lib/harness/repos/...`). A repo is named per
  project, not per workflow; `condo-fees-italy` the repo stays as it is.
- No rename while anything is live (see "When it is allowed").
- No change to past runs' saved graphs (`runs.workflow_snapshot`): each one is a record of what
  ran, and keeps the old name and slug inside it.
- No redirect from the old address. An old link or bookmark gives "workflow not found".

## Anti-goals (a failure even if it works)

- Anything keyed on the old slug left behind, so it quietly vanishes from the renamed workflow
  (a run history that looks empty, an Operator that starts a new conversation, a ticket whose
  close no longer wakes the Operator).
- A half-done rename: the workflow file under one slug and the database rows under the other.
- A rename that overwrites another workflow, or a shipped example.
- The Operator being able to rename a workflow: owner only, like Delete.

## Decided by the owner

- Rename in place, keeping everything (runs, Operator conversation, ...).
- Placed next to `Delete…`; the new name gives the new slug; refused while the Operator or a
  run is live; refused for a name whose slug exists already and for the shipped examples; past
  runs' saved graphs stay as they are; the Operator's repos are not touched.

## The UI

- `Rename…` sits right after `Delete…` in both menus, in the same style. (Placement after
  Delete, rather than before, is my call.)
- It asks with `window.prompt('New name of the workflow', <current name>)`, the same way `New…`
  asks for a name (my call). Cancel, an empty answer, or the same name unchanged does nothing.
- Before asking it reads the workflow list, like `Delete…`, and refuses with a toast when the
  workflow is a shipped example or a user copy that shadows one (`source === 'example'` or
  `has_example`): "\"<name>\" is a shipped example and cannot be renamed." Renaming a copy that
  shadows an example would bring the example back under the old slug, which is confusing (my
  call).
- On success it opens the workflow at its new slug (`openWorkflow(newSlug)`, a page load).
- The phone's "heard" list (`localStorage` key `harness.heard.<slug>`,
  `frontend/src/components/phone/Replies.tsx`) is moved to the new key before the page load, so
  replies already heard do not buzz again.
- Errors are toasts, in the style of `deleteWorkflow`:
  - 409 because something is live: "Stop the operator and the run before renaming the workflow."
  - 409 because the slug is taken: "A workflow named \"<name>\" already exists."
  - anything else: "Could not rename the workflow: <message>".

## The backend

`POST /workflows/{slug}/rename` with `{"name": "<new name>"}`, owner only
(`Depends(require_owner)`, as `DELETE /workflows/{slug}`). It answers the workflow as stored
under its new slug (the shape `POST /workflows` answers).

### When it is allowed

- 404 when the workflow does not exist.
- 409 `"stop the operator and the run first"` when `operator.is_running(slug)` or the slug is in
  `run_manager.live_by_slug()`, the same check Delete makes. This keeps the in-memory structures
  keyed by slug (operator sessions, the terminal bus, live runs, voice busy) empty for this slug.
  The one that is not emptied by a stop, `ReplyService` (`backend/app/operator/replies.py`,
  `_replies` and `_causes`), is moved too (step 7).
- The check is made, and the whole rename runs, holding the Operator's per-slug start lock
  (`OperatorService._lock(slug)`), so a `Start` cannot slip in between; the check is repeated
  under the lock. A run, a voice message or a wake that starts in that window is still possible;
  the builder closes it the same way if the run manager or the voice endpoint offers a guard, and
  otherwise lists it as a residual (my call: Delete has the same window today).
- 400 when the workflow is a shipped example or a user copy that shadows one.
- 422 when the new name has no letters or digits (`slugify` gives `""`), as `create` does.
- 409 when `slugify(new name)` is another workflow's slug, user copy or shipped example
  (`WorkflowStore._exists`).
- 409 when the new slug still has rows in any table of step 2: history left by a deleted
  workflow of that name, since Delete removes only the file. Message: "a deleted workflow with
  that name left its history; pick another name". Moving onto it would merge the dead workflow's
  runs into this one, and `--resume` (newest `operator_sessions` row) could pick up its
  conversation. Refusing deletes nothing (my call).
- Same slug (only spelling or case of the name changed, e.g. `Condo fees` to `Condo Fees`): only
  the `name` field changes, through a normal save with the revision bumped. Nothing else moves.

### What moves (old slug to new slug)

1. **The workflow file**: saved as `<new>.json` with `slug` and `name` updated and the revision
   bumped; `<old>.json` is deleted after the database step below has committed.
2. **The database** (`backend/app/store/runs.py`), in one transaction, every `workflow_slug`
   column:
   - `runs`, `memory`, `workflow_settings`, `operator_sessions`, `wake_queue`,
     `telegram_messages`, `escalations`, `write_approvals`, `proposals`;
   - `telegram_state` row `last_selected`, when its value is the old slug.

   The new slug has no rows in any of them (checked above), so primary keys cannot collide.
   No other table and no other `telegram_state` key holds a workflow slug (`approved_code` and
   `code_seen` are keyed by code hash; the other `telegram_state` keys are bot settings).
3. **Tickets** (`backend/app/store/tickets.py`, files in `HARNESS_TICKETS_DIR`, outside the
   repo and owner-only, so rewriting them touches no git tree and needs no new modes): every ticket whose header has
   `workflow: <old>` gets `workflow: <new>`, and `filed_by: operator:<old>` becomes
   `operator:<new>`. Needed because the merge watcher (`backend/app/github/watch.py:150`) wakes
   the Operator of the ticket's `workflow`. Only the headers change: a ticket's body, its issue
   on GitHub and its branch name are left as written.
4. **Library versions** (`backend/app/library/store.py`): every version with
   `proposed_by: operator:<old>` gets `operator:<new>`. Needed because an Operator sees a
   version's proposal only when it proposed it (`backend/app/api/library.py:17`). Versions are
   otherwise never rewritten; this is the one exception, done with the same write-then-replace
   as the rest of the store.
5. **The Operator's work folder** (`<operator root>/<old>`, `OperatorService._work_dir`): renamed
   to `<new>` when that does not exist; otherwise left alone. It holds only files the backend
   writes again at every start (`mcp.json`, the settings file), so either way is harmless.
6. **The Operator's token file** (`<tokens_dir>/operators/<old>`): revoked
   (`tokens.revoke_operator(old)`). A stopped Operator has none; this only clears a leftover.
7. **The Operator's replies in memory** (`ReplyService._replies` and `_causes`): moved to the
   new slug, so the phone's reply list and the "heard" marks it keeps in `localStorage` survive
   the rename.

The Operator's conversation itself needs nothing: Claude Code keys its transcripts by session id
and the Operator always runs in the repo checkout (`cwd=REPO`), and the session id is in the
`operator_sessions` rows moved above. At the next start the system prompt and `mcp.json` name the
new slug, so its tools work on the renamed workflow (my call: no message to the Operator about
the rename).

### Order and failure

- Steps 1 (write the new file) and 2 are the core: if the database step fails, the new file is
  deleted and the call answers 500; nothing is renamed.
- Steps 3 to 7 follow the commit. If one fails, the rename stands, the failure is logged with the
  old and new slugs, and the answer still succeeds (my call: undoing a committed rename is
  worse). The answer then carries `warnings`, one line per failed step (e.g. "ticket 0007 still
  names combo-fees-italy"), and the UI shows them in one `window.alert` before the page load (a
  toast would not survive it), so a ticket left behind is not silent.
- The old file is deleted last.

### The workflow bus

After the rename, nothing is published on the old slug. Another tab still open on the old address
gets "workflow not found" at its next save; that is accepted.

## Docs

- `docs/guide/setup-and-run.md`, where the workflow menu and `Delete…` are described, gets a
  line for `Rename…`: what moves, that it needs the Operator stopped and no run live, and that old
  links stop working.
- `docs/superpowers/followups.md`: remove the "Rename from the UI" item under Workflows.

## Left to the builder

- The store's method shape (`WorkflowStore.rename` plus a `RunStore` method for the transaction,
  plus helpers on the ticket and library stores) and test layout, following the existing tests.
- Exact guide wording.
- Eyeball tasks for both menu items and the reload at the new address, filed after the commit.
