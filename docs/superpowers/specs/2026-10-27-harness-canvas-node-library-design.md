# Harness canvas: the node library (operator-built nodes, tools for LLMs)

Status: design, 2026-10-27. Follows Stage 2b (`2026-10-26-harness-canvas-stage2-operator-design.md`).
Supersedes the Agent node of Stage 1 §7 and Stage 2 §13 item 1 for how LLM nodes get tools.

## 1. Intent

The operator owns its workflow. Owning means more than arranging the nodes the harness
ships: when the operator, working toward a goal, finds the workflow cannot reach something it
needs (a vectorstore, the web, an inbox, GitHub issues), it builds the node that reaches it.
Building nodes one by one in advance is pointless: no fixed list covers what future goals need.

The owner stays in charge of what runs. The operator proposes, the owner approves, from the
canvas or from the phone through the harness bot. Nothing the operator writes runs before that.

LLM nodes get tools the same way: any node can be wired to an LLM node as a tool. A tool that
writes to the outside world waits for the owner on every call.

## 2. Goals

1. A **shared library** of code nodes, usable from every workflow, each with a name, its own
   ports, settings, declared secrets, declared packages, and a description.
2. The **operator builds library nodes** when its goal needs one, through a proposal the owner
   approves or rejects. The backend enforces the approval; the prompt only explains it.
3. **Every piece of code the operator writes or changes waits for approval**: a new library
   node, a new version of one, and the code of a plain Python node it adds or edits. Code the
   owner writes on the canvas does not wait.
4. **Versions**: an approved change makes a new version beside the old one. Both stay in the
   library and both can be placed. A workflow keeps the version it placed until the owner or
   its operator moves it.
5. **Purge**: the owner can delete versions no workflow uses.
6. **Secrets** are entered by the owner on the node that needs them, never readable back by
   anyone, never seen by the operator.
7. **Packages** a node needs install into a Python environment of the library's own, approved
   with the node.
8. **LLM nodes call wired tools**: only the nodes wired to that LLM node in that workflow.
9. **Writes ask every time**: every run of a node that writes outside (sends mail, posts to
   GitHub) pauses until the owner approves that run, with its exact inputs, however it is
   reached: called by an LLM as a tool or placed as an ordinary step.
10. **Every node shows its last run**, timestamped, in the sidebar.

## 3. Non-goals (this design)

- **The sandbox.** Library code runs with the backend user's permissions, like the Python node
  today. The sandbox is the next stage; this design keeps library code behind one execution
  path so the sandbox can wrap it without rewriting nodes (§9).
- **A prompt-injection detection node.** Wanted later ("we'll find a way to filter"); until then
  every write call waits for the owner, which is the filter.
- **A dedicated phone app.** The phone uses the bot and the canvas over Tailscale.
- **Node sharing across machines**, importing nodes from the internet, a marketplace.
- **Automatic upgrades** of workflows to a node's new version.

## 4. Anti-goals (failures even if it works)

- **A side door around the gate.** If the operator can get unapproved code to run by any route
  (a Python node, a config field that is evaluated, a package install, a tool argument that is
  executed), the feature has failed.
- **Approvals nobody can judge from the phone.** A proposal whose risky parts are buried in the
  code turns approval into rubber-stamping. The short form must show what it reaches, read or
  write, secrets, packages, and why, before anything else.
- **A secret leaking.** Through any API response, the workflow file, Export, the run's events,
  the logs, the operator's tools, or the node's own output being echoed back unredacted where
  the harness can cheaply prevent it (§8).
- **A workflow changing under the owner.** An approved new version must not alter a workflow
  that did not choose it.
- **The harness breaking because of a node's package.**

## 5. The library

### 5.1 What a library node is

The Python node grown up: the same kind of code, run the same way, with more around it.

| Part | Content |
|---|---|
| `name` | slug, unique in the library, e.g. `github-issues` |
| `version` | integer, 1, 2, ...; a version is immutable once approved |
| `title`, `description` | shown in the palette; the description is what an LLM reads when it calls the node as a tool, so it says what the node does and what its inputs mean |
| `inputs`, `outputs` | port names and types, as the Python node's config does today, plus a one-line description per input (the tool's argument descriptions) |
| `config_schema` | JSON schema of its settings (rendered by the existing inspector form) |
| `secrets` | names, e.g. `GITHUB_TOKEN` |
| `packages` | exact pins, e.g. `PyGithub==2.5.0` |
| `effect` | `read` or `write`: whether running it changes anything outside the harness |
| `code` | the Python, with the same contract as the Python node (`inputs`, `goal`, output names), plus `config` and `secrets` in its namespace |
| `proposal` | the case it was approved with (§6.2), kept with the version |
| `history` | who proposed it (which workflow's operator, or the owner), when, who approved, when |

The plain **Python node** stays for one-off snippets on the canvas. Its inspector gets a
`Save to library` action that turns the snippet into a library node proposal (the owner's
own saves need no approval: goal 3).

### 5.2 Storage

Library nodes live beside the user's workflows, in a gitignored folder: `data/library/<name>/v<N>.json`
(builder may pick another layout under `data/`; it must stay gitignored and closed to the
operator's OS user, as `data/` already is). Proposals waiting for a decision live in the
run store (SQLite), not in the library.

### 5.3 In the registry and on the canvas

- Each library version is a node type in the registry beside the builtins, e.g.
  `lib:github-issues@2`. A workflow's node stores that type, so it keeps its version.
- The palette shows library nodes in their own family, newest version first, older versions
  one click away.
- A node of an older version says so on its card, with `Use v3` as an ordinary edit (no
  approval: the code was approved when v3 entered the library). The operator can do the same
  through `update_node`.
- **Library view** (from the palette): every node and version, its effect, secrets, packages,
  which workflows use it, when it last ran anywhere, and its proposal. `Delete` on a version
  no workflow uses; deleting is owner-only, and the operator's tools have no delete.

## 6. Proposals and approval

### 6.1 What needs approval

Any operator write that would make code the operator wrote runnable:

- a new library node, or a new version of one (`propose_node`);
- `add_node` / `update_node` of a Python node whose `code` the operator set or changed: the
  backend refuses the plain edit and turns it into a proposal, so the snippet runs only after
  approval;
- packages, which ride on the node that needs them.

The builder must find every other place operator-written text is executed (Condition, Loop and
Guard expressions are Python `eval` today; Jinja templates render in a non-sandboxed
environment) and apply the same rule, or record in the plan why a place is not code. Owner
edits through the canvas (owner token) never need approval.

**Approval binds to the code, not to the edit (decided while writing; owner may override).**
The backend keeps a set of approved code hashes. A node whose code (or expression) is not in
the set refuses to run, with a card saying it waits for approval; the operator can still place
and wire it. The operator writes through a whole-workflow PUT, so the check is on what runs,
not on which tool made the edit: no diffing of edits, no deferred edits to merge. Code the
owner saves through the canvas is added to the set as it is saved. Approving a proposal adds
its code. The same code copied elsewhere needs no new approval; changed code does.

**Code already on disk when this ships is approved (decided while writing):** the existing
workflows' code and expressions are added to the set at first start. It is the owner's
machine and the owner has run all of it.

### 6.2 What a proposal contains

The backend refuses a proposal missing any of these:

1. **Why** (detailed): the goal it is working toward, what the workflow cannot do now, how the
   workflow changes with the node (which nodes it would sit between and what they gain), and
   what it tried or considered instead.
2. **Reach**: what it touches outside the harness (hosts, APIs, files), and `effect`.
3. **Secrets** and **packages**, as in §5.1.
4. The node itself: everything in §5.1 except history.
5. For a new version: which version it replaces and a diff.

### 6.3 The approval flow

- The operator calls the new tool; the backend stores the proposal and answers the operator
  `pending` with an id. A refused write (§6.1) answers the same way.
- **Bot**: a message that leads with the short case and the risky parts (reach, read/write,
  secrets, packages), then `Approve` / `Reject` buttons. It is paged like an escalation until
  answered (re-sent with growing gaps, as Stage 2b does).
- **Canvas**: the same proposal in full, with the code, from a badge in the top bar and on the
  operator node; `Approve`, and `Reject` with an optional reason.
- Only the `Approve` / `Reject` buttons in the bot and on the canvas decide (decided while
  writing). A relayed owner message (`relay`) and the operator's `answer` never approve a
  proposal or a write call: the operator chooses which message to relay.
- On **approve**: packages install (§9); if that fails, the proposal shows the error and stays
  undecided. Then the version enters the library and the operator is woken with the outcome.
- On **reject**: the reason goes to the operator in a wake. It may propose again.
- In `monitor` mode the proposal tools are absent, like every write tool.

## 7. Tools for LLM nodes

- Every node card has an `as tool` handle; wiring it to an LLM node's `tools` port is a tool
  edge (Stage 1 §7: name from the title, description from the node's description, parameters
  from its inputs not already wired; a call runs the node out of band and is recorded in the
  timeline under the LLM's step). Only wired tools are offered.
- `llm_call` gains the tool loop: the provider layer gets tool definitions and a tool-call event
  for Anthropic and the OpenAI-compatible providers, and the node loops (call, run tool, feed
  result) up to a configurable number of tool rounds. Whether this is `llm_call` grown or a
  separate Agent node is the builder's call.
- Wiring a tool is an ordinary edit, no approval: the code was approved when it entered the
  library. Builtin nodes can be tools too.
- **Writes wait, however they are reached (owner's decision).** Every run of a node whose
  `effect` is `write` pauses, as a Human input does, and asks the owner on the bot and the
  canvas with the exact inputs it is about to act on. The wait lives in the generic node
  execution path, not in the tool loop, so an ordinary data edge from an LLM into a write node
  waits too. `Approve` runs it. `Reject` (optional reason): called as a tool, the refusal goes
  back to the LLM as the tool's result; placed as a step, it stops the run with the reason, as
  a tripped Guard does. Read nodes run without asking. A builtin's effect is declared by the
  builtin. The plain Python node gets an `effect` setting like a library node's (decided while
writing): default `read` for the owner's snippets, so the shipped example's Score and Save do
not page the owner on every iteration; an operator-written snippet declares it in its
proposal and the owner confirms it there. A
  per-workflow "trust this node" switch is a later idea, not this design.

## 8. Secrets

- The inspector shows one field per secret the node declares. Write-only: once set it shows
  `set` and `Replace`, never the value. A missing secret shows on the card.
- Secrets need the operator to run as its own OS user (Stage 2b) to be truly out of its reach.
  Without it the operator runs as the owner and could read the store from disk, as it could
  the owner token today; the secret fields then say so, as the Stage 2a pane did, and the
  feature still works (decided while writing).
- Stored by the backend outside the workflow and outside `data/` (e.g. a mode-600 file under
  the token directory, `~/.config/harness/`, which the operator's OS user cannot read). The
  workflow keeps only names, so Export and the operator's `get_workflow` carry none.
- Shared by name: setting `GITHUB_TOKEN` on one node sets it for every node and workflow that
  declares `GITHUB_TOKEN`, and the field says how many use it. Two accounts mean two names.
- A run hands a node only the secrets it declares, in its namespace, never in events.
- The harness masks a declared secret's exact value in that node's logs and outputs before they
  are stored or shown (cheap; it does not stop deliberate encoding, which approval covers).

## 9. Execution and packages

- Library code runs through one path: a killable subprocess like the Python node's today, but
  in a Python environment of the library's own, not the backend's, so a package cannot break
  the harness. The plain Python node may move onto the same path.
- **One environment per set of pins (decided while writing):** a version runs in the
  environment for exactly its packages (shared by every version with the same pins; a version
  with no packages uses a plain one). So v2 may bump a pin while v1 keeps its own, and two
  nodes never fight over a dependency. Approval builds the environment; a failed install
  shows on the proposal. Purge deletes environments no remaining version uses.
- This is the seam the sandbox will wrap.

## 10. Last run on every node

The sidebar shows, for any node: when its last run started and ended, its inputs and outputs,
its log lines, and its tool calls with their arguments and results, from the node history
that already exists per workflow (add log lines and tool calls to what history keeps). The
library view shows when each version last ran anywhere.

## 11. The operator's side

- New harness tools: `propose_node` (new node or new version), `get_library` (nodes, versions,
  effect, secrets declared and whether set, never values), `get_proposal(id)`.
- The operator skill gets a section: when to build instead of making do (prefer an existing
  library node, then a new version, then a new node), how to write a proposal the owner can
  judge from the phone in a few seconds, and that waiting for approval is normal, not a failure.
- Wakes for proposal outcomes and for rejected write calls, with the owner's reason.

## 12. Constraints

- Tests only through `scripts/test.sh` and `scripts/test-web.sh`. Ports 7440/7441.
- Same API path for both writers; the canvas and the operator see the same revisions.
- Owner-only: approving, rejecting, deleting versions, setting secrets. The operator token and
  the remote token from a phone: the remote token is the owner, so approving from the phone
  works; the operator token never approves.
- UI claims are verified by the owner through eyeball tasks.

## 13. Left to the builder

- Exact names and layout of files, tables, endpoints, and the registry key format.
- Whether the tool loop lives in `llm_call` or a new Agent node.
- How tool calls are drawn in the timeline.
- Tool-round limits and defaults; bot message wording within §6.3.
- The order of work, provided the gate (§6) exists before any operator-written code can run.
