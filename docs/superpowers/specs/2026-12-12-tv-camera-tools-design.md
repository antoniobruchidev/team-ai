# The Operator moves the TV's camera — design

Status: written 2026-12-12 from the owner's brainstorm, awaiting the owner's
approval. Builds on branch `feat/tv-cast` (the TV cast,
`docs/superpowers/specs/2026-12-11-tv-cast-design.md`), which the owner tested on
the TV on 2026-12-12 and keeps unmerged so this work goes on top of it.

## Intent

The owner sits on the sofa with the phone; the picked workflow is cast to the
TV. The TV shows the whole workflow fitted to the screen, which for a real
workflow (38 nodes in "janet") is far too small to read. From the phone the
owner can only talk to the super-operator and to the workflow's Operator, so
the TV is of little use until someone can move its view. This gives the
**workflow's Operator** tools to move the TV's camera when the owner asks out
loud: show me this node and what it last did, zoom out, open that box, go back.

## Goals

- **Focus a node.** The owner names a node as it reads on the canvas; the
  Operator works out which node is meant. The TV zooms to it and shows a
  **last run panel** beside it: the node's inputs and outputs from its last
  run, as the desktop inspector's last run section shows them.
  - If the node sits inside a box (a group or master node box), the TV opens
    that box first (every box on the way, for nested boxes), then focuses the
    node: one tool call.
- **Zoom out.** The TV shows the whole of the level that is open (the
  workflow, or the inside of the open box), fitted to the screen, panel
  closed.
- **Open a box, go back.** Opening shows the nodes inside a box, fitted, as
  the desktop's box view does. "Go back" undoes one step: with a node
  focused it closes the panel and shows the whole open level; with no node
  focused it leaves the box for the level above. At the top with nothing
  focused it changes nothing and says so. The Operator chains steps itself
  ("back to the workflow" is as many go-backs as it takes).
- **Run from a node again.** The owner can say "go back to that node and run
  from it again". The Operator's `start_run` today only starts the whole
  workflow; it gains the option the desktop and the runs API already have:
  start from a node, seeded with that node's inputs from the last run
  (`from_node` + `parent_run_id`), continuing downstream by default or that
  node only. It is a run, so it follows the usual rules (monitor mode refuses
  it). It is not a camera tool: it is there with or without a cast.
- **The TV stays where the Operator put it.** No camera move happens by
  itself: not when a run starts, not when a node runs, not on edits. A focused
  node's panel updates when that node runs again.
- **Tools only while casting.** The Operator sees these tools only while its
  workflow is being cast (relay or direct). When casting starts or stops,
  TeamAI tells the Operator's session that its tools changed, so they appear
  and disappear mid-session.
- **Every tool says what happened**: done, no node by that name (with the
  candidates when the name fits several), no such box, or the TV is no longer
  casting.

## Non-goals (this version)

- The super-operator moving the TV. Only the workflow's own Operator.
- Following the run (zooming to each node as it runs). The owner chose "stay
  where it is".
- Answering Human input or Picker windows. That is the **next** project: the
  phone app shows them and the owner taps the answer there. The Operator never
  answers for the owner. On the TV those windows stay as they are now,
  view-only.
- Any change to the desktop canvas. The tools steer the TV only.
- Logs and run history on the TV's panel.
- Gestures, pan by direction, zoom by amount, highlighting, opening Display
  windows big. Not asked for; later if ever.

## Anti-goals (failure even if it works)

- The TV moving on its own, fighting what the owner asked for.
- The Operator seeing camera tools when nothing is cast (it would try them and
  confuse the owner), or not seeing them while a cast is on.
- The Operator answering a Human input or Picker in the owner's place.
- A camera tool changing the workflow, a run or anything saved.
- A focus that silently lands on the wrong node when a name fits several.

## Constraints and facts found

- **How the Operator gets tools**: TeamAI's MCP server,
  `backend/app/operator/mcp_server.py`. It builds the tool list on every
  `tools/list` (that is how monitor mode hides writing tools), but it
  advertises `"capabilities": {"tools": {}}` and never sends
  `notifications/tools/list_changed`. An agent asks for the list once and keeps
  it, so the server must advertise `listChanged: true` and send the
  notification when casting starts and stops. It already pushes wakes on the
  same connection (`notifications/claude/channel`).
- **Operator runtimes**: Claude Code, OpenCode or Codex. Claude Code honours
  `list_changed`. Whether OpenCode and Codex do is unknown: the builder checks;
  if one ignores it, its tools change only when its session next starts.
  Document that; do not work around it.
- **Knowing a cast is on**: in both modes the TV's feed is a `/ws/tv` socket
  to TeamAI for one workflow (the phone's in relay mode, the TV's own in
  direct mode). "Workflow X is being cast" means at least one open `/ws/tv`
  feed for X. The tokens are in `backend/app/tv/tokens.py`, the feed in
  `backend/app/api/tv.py` and `backend/app/tv/feed.py`.
- **Carrying camera moves**: the feed already sends `hello`, `snapshot`,
  `run_attached`, `run_event`, `workflow_changed`, `file_handed`, `media`,
  `keepalive` and `gone` (`frontend/src/tv/protocol.ts`). Camera moves are a
  new message on the same feed, so they reach the TV in relay and direct mode
  alike. In relay mode the phone forwards feed messages as they come; it needs
  no change.
- **The TV already has last runs**: `frontend/src/tv/tvData.ts` reads a node's
  last run from the TV routes in direct mode and builds it from the relayed
  run events in relay mode (a large value stored as a blob shows nothing in
  relay mode; that limit stands).
- **The TV canvas**: `frontend/src/tv/TvCanvas.tsx`, React Flow, every
  interaction off, `useTvCamera` fits the whole graph (floor `MIN_ZOOM` 0.02).
  The comment there says the voice camera tools replace this policy.
- **Desktop pieces to reuse, view-only**: the inspector's last run section
  (`frontend/src/components/Inspector.tsx`, tests in `LastRun.test.tsx`) and
  the box view (`BoxView.tsx`).
- **Operator skill doc**: `test_skill_tools.py` checks that the Operator skill
  (`.claude/skills/operator/`) names every new Operator tool. The new tools go
  in it, with when to use them.
- The receiver page is a fixed build served from the owner's host and, later,
  from the owner's subdomain at a pinned release. A TV page older than the
  feed must ignore a camera message it does not know (the feed version rules
  in the TV cast design apply).

## How it works (decided)

- **Tools** (names are the builder's): focus a node by name; zoom out; open a
  box by name; go back. Arguments are what the owner says: a name, nothing
  else. The Operator resolves the name against its own workflow (node titles
  as the canvas shows them, falling back to the type's title), including nodes
  inside boxes. Matching: an exact match ignoring case first; if none, the
  nodes whose name contains the words; if more than one still fits, the tool
  refuses and lists them, and the Operator asks the owner which one. ("Plan"
  with nodes "Plan" and "Plan review" is "Plan".)
- **Camera state lives in TeamAI**, per workflow: the open box path and the
  focused node (or none). That is all "go back" needs: it clears the focus if
  there is one, else drops the last box from the path. A tool call changes it and the feed sends it to every
  TV casting that workflow. A TV that connects or reconnects gets the current
  camera with its snapshot, so it comes back to the same view.
- **Lifetime of the camera state**: it starts at the whole view when the first
  feed for the workflow opens. It is dropped when the last feed for that
  workflow closes, so the next cast starts from the whole view again. Picking
  another workflow on the phone is a new feed: whole view.
- **Edits under the camera**: if the focused node is deleted, the TV zooms out
  on its level. If a box on the open path is deleted, the TV goes back to the
  top. Renames and moves keep the focus. The TV refits only when the camera
  changes or its target disappears; edits elsewhere do not move it.
- **The TV's panel**: beside the focused node, read from what the TV already
  has (`tvData`): the last run's inputs and outputs, readable from a sofa.
  When the node runs again the panel updates in place.
- **Monitor mode**: the camera tools stay available; they change nothing the
  workflow or a run depends on.
- **Who may move the camera**: the workflow's Operator, through its own token.
  The camera route refuses the super-operator, other workflows' Operators and
  TV tokens.

## Calls I made (owner to check)

- No logs or run history on the TV's panel: inputs and outputs only, to stay
  readable from the sofa.
- Focused node deleted → zoom out on its level; a box on the path deleted →
  back to the top.
- TeamAI keeps the camera, so a reconnecting TV returns to the same view;
  the last feed closing resets it.
- The tools work in monitor mode.
- A name that fits several nodes is refused with the candidates, so the
  Operator asks the owner which one, instead of guessing. Matching is exact
  (ignoring case) first, then "contains".
- "Run from a node again" continues downstream by default (as a whole run
  would from there); "that node only" is the option.

## Left to the builder

- Tool names, schemas and descriptions; the camera message's shape and its
  place in the feed versioning.
- Where the panel sits (left or right of the node) and how much of the screen
  the node and panel take; how long the camera moves animate.
- How the TV opens a box: reusing `BoxView`'s layout or drawing the inner
  graph on the TV canvas directly.
- How the MCP server learns that casting started or stopped (a bus event, a
  poll on `tools/list`, …), as long as the notice goes out promptly.
- Checking `list_changed` support in OpenCode and Codex and documenting the
  result.
