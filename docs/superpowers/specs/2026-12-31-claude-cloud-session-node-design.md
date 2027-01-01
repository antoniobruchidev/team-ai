# Claude cloud session: a project list and a node

Status: **draft, on hold.** The owner asks Anthropic first (see "Before building").
Nothing here is built or published before the answer. 2026-12-31.

## Intent

The owner wants TeamAI to start a Claude session on claude.ai/code: in a repo of
their choice, with a task from a workflow, under their own Claude subscription, and
to get the result back into the workflow. A token from `claude setup-token` cannot do
this.

## What the owner decided (2026-12-31)

1. Sessions run through **one Routine per project**. The owner creates it once on
   claude.ai/code, with its repo and environment. No setup-token.
2. It is **a new node, "Claude cloud session"**. A session is not started from the
   Operator's conversation. The Operator may add the node and write its task, but
   cannot start it without approval.
3. The repos are only the projects set up this way.
4. The limits below.

## The project list

In Settings. One entry per project:

- a name, the repo, and the environment's name, typed by the owner (TeamAI cannot
  look up environments);
- the Routine's id, and its trigger token if way A below is used: write-only, stored
  like today's Routine token;
- a link to claude.ai/code, where the Routine and its environment are changed.

Setup shows the prompt to paste into the Routine, and what to choose there: no
connectors (a new Routine includes all of them), and limited network access with the
needed sites. It checks whether `main` is protected on GitHub, and warns if not or if
it cannot tell.

The Routine that `Start build` uses today stays as it is, separate from this list.

## The node

| Setting | Meaning |
|---|---|
| Project | one from the list |
| Task | text, or from a wired input |
| May produce | text only (default), a branch, or a branch and a pull request |
| Wait at most | default 1 hour |

It returns the session link, the status, Claude's final text, and the branch and pull
request if there are any.

**How it ends.** If the session finished, needs an answer, ran past the waiting time, or
may have started without TeamAI knowing, the node ends normally with that status and
the link, so the workflow can act on it. It fails only when nothing was started.

**The branch.** TeamAI makes a unique name (`claude/teamai-...`) and puts it in the task.
The session could ignore it, so a branch that is not there is reported as "not found",
not as "none was made".

**Approval.** Asked before **every** start, however the run was started: by hand, by the
Operator, or by a webhook (TeamAI has no scheduler of its own; an outside timer comes in
as a webhook). It shows the project, the repo, what the session may produce and the full
task. An earlier approval never covers a later start.

Two things in today's approvals have to change for this node:

- The approval window and the Telegram message cut long texts at 600 characters. Here
  the window shows all of it. Telegram offers `Approve` only when the whole task fits,
  otherwise a link to the page.
- A packaged workflow approves its own write steps. So this node is refused in a package.

**Limits.**

- Work goes only to a new branch whose name starts with `claude/`, never to `main`.
  TeamAI never merges.
- When the waiting time ends, the node stops waiting and says that the session may
  still be running, with its link. TeamAI has no documented way to stop a session.
- At most two sessions at once, in all of TeamAI. A third start is refused before the
  approval is asked, and the message names the two.
- A start whose outcome is unknown is not repeated by itself, because it may have
  started a session. The node says so.

**What is an instruction and what is a lock.** "Text only" and "only a `claude/`
branch" are written in the prompt; the session could ignore them. The lock is GitHub's
protection of `main`, and it does not hold for an account that may bypass it. The
guide and the setup say this in plain words.

**Untrusted text.** A task may carry text from other nodes. It reaches the session in
the block that claude.ai marks as untrusted, and the saved prompt says to do the task
in it within the limits above. The approval shows the whole text for this reason.

## Facts (Anthropic's documentation, read 2026-12-31)

- Routines are a research preview, so details may change.
- Starting one by web request takes only a text and returns the session's id and
  link. It returns no status and no result.
- At most 30 starts an hour per Routine and 100 per account.
- A session runs without asking for permissions, but may still stop with a question.
- Commits and pull requests carry the owner's GitHub name.
- Sessions count toward the plan's limits. There is no separate charge for the machine.
- The environment (setup script, variables, network) is made only on claude.ai/code.
  Its variables can be read by the session.

## Two ways to start and follow a session

| | A. The trigger token | B. The owner's own Claude Code |
|---|---|---|
| Start | web request with the Routine's token | Claude Code, signed in by the owner, starts the Routine |
| TeamAI stores | one token per project | no token |
| Status and final text | **not available** | available: it can read a run's log |
| Branch and pull request | found on GitHub by the branch name | the same |
| Tried from TeamAI | yes, for `Start build` | no |

**Way A alone cannot return the final text or the status**, which decision 2 asks for.
If Anthropic allows only A, this comes back to the owner: a smaller result, or no
node. It is not decided here. B, or A to start and B to read, meets the decision.

## Before building

1. **Anthropic's answer** to the owner's question: may TeamAI keep a Routine's trigger
   token on the owner's own computer and start it after approval; may it start the
   owner's own, unchanged Claude Code to create, start and read Routines; if neither,
   what do they recommend? The first part also covers the Routine token that TeamAI
   stores today for `Start build`. If the answer is no, that route needs its own decision.
2. **A trial of way B**, with the owner's yes, since it starts a real session: can
   TeamAI start Claude Code this way without a person at the terminal, and read the
   run's status and final text?

## Questions for the owner

1. **Dogs out.** Today its reviewer may approve free write steps for the owner, and this
   node would count as one. Recommended: only the owner in person approves a cloud session.
2. **GitHub access.** TeamAI's GitHub token is meant for one repo. To find the branch and
   pull request in another project and to check that its `main` is protected, it needs to
   read that repo. Recommended: an optional second token with read access to the projects
   only. Without it the node still works, gives the session link, and says that it could
   not check.

## Not in this design

- Making or changing environments or Routines from TeamAI, unless way B turns out to
  allow it and the owner asks for it.
- Continuing a session with more messages.
- Moving `Start build` to the project list.

## My calls

- "Text only" is the default, because it can do the least.
- Setup says it when the project's repo has no protection for `main`, but does not
  refuse the project.
- **After a restart of TeamAI** the run is interrupted, as every run is today. The start
  and its link were saved, so the owner still finds the session. It is not started again,
  and the workflow does not continue by itself.
- **Two at once** counts the sessions TeamAI is waiting for. One that ran past its
  waiting time no longer counts, because TeamAI may never learn that it ended. So more
  than two can be running then.
- **Not a tool for a model.** An LLM or agent step cannot call the node by itself; its
  text can be wired in as the task.
- A project that a workflow uses can be changed, and each approval shows what is true
  then. If it was deleted, the node fails and says so.
- The node's Routines need a prompt of their own. The one for `Start build` forbids
  `claude/` branches. Pull requests go through GitHub's REST API, as there.
- `Start build` keeps its own Routine: it pushes to a `feat/` branch, which this
  node's rule forbids.
