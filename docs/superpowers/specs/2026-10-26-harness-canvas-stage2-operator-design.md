# Agentic Harness Canvas — Stage 2: the Operator

Date: 2026-10-26
Status: draft, awaiting owner approval (builder check done; owner answered its questions)
Builds on: `2026-10-25-agentic-harness-canvas-design.md` (Stage 1, merged as of
commit 7e09a56). Everything there still holds unless this document says otherwise.

## 1. Intent

Stage 1 gives the owner a canvas that runs a graph of cheap, fast nodes. Stage 2
puts a resident Claude Code session, the **operator**, into every workflow. The
operator owns the graph: it builds, rewires and runs it, and treats every other
node (LLM calls, Python, judges, loops) as its workforce. The owner talks to the
operator in a terminal pane floating on the canvas, exactly as they talk to a
Claude Code session in an eyeball shell today, and can hand it inputs from the
graph so that it wakes up when something happens.

The second half of the intent is trust while away. A workflow such as a trading
bot runs for days. The owner wants hard limits that act mechanically, an
operator that watches and keeps paging them until they answer, and a switch that
takes the operator's hands off the graph entirely while they are not there.

## 2. Goals

- One operator per workflow, resident, visible in a terminal pane on the canvas,
  reachable remotely the way eyeball's shells are.
- The operator can do everything the owner can do on the canvas: add, edit,
  connect, remove nodes; run, step, stop; answer waiting nodes. The canvas and
  the operator edit the same graph live, and each sees the other's changes.
- Inputs wired into the operator node wake the session. Nothing wired to the
  operator is lost while it is busy.
- A hard mode switch, `edit` or `monitor`, that only the owner flips. In
  `monitor` the operator observes and reports and cannot change or drive the
  workflow.
- Mechanical **Guards**: owner-set rules evaluated by the engine that stop a run
  on their own, in either mode.
- Escalating reports to the owner over Telegram, repeated by the backend until
  acknowledged, with the owner's answer flowing back to the operator and,
  through it, to a waiting node.
- The workforce grows: the node families from the Stage 1 list that an operator
  needs most (agent with tools, judge, extract, classify/route, HTTP, shell),
  and the native OpenAI provider.

## 3. Non-goals (for this stage)

- Full sandboxing of the operator and of code nodes. Stage 2b isolates the
  operator as a separate OS user (§9); containers, network policy and code-node
  isolation remain the sandbox stage.
- Mobile apps and a mobile layout. The phone uses the desktop layout in a
  browser, over the same remote access as eyeball.
- A direct Telegram connection for nodes other than through the operator and
  the harness bot.
- More than one operator per workflow, or operators talking to each other.
- The operator planning the graph autonomously on its own initiative. It edits
  when asked or when a wired input calls for it; it does not redesign a
  workflow unprompted.
- Monaco lazy-loading and auto-layout. Both stay on the deferred list.

## 4. Anti-goals

- A switch that looks hard and is not. If `monitor` can be bypassed by the
  operator through an ordinary tool call on any path the harness controls, the
  feature is a failure. Where a path stays open at a given sub-stage, the UI
  and this document say so in plain words.
- A graph that changes under the owner's hands. Operator edits must arrive on
  the canvas as visible changes, never as a silent reload that drops what the
  owner was doing.
- A running run that silently follows half-typed edits. Live runs change only
  when someone applies a change to them on purpose.
- An operator that acts alone while the owner is away. In `monitor`, stopping a
  run is a Guard's job or the owner's; the operator pages.
- Reports that stop after one message, or that stop because the session that
  sent them died. Escalation is the backend's job; a single notification is a
  bug.

## 5. Changes to the Stage 1 design

- The Stage 1 non-goal "the Goal node planning or building the graph on its
  own; the user draws the route" is replaced. The graph may now be built and
  changed by the operator, under the owner's mode switch. The Goal node keeps
  its role as shared context and result sink.
- Stage 2 in Stage 1 §14 was "breadth". It is now "the operator plus the breadth
  the operator needs". Monaco and auto-layout move to the deferred list, since
  the operator edits JSON directly and lays out what it builds.
- Loopback is no longer trusted as the owner. Every client, including the
  canvas on localhost, presents an owner token (§7.2). This is what makes the
  operator identity meaningful.
- The workflow JSON gains a `revision` counter (§10). The existing `version`
  field stays the schema version.
- The operator node is **not** a dataflow node under the Stage 1 readiness
  rule. It has its own engine mechanism (§7.5): arrivals are delivered, never
  held until "all required ports" are present, and the run stays open while the
  operator is thinking. Human input keeps its Stage 1 mechanism unchanged.

## 6. Core concepts

**Operator.** A Claude Code session spawned by the backend for one workflow, in
the repo directory, with the harness's MCP server attached as a tool server and
as a **channel** (the mechanism the Telegram plugin uses to push a message into
a session as a turn), and a project skill that explains its role. It has an
identity (an *operator token*) that every request it makes to the harness
carries.

**Operator node.** The operator's presence on the canvas: one per workflow,
created with the workflow next to the Goal, not deletable. It has configurable
input ports and configurable output ports. A value arriving on an input wakes
the session; an output is produced when the session calls `emit`.

**Operator mode.** Per workflow, `edit` or `monitor`. Stored outside the
workflow file, flipped only by the owner, enforced by the API.

**Guard.** A node holding owner-set rules over values flowing through the graph.
When a rule trips, the engine stops the run, records a `guard_tripped` event,
wakes the operator, and escalates to the owner. Guards act in either mode.

**Harness bot.** A dedicated Telegram bot, owned by the backend, separate from
the owner's Claude Code Telegram channel. The backend sends through it, retries
escalations through it, and receives the owner's replies through it.

**Workforce.** Every other node. Cheap, fast, parallel; the operator's tools.

**Owner.** The human. On the canvas and the phone they act with the *owner
identity*; over Telegram they are the harness bot's one paired user.

## 7. The operator session

### 7.1 Lifecycle

- The backend starts the operator when the owner clicks **Start operator** on
  the operator node, and stops it from the same place. It does not start on
  backend boot. (Claude's call: a resident session costs tokens the moment it
  wakes; the owner should start it deliberately.)
- One **launcher** abstraction spawns it from a description: OS user, working
  directory, environment, operator token, mode, allowed and denied tools, and
  the MCP config. In 2a the launcher runs a local process as the owner's user.
  In 2b it runs the same description as the `harness-operator` OS user (§9).
  The sandbox stage swaps in a container; nothing above the launcher changes.
- The command is the Claude Code CLI in interactive mode, with the harness MCP
  server attached through `--mcp-config`, a short `--append-system-prompt`
  naming the workflow and the mode, and the permission settings for the mode
  (§9) through `--settings`. The session id is captured so the session can be
  resumed after a restart with `--resume`.
- The backend records operator sessions in SQLite: workflow slug, pid, Claude
  session id, started/stopped, mode at start, who started it.
- A backend restart does not kill the operator: the PTY is owned by a process
  that outlives the backend. Claude Code's own background mode (`claude --bg`,
  `attach`, `logs`, `stop`) is the first candidate; a small supervisor is the
  fallback. If the session is gone, the node shows `stopped` and offers Start,
  which resumes the recorded session id.
- Idle or busy is read from the session's own status file, which Claude Code
  maintains, not inferred from hooks.

### 7.2 Identity and tokens

- Three identities reach the API: **owner**, **operator**, and **remote**. The
  owner and remote identities are equivalent for authorisation; they differ only
  in how they authenticate. A request with no valid token is **nobody** and is
  refused, on localhost too.
- The **owner token** is generated once by the backend, stored outside the repo
  with mode 600 (under the owner's config directory), and presented as a login
  URL by a CLI command; the browser keeps it in a cookie. Both WebSocket
  endpoints require it. The owner's own shell uses it from the environment.
- The **operator token** is generated per session, passed to the MCP server
  through its environment, never written into the repo, and revoked when the
  session stops. The API maps it to the operator identity for that workflow
  only. It is never accepted from a remote address.
- The **remote token** is a second long-lived token for the phone (§12).

### 7.3 Tools (the harness MCP server)

A small MCP server in the backend package, started per operator with its token
and workflow slug. It declares the Claude Code channel capability so it can push
wake messages (§7.5). Tool names are stable; the skill documents them.

| Tool | Does | In `monitor` |
|---|---|---|
| `get_workflow()` | the graph, revision, validation issues | allowed |
| `get_node_types()` | the registry (ports, schemas) | allowed |
| `add_node(type, config?, title?, position?)` | returns the new id | refused |
| `update_node(id, config?, title?, notes?, position?)` | | refused |
| `remove_node(id)` | | refused |
| `connect(source, source_port, target, target_port, back?)` | | refused |
| `disconnect(edge_id)` | | refused |
| `start_run(inputs?)`, `step_run(run_id)`, `stop_run(run_id)` | | refused |
| `apply_to_run(run_id)` | makes a live run adopt the current revision (§10) | refused |
| `get_run(id)`, `list_runs()`, `node_history(node_id)` | | allowed |
| `answer(run_id, node_id, value)` | answers a waiting Human input as the operator | refused |
| `relay(run_id, node_id, message_id)` | answers a waiting Human input with the owner's Telegram message `message_id`, verbatim | allowed |
| `emit(run_id, port, value)` | produces a value on an operator output port in that run | refused |
| `done(run_id)` | "nothing to add for this wake"; lets the run finish if nothing else is pending | refused |
| `notify(text, escalate=False)` | message to the owner through the harness bot; `escalate` makes the backend repeat it until acknowledged | allowed |
| `get_mode()` | current mode | allowed |

Every refused call returns the same structured error: mode, what was attempted,
and the sentence "only the owner can switch the mode, from the canvas". The
error text is written for the session to relay to the owner, not to work
around.

Graph edits go through the same `PUT /api/workflows/{slug}` path the canvas
uses, with the revision (§10), so one validator and one save path serve both
writers.

### 7.4 The skill

A project skill, `operator`, in the repo, loaded by the session on start. It
covers: the node contract in one page; the tools; the mode and what it means;
the wake protocol (§7.5) and how to read a wake message; the emit and done
protocol; the escalation protocol (§7.7); and the rule that in `monitor` the
operator reports and relays and does nothing else. The skill is the operator's
half of the contract; the API enforcement is the harness's half.

### 7.5 Wake path and the operator node in the engine

- The operator node's input ports are all optional and are not subject to the
  readiness rule. When a value arrives on one, the engine: records an
  `operator_woken` event (port, iteration, blob reference); appends a wake to
  the persisted **wake queue**; and marks the run as having an open wake.
- A **wake message** is one short block: run id, port, iteration, the value or
  a blob reference, the mode, and the count of further wakes queued. The
  backend delivers it through the harness MCP server's channel, which pushes it
  into the session as an inbound turn (the same way a Telegram message arrives
  in a session today). Each arrival is its own wake; nothing is coalesced
  silently, though the message says how many are waiting.
- If the session is busy, the channel still accepts the message and the
  session reads it at its next turn boundary; the queue entry is marked
  delivered only when the session acknowledges it with `get_run` or any tool
  call naming that run, otherwise it is re-sent after a timeout. If the channel
  is down (session restarting), the launcher falls back to typing the message
  into the PTY once the session is idle. Nothing wired to the operator is
  dropped; the queue survives backend restarts.
- A run with an open wake does not finish: when no node is running and none is
  ready, the run status is `waiting` (on the operator) rather than `completed`.
  The wake closes when the operator calls `emit` or `done` for that run, or the
  run is stopped. In `monitor`, both are refused; the run stays `waiting`, the
  owner is escalated to, and the owner either flips to `edit`, answers on the
  canvas (the operator node shows the pending wake with an answer box per
  output port), or stops the run.
- `emit(run_id, port, value)` publishes on that output port under the normal
  dataflow rules: downstream nodes re-evaluate readiness. The operator may emit
  without an open wake while a run is live (the owner asked it to push a
  value), in `edit` only. An operator node with no wired inputs is not a
  run-start source; it never fires on its own.
- Wakes also fire for: `guard_tripped` (always), a run finishing or failing
  (configurable on the operator node, default on), and an owner Telegram reply
  routed to this workflow (§7.7).

### 7.6 Answering and relaying

- `answer(run_id, node_id, value)` is the run input endpoint with provenance.
  In `edit` the operator may answer any waiting Human input as itself; the
  timeline shows "answered by operator".
- In `monitor` the operator may only **relay**: `relay(run_id, node_id,
  message_id)` names a Telegram message the backend itself received from the
  owner through the harness bot. The backend looks the message up, uses its
  text verbatim as the value, and records "answered by owner via Telegram" with
  the message. The operator cannot invent an owner answer because it cannot
  invent a message id the backend holds. In `edit` relay is available too and
  preferred when the answer came from the owner.

### 7.7 Reporting and escalation

- The backend owns the harness bot (a bot token the owner creates once and
  pairs from the canvas, stored next to the owner token). It polls Telegram,
  keeps the one allowed listener, and routes inbound messages: a reply to a
  message the bot sent goes to that message's workflow; a bare message goes to
  the workflow with the most recent open escalation, otherwise to the workflow
  the owner last selected on the phone; the bot answers with the workflow name
  it chose so a misroute is visible. Every inbound message is stored with its
  id (for `relay`) and delivered to that workflow's operator as a wake.
- `notify(text)` sends one message. `notify(text, escalate=True)` opens an
  **escalation** owned by the backend: it re-sends on a timer (5 minutes,
  doubling, capped at 30, configurable on the operator node) until the owner
  replies on Telegram, taps **Acknowledge** on the operator node, or does so on
  the phone view. The timer runs in the backend, so a compacted, crashed or
  stopped operator session does not end an escalation. A Guard trip opens an
  escalation on its own.
- The escalation protocol in the skill: say what tripped or what is piling up,
  the run id, what the operator would do in `edit` mode, and that the owner
  will keep being messaged until they answer.
- Notifications, acknowledgements and replies are run events, so the timeline
  shows when the owner was told and when they answered.
- The owner's existing Claude Code Telegram channel is untouched: it keeps its
  own bot, and the operator session does not attach it.

## 8. The operator node and the terminal pane

- Card: family **operator**, pinned next to the Goal on a new workflow, not
  deletable. Shows session state (`stopped`, `starting`, `idle`, `busy`), the
  mode as a two-position switch with the current position spelled out, open
  wakes with an answer box per output port, and an Acknowledge button when an
  escalation is open.
- Config: `inputs` (list of port names, like Python), `outputs` (list), `wake
  on run end` (bool), escalation interval and cap. Ports are config-derived
  through `ports(config)`.
- **Terminal pane.** A floating, draggable, resizable window on the canvas
  anchored to the operator node, rendered with xterm.js over a WebSocket
  (`/ws/operator/{slug}/terminal`) to the session's PTY. Keyboard focus in the
  pane is exclusive (canvas shortcuts do not fire). The pane can be popped out
  into its own browser tab for the phone. Permission prompts from the session
  appear here and the owner answers them here.
- The mode switch lives on the node and in the pane's title bar; both show the
  same state and a one-line statement of how hard the switch is at this
  sub-stage (§9). Flipping it requires the owner identity; the operator's
  requests to the mode endpoint are refused in both directions.

## 9. Operator mode: what "hard" means

Enforcement is layered, and the layers are named in the UI's help text. The
owner chose (2026-10-26) to run the operator as the owner's OS user in 2a and
as its own OS user from 2b.

1. **API.** Nobody without a token gets anything. The operator identity gets
   `403` on every mutating route for its workflow while the mode is `monitor`:
   workflow PUT, run start/step/stop, apply, run input except `relay`, emit,
   done, mode change, operator start/stop. Read routes stay open. Tests assert
   the full list, and assert that an untokened loopback request is refused.
2. **Storage.** The mode is a row in the run store (`workflow_settings`), not a
   field in the workflow JSON, so rewriting the workflow cannot flip it. The
   owner token and the bot token live outside the repo.
3. **Session permissions.** The launcher writes the operator's Claude Code
   settings for the mode. In `monitor`: deny Edit/Write/NotebookEdit on
   `workflows/**`, `data/**`, `config/**`, `.env` and the owner's config
   directory; deny Read on the token files; MCP write tools absent from the
   allow list, not just refused server-side. In `edit`: the same denies except
   the workflow directory, which the operator should still change through the
   tools, not the files, so the canvas sees revisions. Flipping the mode
   restarts the session with the new settings, resuming the same session id so
   context is kept.
4. **OS user (from 2b).** The operator runs as `harness-operator`: the repo is
   readable, `workflows/`, `data/` and the token files are not readable or
   writable by it, and it has its own Claude Code login and home. The launcher
   crosses users through one sudo rule for the backend. With this layer, the
   owner-vs-operator distinction no longer depends on the session's good
   behaviour: there is no file it can read to become the owner, and no path to
   the API without its own token.
5. **What is not closed in 2a.** Until layer 4 exists, the operator is a shell
   running as the owner's OS user; a session that deliberately reads the owner
   token past its deny rules becomes the owner. The 2a pane says so in one
   sentence. Network egress, code-node isolation and containers stay for the
   sandbox stage.

In `monitor` the operator may: read everything, be woken, notify and escalate,
relay an owner answer, and talk to the owner in the pane. It may not: edit the
graph, run, stop or apply, emit or mark a wake done, answer as itself, or
change the mode.

## 10. Live two-way sync and live runs

- The workflow gains a `revision` integer, incremented by every successful
  save. `PUT` carries the revision the writer last saw; a stale revision is
  refused with `409` and the current document, and the writer merges and
  retries. The canvas store already serialises saves; it adds the revision and
  the retry. `version` keeps meaning the schema version.
- A WebSocket `/ws/workflows/{slug}` broadcasts `workflow_changed` with the new
  revision and the full document after every save, to every client of that
  workflow, tagged with who saved (owner or operator).
- The canvas applies a remote change by replacing nodes and edges while keeping
  view-only state (selection, in-progress drag positions, measured sizes). A
  node being dragged keeps its dragged position until the drop, then the drop
  saves on top of the new revision. A short toast names the change ("operator
  added LLM call `summarise`"). (Claude's call: last writer wins at document
  granularity, one human and one operator; field-level merge is not needed.)
- **Live runs never follow saves on their own.** A run keeps the snapshot it
  started from. The owner (a button on the run panel, "Apply current graph to
  this run") or the operator (`apply_to_run`) makes a live run adopt the
  current revision. On apply: the scheduler rebuilds its structure at the next
  launch cycle; a node whose config changed uses the new config at its next
  natural firing (the back-edge re-fires it, so "fix the prompt while the loop
  runs" works); a newly added source node fires once; a removed node that is
  running finishes and its outputs are dropped; the run's stored snapshot is
  replaced and a `workflow_applied` event (revision, by) is recorded, so
  timeline titles, Run-from-here seeding and History read the applied graph.
  (Claude's call: autosave is per keystroke, and a half-typed prompt or Guard
  rule must never reach a trading run by itself.)

## 11. Guard node

- Family **control**. Config: `inputs` (list, config-derived ports), `rules`:
  a list of `{expression, window_s?, count?, message}`. `expression` is the
  Stage 1 expression language used by Condition and Loop `until`, over the
  held input values. Without a window, a rule trips when the expression is
  true. With `window_s` and `count`, it trips when the expression has been
  true `count` times within the last `window_s` seconds (the Guard keeps its
  own timestamped history per run).
- On trip: stop the run (`stopped`, reason `guard:<message>`), `guard_tripped`
  event, wake the operator, open an escalation. The Guard has no outputs; it
  is a sink.
- Example for the trading workflow: a stop-loss rule `pnl <= -200`, and
  `count: 3, window_s: 3600` over `trade_result < 0` for "three losing trades
  in an hour".
- Guards are nodes, so in `edit` the operator may change them. The mode switch
  is the owner's protection while away. (Claude's call: no separate per-node
  lock in Stage 2.)

## 12. Remote access

- The backend accepts the **remote token** in a cookie or query parameter,
  generated once and shown by the same CLI command as the owner login URL, the
  same shape as eyeball's. The owner reaches the app over Tailscale from the
  phone with it; the whole UI is available, including the terminal pane
  (popped out), the mode switch, Acknowledge, and the live-run apply button.
- The remote identity is the owner for authorisation. The operator token is
  never accepted from a remote address.

## 13. Workforce additions in this stage

In the order the operator needs them (Claude's call):

1. **Agent** with tool edges as designed in Stage 1 §7, and the `as tool`
   handle on every card. This needs tool-call support in the provider layer
   (`ProviderRequest.tools`, a tool-call event beside `TextDelta` and `Done`,
   for Anthropic and OpenAI-compatible) and `ctx.call_tool` plus held-value
   access on `RunContext`; both are plan content, not open questions.
2. **LLM judge** (rubric from Goal criteria or custom, numeric score + text),
   **Structured extract** (JSON schema output), **Classifier** and **Router**.
3. **HTTP request**, **Shell**, **JSON transform**, **Merge**.
4. **Native OpenAI provider** (the OpenAI-compatible route covers it until
   then).
5. **Memory store**, **Web fetch**, **File loader** if time remains.

Each node is one Python file plus registry tests, per the Stage 1 contract.

## 14. Persistence and events

- New tables: `workflow_settings` (slug, operator_mode, wake_on_run_end,
  updated_at, updated_by), `operator_sessions` (slug, pid, session_id, started,
  stopped, mode, os_user), `wake_queue` (slug, run_id, port, iteration, blob
  ref, created, delivered, closed_by), `escalations` (id, slug, run_id, text,
  created, next_send, acked_at, acked_via), `telegram_messages` (message_id,
  chat_id, direction, text, workflow slug, escalation id, received_at).
- Tokens (owner, remote, bot) live outside the repo under the owner's config
  directory, mode 600.
- New run events: `operator_woken`, `operator_emitted`, `operator_done`,
  `operator_answered` (with provenance), `guard_tripped`, `notified`,
  `acknowledged`, `workflow_applied` (revision, by).
- The workflow JSON gains `revision` and an `operator` node of family
  `operator`. Existing files without one get it added on first load.

## 15. Architecture additions

```
backend/app/operator/     launcher.py (spawn description → process, 2a owner user, 2b harness-operator),
                          mcp_server.py (tools + channel push, token), wake.py (queue, delivery,
                          re-send), escalation.py (timers), telegram.py (harness bot poller, routing)
backend/app/api/          identity.py (owner/operator/remote/nobody, 403 table), operator.py
                          (start/stop/mode/ack/apply, terminal WS), workflows WS
backend/app/engine/       operator wakes and the waiting-on-operator run status; apply-to-run
backend/app/nodes/builtin operator.py, guard.py, plus §13 nodes
frontend/src/components/  OperatorNode (state, switch, wakes, ack), TerminalPane (xterm.js),
                          change toasts, run-panel apply button, token login page
frontend/src/store/       workflow.ts: revision, 409 retry, remote apply; operator.ts
.claude/skills/operator/  the operator's skill
```

Ports: backend 7440 and Vite 7441 unchanged; the terminal WebSocket rides on
the backend.

## 16. Constraints

- Tests run only through `scripts/test.sh` and `scripts/test-web.sh` (3 GB,
  four workers). Plans state this under Global Constraints.
- The engine changes, the identity table, the mode refusals, the wake queue,
  escalation timers, Telegram routing, Guards and the revision/409 path are
  unit-tested. The pane, the switch, the toasts and the phone view are verified
  with eyeball tasks; nothing visual is called done without a human pass.
- No new dependency on the frontend beyond xterm.js. The backend adds an MCP
  server library, a PTY library, and an HTTP client for the Telegram Bot API
  (no Telegram framework).
- The operator is started by the owner, never by the backend on boot.
- The owner creates the harness bot once (BotFather) and pairs it from the
  canvas; the design does not reuse the Claude Code Telegram plugin's bot.

## 17. Ordering within Stage 2

1. **2a Operator core**: identity with owner token (nobody on loopback), mode
   (API, storage, 403 table), operator node and launcher as the owner's user,
   PTY and terminal pane, MCP tools and channel, skill, wake queue and
   delivery, waiting-on-operator run status, emit/done, revision and live sync,
   apply-to-run. Ends with: the owner logs in with the printed URL, starts the
   operator, asks it to add and wire a node, sees it appear, wires a Text node
   into the operator, runs, watches the session wake, and sees the run wait
   until the operator emits.
2. **2b Away mode**: the `harness-operator` OS user and sudo rule, Guard node,
   harness bot with routing and backend-owned escalation, relay, remote token
   and phone access. Ends with: a Guard trips in `monitor`, the run stops, the
   phone buzzes until the owner acknowledges, the owner answers a Human input
   from Telegram and sees it relayed.
3. **2c Workforce**: §13 in order.

## 18. Left to the builder

- Whether `claude --bg` can host the operator's PTY or a small supervisor is
  needed; PTY library; resize handling.
- xterm.js integration details and the pop-out tab.
- MCP server library; how the token reaches it; the exact channel push method
  (read the Telegram plugin's `server.ts` as the reference implementation).
- Exact Claude Code settings written per mode (the deny lists in §9 are the
  requirement; the file shape is the builder's).
- Wake message wording; the delivery-acknowledgement timeout.
- The `harness-operator` user setup script and the sudo rule.
- Guard history storage per run and the exact window semantics at run start.
- The 409 merge in the canvas store beyond "reload and reapply the local edit".
- Telegram pairing UX on the canvas.

## 19. Decisions made by Claude, not the owner

For the owner to check while reading:

- The operator does not start on backend boot; the owner starts it.
- Sessions survive backend restarts and resume by id.
- Wake delivery uses the Claude Code channel mechanism through the harness MCP
  server; PTY input is the fallback.
- The operator node has its own engine mechanism: optional ports, one wake per
  arrival, run status `waiting` until `emit` or `done`, emit names the run,
  spontaneous emit allowed in `edit`, never a run-start source.
- Flipping the mode restarts the session with new permission settings and
  resumes the same session id.
- In `monitor`, the operator cannot `emit` or `done`; the run waits for the
  owner, who can answer the wake on the canvas.
- Relay is verifiable: it names a Telegram message the backend received.
- Live runs adopt changes only through an explicit apply, at each node's next
  natural firing.
- Last writer wins at document granularity for live sync; `revision` is a new
  field.
- No per-node lock on Guards beyond the mode switch.
- Escalation defaults: 5 minutes, doubling, capped at 30; timers in the
  backend.
- Telegram routing rules for bare messages (most recent open escalation, else
  last selected workflow, bot names its choice).
- Workforce order in §13; Agent needs provider tool-call support first.

## 20. Decisions made by the owner (2026-10-26)

- One operator per workflow; it owns the graph; all other nodes are its
  workforce.
- A hard `edit` / `monitor` switch, owner-only, for being away.
- Guards are mechanical owner-set limits (stop-loss, losses per timeframe);
  the operator pages on soft signals and keeps paging until answered; the
  owner comes in remotely and acts.
- Telegram is the channel for now; mobile apps later.
- Sandboxing stays a later stage, with the launcher seam built now; the
  operator runs as the owner's OS user in 2a and as its own OS user from 2b.
- A dedicated harness Telegram bot owned by the backend, not the Claude Code
  Telegram plugin's bot.
