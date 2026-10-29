# Operator cloud build: design and plan with the Operator, build in the cloud

Status: draft for the owner's review, 2026-10-29.

## Intent

The owner wants to build big features of TeamAI itself (a node the size of the planned
Codespaces node, say) when no desktop Claude session is around: from the phone, from a
laptop, possibly with only the Operator running and no Eyeball. The Operator is the one
always there, so it should be able to do what a desktop session does before code gets
written: brainstorm with the owner, write the design, write the plan. A cloud Claude Code
session then implements the plan and opens a pull request.

Nothing gets built without the owner's explicit go, exactly as when the owner works with
a desktop Claude session: the owner approves the design, then the plan, then says go.

## Goals

- A third ticket kind, `plan`, next to `bug` and `capability`, reviewed in the existing
  Tickets window (desktop and phone) with the existing `Edit` and `Send back` loop.
- Two approval stops, each one a commit on a feature branch on GitHub:
  1. the design is approved: the backend creates the branch from `main` and commits the
     design;
  2. the plan is approved: the backend commits the plan to the same branch.
- A separate go, after the plan is committed, that starts a cloud session on that branch
  to implement the plan.
- The owner hears about it: a Telegram message when the session starts (with its link,
  when there is one) and when its pull request opens.
- After the merge, the existing ticket flow takes over: the ticket becomes `merged`, then
  closes when the merge is in the checkout, and the Operator is woken to rebuild its
  workflow with the new feature.

## Non-goals

- No GitHub issue. A new feature is not an issue; the `plan` path never opens one.
  (`bug` and `capability` tickets keep their issue path unchanged.)
- The Operator does not follow the build. It stays out until the merge wakes it, as with
  tickets today.
- No automatic merge. The owner merges, as today.
- No change to how the Operator edits workflows; this is about changes to TeamAI itself.

## Anti-goals (a failure even if it works)

- The Operator starting a build, committing to GitHub, or holding any GitHub or Anthropic
  credential. Every GitHub write and every launch is done by the backend, on a click by
  the owner.
- Text reaching `main` without a pull request.
- A build starting from a design or plan the owner has not approved in its current
  revision.

## The flow

1. **Brainstorm.** The owner talks to the Operator (voice or typing). The Operator runs
   the vendored `brainstorming` skill's conversation with the owner, then writes the
   design and files it as a `plan` ticket (stage `design`).
2. **Design review.** The owner reads it in the Tickets window. `Send back` with notes
   gets a new revision from the Operator; `Edit` changes the text directly. `Approve
   design` creates the branch and commits the design (stage becomes `design approved`).
   The Operator is woken with the approval, as it is for a returned ticket today.
3. **Plan.** The Operator writes the plan with the vendored `writing-plans` skill, against
   the committed design, and adds it to the same ticket (stage `plan`). Same review loop.
   `Approve plan` commits the plan to the branch (stage `plan approved`).
4. **Go.** `Start build` appears only now. The backend starts the cloud session on the
   branch (below). The ticket records which route ran and the session link, and becomes
   `building`.
5. **Pull request.** The session implements the plan with the vendored
   `subagent-driven-development` skill and opens the pull request from the branch to
   `main`. The backend notices the pull request (the existing poll), records it on the
   ticket and sends the owner a Telegram message.
6. **Merge.** As today: `merged`, then closed when the merge commit is in the checkout,
   and the Operator is woken with "Rebuild your workflow with it."

## The launch: Routine fire, with GitHub Actions as fallback

**Primary: a Claude Code Routine, fired over HTTP** (the owner's choice, after research):
`POST https://api.anthropic.com/v1/claude_code/routines/{routine id}/fire` with the
routine's own bearer token and a `text` body naming the branch and the plan path. The
response carries the claude.ai/code session URL; the owner can watch and step in there.
Facts from the docs (2026-10-29), to recheck while building since the API is
experimental:

- The owner creates the routine once in the claude.ai/code web UI, bound to this repo,
  and copies its token (`sk-ant-oat01-...`, shown once). It cannot be created by API.
- The routine's prompt and repo are fixed; only `text` (max 65,536 characters) varies per
  fire. The routine's prompt must tell the session to read the branch and plan path from
  the text, check out that branch, and push only to it.
- Limits: 30 fires per hour per routine, 100 per account. Billed to the subscription.
- Commits and the pull request carry the owner's GitHub identity, not Claude's app.
- `gh pr create` does not work there (the GitHub proxy blocks GraphQL); the session opens
  the pull request with `gh api repos/<owner>/<repo>/pulls`.
- The cloud environment's setup script (`scripts/cloud-setup-field.sh`) runs first, as
  for any cloud session.

Sources: code.claude.com/docs/en/routines, platform.claude.com/docs/en/api/claude-code/routines-fire,
code.claude.com/docs/en/claude-code-on-the-web, code.claude.com/docs/en/cloud-environments.

**Fallback: GitHub Actions `workflow_dispatch`** of a new workflow that checks out the
branch, runs `anthropics/claude-code-action` with a prompt naming the plan, and opens the
pull request as Claude's app. It is used when the routine is not configured or the fire
fails (my call: automatically, and the ticket and the Telegram message say which route
ran). Its job timeout must fit a big plan: the ticket workflow's 60 minutes is far too
short (GitHub-hosted runners allow up to 360). The subscription/API choice works as for
tickets.

## Owner decisions (from the brainstorm)

- The Operator never launches by itself; an explicit go from the owner, always.
- Review happens in the Tickets window, as a `plan` ticket kind.
- Design and plan are approved one at a time, each a commit on the branch; then the go.
- No GitHub issue.
- Cloud session via claude.ai/code Routine fire, with Actions as fallback.
- While building, the Operator stays out (as tickets today); the owner gets a Telegram
  message, from TeamAI or the session.

## My calls (the owner can overrule)

- The ticket shows its stage (`design`, `design approved`, `plan`, `plan approved`,
  `building`, then the existing `merged`/`closed`), and `Send back`/`Edit` work at both
  review stops.
- Branch name `feat/<slug-of-title>`; design and plan paths follow the repo's convention:
  `docs/superpowers/specs/<date>-<slug>-design.md` and
  `docs/superpowers/plans/<date>-<slug>.md`.
- The backend makes the commits through the GitHub REST API (create branch from `main`,
  put file), not through the local checkout, so the owner's working tree is never
  touched.
- The GitHub token gains `Contents: write` (branch and files) and `Actions: write`
  (dispatch); the setup page says so. The routine token is stored like the GitHub token:
  owner-only file, never shown again, never readable by the Operator's OS user.
- The `plan` kind gets its own size limit, large enough for a big plan (past plans run to
  about 61,000 characters; a design and plan together, 100,000).
- Approving a stage records the revision approved. If the text changes after approval
  (an `Edit`), the stage drops back to review and must be approved again.
- Telegram messages are fixed lines with the ticket title and link, never the design or
  plan text. They go through the backend's existing Telegram sender
  (`backend/app/operator/telegram.py`); the session holds no Telegram credential.
- **No routine configured is a normal state**: `Start build` then uses Actions only. So
  the feature ships and works before the owner creates the routine.
- **Fallback only on a definite failure**: no routine configured, a refused connection,
  or a 4xx answer. A timeout or a 5xx may mean the session started anyway, so the backend
  does not fall back: the ticket shows "launch unknown" with the error, and a manual
  `Start via Actions` button, so the owner decides after checking claude.ai/code. This
  rules out two builds on one branch from an automatic retry.
- **After `building`**: no timeout. If no pull request appears, the owner can press
  `Start build` again (same branch, same approved commit) or `Dismiss`. A pull request
  closed without merging uses the existing `pr_closed_unmerged` handling, and
  `Start build` is offered again.
- **Edits and approvals**: an `Edit` or a new revision of the design after it was
  approved returns the ticket to design review and drops a plan approval too, since the
  plan argues from the design. An edit of the plan after its approval returns it to plan
  review. Re-approving commits the new text as a new commit on the same branch. Edits are
  refused while `building`. `Start build` sends the commit sha the plan approval made,
  and the backend refuses to launch if the branch head is not that sha.
- **The Operator works from the ticket**: the design body stays in the ticket after it is
  committed, and the wake at `design approved` carries it, so the Operator writes the
  plan without any GitHub access.
- **Branch name** is fixed at the first approval from the title then; a later title
  change does not rename it. If `feat/<slug>` exists already, `-2`, `-3`, ... is added.
- **Finding the pull request**: plan tickets have no issue, so the poll finds the pull
  request by head branch.
- The Operator's ticket tools must accept documents the size of the `plan` limit; if they
  cannot today, the plan includes that change.

## Constraints

- Everything that holds today for tickets holds: the ticket is untrusted text written by
  the Operator; the owner reads it before approving; the GitHub path is refused while the
  Operator runs as the owner's OS user (`exposed`).
- `main` is protected; the session never pushes to it.
- The cloud session has no Eyeball; per `CLAUDE.md` it lists UI claims in commit bodies.
- Tests only through `scripts/test.sh` and `scripts/test-web.sh`.

## Left to the builder

- Ticket file format changes for stages and the two documents (one ticket file with both,
  or the design and plan as separate bodies), keeping format-2 tickets readable.
- The routine's fixed prompt text, and the exact `text` sent per fire.
- How the backend detects the session's pull request (by head branch) and how it records
  a failed fire before falling back.
- The Operator skill section that teaches the plan-ticket flow.
- Setup docs: creating the routine, its token, the extra GitHub permissions, the new
  Actions workflow.
