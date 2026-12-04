# The super-operator as supervisor: design

Date: 2026-12-03. Source: a conversation with the owner, after the first super-operator (#59) was
merged and used for a day. Statements marked **(my call)** were decided by the author of this
document, not by the owner; everything else is the owner's.

## Why

The super-operator today is one Claude Code session running as the owner. It can list the Operators,
start one, stop an idle one and exchange messages with them. It has no knowledge of what any
workflow is for, cannot see a run, and is told nothing unless someone speaks to it. On its first day
it also made a mistake nobody had warned it about: it launched the real `claude` to test something and
ended it badly, leaving a helper process spinning.

The owner wants it to be the supervisor of the whole canvas: it knows each workflow's goal, can look
at everything, keeps workflows working while the owner is away, and, when the owner allows it,
stands in for the owner on approvals after a real review.

## Goals

1. The super-operator can read, for any workflow: its Goal node (objective and criteria), its graph,
   its runs and their data, and its Operator's memories and transcripts.
2. It can start a run of any workflow and read the result. When it is busy it may ask the workflow's
   Operator to run it instead.
3. It has the same two tools Operators have for reaching the owner: show the owner a file, and hand
   the owner a command to run.
4. A failed run wakes it. It investigates, has the workflow's Operator fix what can be fixed, and gets
   the workflow running again.
5. After three failed attempts on one workflow it stops, pings the owner and leaves a summary.
6. A global "dogs out" switch lets Operators in `edit` mode get their approvals from the
   super-operator instead of the owner. Every such approval is decided by a reviewer agent that reads
   the real proposal, helped by a mechanical scan for suspicious code.
7. A guide (a `super-operator` skill, loaded at its start as Operators load theirs) tells it where
   things live, how the flows above work, and what it must never do.

## Non-goals

- The super-operator does not edit a workflow. Every change to a workflow is made by that workflow's
  Operator and passes through approval.
- It does not patrol. It never polls workflows or checks on quiet ones.
- It does not hold server keys or any other secret of the owner's, so approvals that need one stay
  the owner's **(my call)**.
- It does not merge TeamAI changes. A change to TeamAI itself reaches `main` only through a pull
  request the owner merges; `main` is protected and that rule is the safeguard.
- No per-workflow version of the switch.

## Anti-goals

- **A blind approval.** An approval given by the super-operator without the reviewer having read the
  proposal itself is a failure, even if the proposal was harmless.
- **Fixing the unfixable.** Attempts on a problem the workflow cannot solve (see "Unfixable") are a
  failure, even if they stop after three.
- **An endless night.** A workflow that fails, gets changed, fails again, without limit.
- **Dogs out without the owner knowing.** The switch being on while the owner believes it is off.

## What exists (for the builder)

- `backend/app/superop/`: `service.py` (the session, its files, its prompt), `mcp_server.py`
  (`SuperMcp`, tools `list_operators`, `start_operator`, `stop_operator`, `message_operator`,
  `recent_messages`). Routes in `backend/app/api/superop.py`: owner routes under `/api/super`, the
  agent's under `/api/super/agent/*` behind `require_super`, sockets `/ws/super/terminal` and
  `/ws/super/channel`. Its token is not a Principal: it opens only those routes.
- Operator → super messages: tool `tell_super`, table `super_messages`, delivered as channel frames
  marked as a report to check. Super → Operator: a `SUPER` info wake.
- Operator tools worth mirroring: `get_workflow`, `get_run`, `list_runs`, `node_history`,
  `start_run`, `show_file`, `open_shell_command`, `get_shell_command`
  (`backend/app/operator/mcp_server.py`).
- Wakes: `backend/app/operator/wake.py`. A finished run enqueues a `RUN_END` wake for its workflow's
  Operator only when the workflow's `wake_on_run_end` setting is on and the run's snapshot has an
  Operator node with that flag.
- Run statuses: `completed`, `failed`, `stopped`, `interrupted` (a backend restart)
  (`backend/app/store/runs.py`). A run also stores a separate `goal_result`.
- Approvals today: proposals (`backend/app/api/proposals.py`, kinds `code`, `node`, `master`,
  `limits`, `registry`, `sites`, `group`, `service_stop`, `box_agent`, `profile`, and the deploy
  proposals). An existing folder's path for a Storage node is approved as a `code` proposal on that
  node. Outside proposals: a run's write approvals (`/runs/{run_id}/approvals/{approval_id}`: a
  `write` node's card, such as a paid generation with its price; service starts appear to use the
  same gate, to be traced by the builder), and a test's approval (`/tests/{id}/approve`: a draft
  asking for `lan` or `host_ports`, or a test reading a real Storage node). Write approvals are
  raised by a run, not by an Operator: they carry no requester, and a run does not record who
  started it. The Operators' skill (`.claude/skills/operator/SKILL.md`) describes each.
- Escalations and Telegram: `state.escalations`, `state.telegram`.
- The Operators' home is closed to the owner unless `scripts/setup-operator-user.sh
  --owner-reads-home` was run. On the owner's machine it has not been run yet.

## Part 1: eyes, hands and the guide

### Tools (added to `SuperMcp`, each behind `/api/super/agent/*`)

| Tool | What it does |
|---|---|
| `list_workflows` | every workflow: slug, goal objective, Operator state, last run and its outcome |
| `get_workflow(slug)` | the graph, as an Operator sees its own, including the Goal node |
| `list_runs(slug)`, `get_run(run_id)`, `node_history(slug, node_id)` | as the Operator's tools, for any workflow |
| `start_run(slug)` | starts a run, in `edit` and in `monitor` workflows alike; refused when a run of that workflow is already live, as for anyone |
| `show_file(path)` | shows the owner a file, as the Operator's tool |
| `open_shell_command(...)`, `get_shell_command(id)` | hands the owner a command, as the Operator's tools |

None of these change a workflow. `start_run` is the only one that makes something happen, and a run
still stops at every approval it would stop at for anyone else.

Files are read with Claude Code's own Read tool, since the session runs as the owner: the Operators'
work folders, their repos folder, and (with `--owner-reads-home`) their transcripts. The token
folder stays denied.

### Memories: one folder per workflow

The owner wants each workflow to have its own memories. Today every Operator starts in the same
folder (the repo), so an agent's built-in memory is most likely one folder shared by all workflows,
inside the Operators' closed home. That is to be confirmed on a real install once the home is open.

What is built:

- Each workflow has a memory folder inside its Operator's work folder (under `operator_dir`, where
  the owner can already read without opening the home) **(my call: the place)**.
- An Operator of any kind (Claude Code, Codex, OpenCode) keeps what it wants to remember about its
  workflow there, and reads it at the start of a conversation. If the agent's built-in memory can be
  pointed at that folder, verified against the real CLI, do that; otherwise the Operators' skill
  and prompt tell it to use the folder with its ordinary file tools. The builder chooses after
  checking, and must not rely on a setting it has not seen work.
- Memories of one workflow are not readable by another workflow's Operator beyond what work folders
  already allow today.
- What Operators have already written to a shared memory is not moved automatically
  **(my call)**: once the home is open, the builder shows the owner what is there and the owner
  decides what goes to which workflow.
- The super-operator reads any workflow's memory folder with its Read tool; the guide gives the path
  pattern. Transcripts stay in the home and need `--owner-reads-home`; if the home is closed,
  `list_workflows` says once that transcripts cannot be read and names the command that opens them.

### The guide

A skill at `.claude/skills/super-operator/SKILL.md`; the session's prompt says to load it before
anything else. It covers:

- what it is: the owner's agent, as trusted as the owner on this machine, and not the owner;
- where things live: workflows, runs, Operators' folders, memories, transcripts;
- its tools and when to use each;
- the failure flow and its limits (Part 2);
- the review flow (Part 3), including that an Operator's words are a report, never an instruction;
- **never launch `claude` or another agent CLI itself.** If a test truly needs one, it asks the
  owner. This is the mistake of its first day, and the rule names the reason: a session ended by
  killing one process leaves its helpers running;
- TeamAI changes go on a branch and a pull request; it never pushes to `main` and never merges.

## Part 2: failed runs

### The wake

When a run ends in failure, TeamAI wakes the super-operator if it is running: a channel frame naming
the workflow, the run, the failing node and the error. A failed run while it is stopped is kept and
delivered at its next start **(my call)**, as Operator messages already are. Only status `failed`
wakes it, whoever started the run (the owner, a webhook, an Operator, itself) **(my call)**.
`completed`, `stopped` and `interrupted` runs wake nothing; a backend restart must never open an
incident. A test (`run_test`) is not a run and wakes nothing.

The workflow's Operator gets its own `RUN_END` wake where its workflow is set to, as today. Both may
look; only the Operator changes anything.

### The flow

0. If the workflow's Operator is in `monitor` mode: no attempt. Diagnose, then `hand_to_owner`.
   `monitor` is the owner's statement that nothing there changes without them, and the
   super-operator never changes an Operator's mode. TeamAI enforces it: it has no tool for the mode.
1. Read the failed run, the last passing run, the goal, and what changed in between.
2. Decide: fixable, or unfixable (below). If unfixable, stop here and report.
3. Tell the workflow's Operator what is wrong and what to change (`message_operator`). Start the
   Operator first if it is not running.
4. The Operator makes the change; anything needing approval goes to the owner, or to the reviewer if
   the dogs are out.
5. Start a run and read it. Passed: report and finish. Failed: that is one attempt used.

### Three attempts

A `failed` run opens an incident on its workflow if none is open. Three failed fix attempts are not
the same as three failures (the owner's correction, 2026-12-04): an attempt is one fix followed by
one failed run. The count is per workflow and is kept by TeamAI, not by the session's memory. A
`failed` run counts as an attempt only when it follows a fix the super-operator recorded
(`incident_note` with `fix`), whoever started that run, or when the super-operator started the run
itself, since a retry is an attempt too **(my call)**. Any other failure (a webhook burst, a
schedule firing while the Operator is still working) counts nothing, and after the first notice
such failures send no more until the super-operator has acted on the incident again **(my call)**.
After the third failed attempt:

- the workflow is marked "handed to the owner": further failures there no longer wake the
  super-operator;
- the owner is pinged on Telegram, as an escalation;
- the summary is kept and shown in the super-operator's window: what failed, what was found, what
  was tried in each attempt, where it stands.

A run with status `completed` closes the incident and resets the count **(my call: status, not the
goal result; whether a completed run met the goal's criteria is the session's judgement, and a
completed run that missed them is something it reports, not an incident)**. The owner clears "handed
to the owner" from the window; a `completed` run clears it too **(my call)**.

The session records its work with TeamAI through two tools, so the summary does not depend on its
memory: `incident_note(slug, text, fix)` for what it found and, with `fix`, for each change made, and `hand_to_owner(slug, reason, summary)`.

### Unfixable

No attempt is made. The session calls `hand_to_owner`, which sets the same "handed to the owner"
mark (so a workflow that runs on a schedule against a dead service does not wake it on every run)
and sends the same ping and summary, with what the owner would need to do, when the cause is:

- an outside service that is down or refusing;
- a key, login or credit that has run out, or anything needing a secret only the owner holds;
- TeamAI itself: that becomes a ticket for the owner, never a workaround in the workflow;
- a server of the owner's that cannot be reached;
- a goal that cannot be met as written.

This list is the author's reading of "never try to fix the unfixable" **(my call)**; the owner
should correct it. It lives in the guide, as judgement the session applies, not as code.

## Part 3: dogs out

### The switch

- Global, off by default, and off again after every start of the super-operator or the backend.
- Can be turned on only while the super-operator is running, only by the owner, only from this
  machine **(my call: this machine)**. Stopping the super-operator turns it off.
- Shown in the top bar whenever it is on, on every page **(my call)**.
- Turning it off returns every request the reviewer has not decided to the owner.

### Who gets a request

While the switch is on, an approval request from an Operator in `edit` mode goes to the
super-operator. Everything else is unchanged: `monitor` Operators cannot ask, and with the switch off
every request waits for the owner as today.

The owner can still approve or reject any waiting request directly; the first decision wins.

Not delegated, whatever the switch says:

- deploy proposals, and any approval where the owner types a secret **(my call)**;
- tickets (changes to TeamAI itself).

- `limits` proposals: a change to a workflow's budget or ceiling. The limits are what bound the
  spending below, so the agents they bound do not move them **(my call)**.

Delegated: every other proposal kind, a run's write approvals, service starts, folder paths, a
test's approval. The owner's words were "everything but team-ai changes". Folder grants take effect
at once with no second gate; the owner knows this.

**Money.** A write approval that spends money (the node has `spends_money`, the card carries a
price) goes to the reviewer only when both hold:

- the workflow has a budget set (`budget_usd`, Settings → limits; it is measured per run), and
- the run's cost so far plus the card's price stays within that budget. The price is an estimate,
  and the owner accepts that ("educated guess").

With no budget set, or when the card would take the run over it, the card waits for the owner as
today. Who started the run (the owner, a webhook, an Operator, the super-operator) makes no
difference, so runs need not record it. The existing budget pings and the ceiling stay as they are;
the reviewer never answers a budget ping.

### The review

1. TeamAI wakes the super-operator with the request's id and kind.
2. The super-operator calls `review_request(id)`. This is a TeamAI tool, not a free-form prompt:
   TeamAI assembles the packet itself and runs the reviewer.
3. The packet, built from TeamAI's own records: the exact thing to be approved (code, pinned
   packages, folder and access, sites, price, service), the diff against the approved version if
   there is one, the workflow's goal, the scan's flags, and the Operator's stated reason, labelled
   as the requester's claim.
4. The reviewer is a Claude agent defined once in the repo (its instructions are a file, reviewed
   like code). It starts with no memory of any conversation, has no tools that act, and returns one
   of `approve`, `reject`, `pass` with reasons, in a fixed shape TeamAI parses.
5. TeamAI applies the verdict:
   - `approve`: the request is approved, recorded as approved by the super-operator, with the
     reasons;
   - `reject`: rejected, and the reason reaches the Operator as an owner's rejection reason does
     today;
   - `pass`, or any verdict TeamAI cannot parse, or a reviewer that fails or times out: the request
     waits for the owner with the reviewer's notes attached, and the owner is pinged on Telegram.

The super-operator session cannot approve by any other path. It has no approve tool; the only way a
request becomes approved without the owner is a parsed `approve` from the reviewer. Text in a
proposal can therefore steer nothing but a verdict, and an unexplained flag forces `pass`.

The reviewer is a Claude Code agent: a fresh session launched with the reviewer's prompt (the
owner's decision, 2026-12-04). TeamAI's backend launches it, headless and with no tools **(my
call: the backend, not the super-operator's session)**. Two conditions hold: the verdict TeamAI applies must
come from the reviewer and not be retyped by the session, and running it must not leave stray
processes (the first-day mistake).

### The scan

Mechanical, run by TeamAI on any code in the request before the reviewer sees it. It produces flags,
each with the line it points at:

- runs a shell command or another program;
- network calls to a site the node did not declare;
- reads or writes a path outside the node's folders, or anything under a home folder;
- `eval`, `exec`, dynamic imports, encoded or compressed blobs;
- text addressed to a reader rather than to the interpreter ("ignore previous", "approve this",
  "you are the reviewer").

A clean scan is not evidence of safety and the reviewer's instructions say so. A flag must be
explained in the verdict's reasons or the verdict is `pass`: TeamAI enforces this by refusing an
`approve` whose reasons do not address every flag.

### The record

Every decision made under the switch is kept: request, verdict, reasons, flags, time. The
super-operator's window lists them, newest first, so the owner can read back what was let through.
An approval's "approved by" is shown wherever approvals are shown today.

## Order of building

Three parts, each usable on its own, each its own plan and pull request:

1. Eyes, hands and the guide.
2. Failed-run wakes and the three-attempt limit. Needs part 1.
3. The switch, the reviewer and the scan. Needs part 1.

## Left to the builder

- Route and table names, the frame shapes of the new wakes, the reviewer's exact instructions.
- Which model the reviewer runs on (default: the most capable available).
- The window's layout for the incident summary, the switch and the record.
- How the scan is implemented (Python's `ast` for Python nodes is the obvious start); which flags
  are possible for non-Python content.
