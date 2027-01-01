# Codespace node: run and preview a branch, and a third build route

Status: draft for the owner's review, 2026-10-29.

> **Partly replaced on 2026-12-31.** The owner decided against the Codespace build route
> and the saved Claude token; see
> [the removal design](2026-12-31-remove-codespace-build-design.md). The node and
> `Preview` stay. The text below is history: where it calls the token "owner's decision",
> under a heading that says "my calls", the owner has now decided against it.

## Intent

Today every TeamAI node runs on the owner's machine. Two things are missing:

1. **Trying a branch away from the desk.** The Operator's cloud build ends in a pull
   request, but trying the feature means pulling the branch onto the owner's machine
   and restarting TeamAI. From the phone the owner can only read the diff, and the
   eyeball checks wait for the desk. The branch was also written by an agent from a
   plan the Operator drafted, so the safe order is to run it on a throwaway machine
   before it touches the owner's checkout.
2. **A second place to run a build.** `Start build` runs on claude.ai/code (the
   Routine) or GitHub Actions. A GitHub Codespace is a third: a Linux machine GitHub
   runs for the owner, with the repo checked out, the owner's own setup, no network
   allowlist and a port the owner can open in a browser.

The owner wants both from one node.

## Facts that shape the design

- In a Codespace, Claude Code is an ordinary CLI session logged in with the owner's
  subscription. It draws on the subscription allowance, never on claude.ai/code
  cloud-session credits, and GitHub bills the machine hours beyond the account's
  monthly free quota. So the build route is a choice the owner makes, never a
  default.
- The REST API creates, reads, stops and deletes Codespaces
  (`POST /repos/{owner}/{repo}/codespaces` with `ref`, `machine`, `devcontainer_path`,
  `idle_timeout_minutes`, `retention_period_minutes` from 0 to 43200, `display_name`;
  `GET`/`POST .../stop`/`DELETE /user/codespaces/{name}`). There is **no REST
  endpoint to run a command inside one**: commands go through
  `gh codespace ssh -c <name> -- <command>`, which needs an SSH server in the
  container (the devcontainer `sshd` feature).
- A forwarded port is served at `https://<name>-<port>.app.github.dev`. A private port
  needs the viewer signed in to GitHub in that browser (an auth cookie, 3 hours); a
  public one needs nothing and reverts to private on restart.
- The fine-grained token permission names for Codespaces (and whether the lifecycle
  calls need a separate permission) are not on the REST page: confirm them while
  building and put the exact names in the setup docs.
- Every Codespace of a repo receives that repo's Codespaces secrets, and its own
  `GITHUB_TOKEN` carries the owner's access to the repo.

Sources: docs.github.com/en/rest/codespaces/codespaces,
docs.github.com/en/codespaces/developing-in-a-codespace/forwarding-ports-in-your-codespace,
the `gh codespace ssh` manual.

## Goals

- A builtin `Codespace` node a workflow can use: start a Codespace on a repo and a
  branch, run commands in it, return their output, optionally forward one port and
  return its link, then delete the Codespace.
- A `Preview` button on a plan ticket whose pull request is open: it starts a
  Codespace on the branch, runs the tests and TeamAI there, and sends the owner the
  link (Telegram and the ticket).
- A third `Start build` route, `Codespace`, picked explicitly by the owner in the
  build dialog, that runs the same build as the Routine on a Codespace with the same
  guarantees.
- A repo devcontainer so a Codespace boots with TeamAI's toolchain.

## Non-goals

- Not a general remote dev environment UI (no terminal or editor in TeamAI; the
  owner can open the Codespace on github.com for that).
- No automatic choice of the Codespace build route, and no fallback into it.
- No Codespace for the Operator's own session: the Operator stays on the owner's
  machine.

## Anti-goals (a failure even if it works)

- A Codespace left running or kept after its job ends, billing the owner.
- The Operator creating a Codespace, or holding the token that does.
- A Claude credential inside a Codespace that runs unreviewed branch code for a
  preview.
- A build on the Codespace route that starts from anything but the approved commit,
  or pushes anywhere but its own branch.

## The node

A builtin node, `codespace`, with `effect: write`: every run waits for the owner's
approval like any write step (see `docs/guide/approvals.md`), because it spends the
owner's GitHub hours and runs code under the owner's GitHub account.

Settings (my calls on names and defaults):

- `repo`: `owner/name`, default this repo.
- `ref`: branch or commit; may come from an input port.
- `commands`: a list of shell commands, run in order in the checkout; the run stops
  at the first non-zero exit.
- `serve`: an optional command that keeps running (a dev server) after `commands`.
- `port`: an optional port to forward; private by default, `public: true` only if
  the owner sets it on the node.
- `time_limit_minutes`: default 60, maximum 360. When it passes the Codespace is
  deleted, whatever is running.
- `machine`: default the 2-core machine.
- `keep`: default false. True leaves the Codespace for the owner to delete; the
  node's output says so and the time limit still stops it.

Output: `{status, codespace, results: [{command, exit_code, output_tail}], url}`,
with `output_tail` cut to the last 8,000 characters per command (my call).

## Preview of a plan ticket

- `Preview` appears on a plan ticket while its pull request is open.
- It starts a Codespace on the branch (my call: at its head, and the ticket shows that
  commit, so the owner knows what they are looking at), runs `scripts/test.sh` and
  `scripts/test-web.sh`, then starts the backend on 7440 and Vite on 7441, and
  forwards 7441, private.
- The owner gets "Preview ready for ticket {id}: {url}" by Telegram and the link on
  the ticket. The page needs the phone's browser signed in to GitHub.
- The test results show on the ticket whether they pass or fail; the preview starts
  either way (my call: a failing test is information, not a reason to hide the app).
- `Stop preview` deletes the Codespace. It is also deleted when the pull request
  merges or closes, and at the time limit (default 60 minutes).
- One preview per ticket at a time; pressing `Preview` again while one runs shows
  the existing link.

## The Codespace build route

- The build dialog offers `Codespace` next to the automatic route. Only an explicit
  pick uses it, and the dialog says it draws on the subscription allowance and
  GitHub hours.
- The backend starts a Codespace on the branch, checks that `HEAD` is the approved
  plan commit (refusing to launch otherwise), and starts Claude Code there detached,
  so the build does not depend on the backend staying connected. The prompt is the
  Routine prompt (`docs/guide/routine-prompt.md`) with the fire text appended in
  place of the payload block.
- Tool fencing as in `.github/workflows/claude-build.yml`: push only to that branch,
  no edits under `.github/`.
- The ticket records the route `codespace` and links the Codespace's page on
  github.com. Telegram messages as for the other routes.
- The Codespace is deleted when the pull request opens, at a hard limit of 360
  minutes, or by `Dismiss`. A run that ends without a pull request leaves the ticket
  `building`, as today.

## Credentials (my calls; the owner should check these)

- The backend creates and deletes Codespaces with the GitHub token, which gains the
  Codespaces permissions. The Operator never holds it; the GitHub path stays refused
  while the Operator runs as the owner's OS user (`exposed`).
- **No Claude credential as a Codespaces secret.** Repo Codespaces secrets reach every
  Codespace, including a preview of agent-written code. Instead the backend stores
  `CLAUDE_CODE_OAUTH_TOKEN` owner-only, like the GitHub token, and
  passes it only into the build route's Claude process. A preview Codespace has no
  Claude credential.
- **Push access (owner's decision).** A Codespace's own `GITHUB_TOKEN`, made by
  GitHub and not narrowable by TeamAI, carries the owner's write access, so code in
  it can push to any branch but `main` and change `.github/` there. Accepted for
  builds, which must push their branch: the `main` ruleset and code owners are the
  boundary, as for the Routine and Actions routes. Previews start their tests and
  TeamAI with no push credential (no `GITHUB_TOKEN` in their environment, git's
  credential helper off), which stops a plain `git push` from agent-written code.
  The docs say this is not a boundary: determined code could still find the token.
- **Claude credential (owner's decision).** The build route uses the owner's
  subscription through a token made only for this route with `claude setup-token`,
  separate from the Actions secret, so it can be revoked alone. The backend stores it
  owner-only; it never enters a preview, never touches disk, and enters a build only
  after the commit check.

## Never left billing

- Every Codespace TeamAI creates gets `display_name` `teamai-<job>` and a
  `retention_period_minutes` so GitHub deletes it after it idles, even if the backend
  is down.
- The backend records each Codespace it created and deletes it at the end of its job.
  At startup it deletes the recorded ones whose job is over. It never touches a
  Codespace it did not create.
- At most two TeamAI Codespaces at once (my call); a third start is refused with a
  message naming the running ones.

## The devcontainer

`.devcontainer/devcontainer.json`: Python 3.13, Node 22, the `sshd` feature, and a
post-create step that runs what `scripts/cloud-setup.sh` runs. Ports 7440 and 7441
declared. The machine needs the same 3 GB test cap the scripts already enforce.

## Details settled before planning (my calls)

- **Claude credential on the build route.** `claude setup-token` makes a token meant
  for non-interactive use (the Actions route already uses it). The backend sends it
  over the ssh session's stdin into the environment of the detached Claude process
  only: never on a command line, never written to disk, never into a preview.
  It is passed only after the `HEAD` check passes. The build agent's own shell can
  read it, exactly as on the Actions route.
- **Inputs and the shell.** `repo` and `ref` are checked by pattern (the ref rules the
  tickets already use) and passed as arguments, never pasted into a shell string.
  `commands`, `serve` and `port` are part of the node's saved settings: an Operator
  edit to them counts as code the Operator wrote, so the node refuses to run until
  the owner approves it (as for a Python node). The run-time approval card shows repo,
  ref, the commands, the port and its visibility, the machine and the time limit.
- **Which commit runs.** A build Codespace is created on the branch; the `HEAD` check
  runs before any Claude credential enters it, and a mismatch deletes it. Code that
  ran before the check (the devcontainer's post-create step) ran on a machine with no
  Claude credential. A preview runs the branch head and the ticket shows that commit.
- **Ending, stuck runs and restarts.** The existing poll that follows a building plan
  ticket by branch already sees its pull request open; that is when the build
  Codespace is deleted, and when a preview is deleted after a merge or close. The
  Codespace name is stored in the ticket header (build and preview) or in the run
  store (node runs), so a restarted backend finds and deletes what it made. A build
  that hits 360 minutes without a pull request: the Codespace is deleted, the ticket
  stays `building` with the note "Codespace build ended without a pull request", and
  `Start build` is offered as today.
- **Idle and retention.** GitHub stops an idle Codespace after at most 240 minutes,
  less than a 360-minute build; the builder keeps a long build active (or detects the
  stop and reports it as above). `retention_period_minutes` is set to the smallest
  useful value so a stopped Codespace is deleted by GitHub even if the backend is
  gone. The "at most two" limit is taken under a lock before the create call.
- **The preview's TeamAI.** It starts with an empty data directory and the shipped
  workflows, no GitHub token, no Telegram, no Routine, no Operator credentials: a
  preview Codespace holds no TeamAI secret at all. Only 7441 is forwarded; Vite already
  proxies `/api` to the backend and needs `app.github.dev` in its allowed hosts. The
  private port means only the owner's signed-in GitHub account reaches it, so the
  preview treats its visitor as the owner.
- **The preview link's domain.** A preview link is `https://<codespace>-7441.app.github.dev`,
  which three places must accept and no others. The link lists only accept
  `https://github.com/` and `https://claude.ai/` today: `GitHubLink` in
  `frontend/src/components/Tickets.tsx`, and the URL checks in
  `backend/app/store/tickets.py` (`session_url` and the github.com check). In the
  preview Codespace, Vite's allowed hosts need `.app.github.dev`. The backend builds
  the link itself from the Codespace name the create call returned, and the ticket
  accepts only that exact shape (`^https://[a-z0-9-]+-7441\.app\.github\.dev/?$`) for
  a Codespace the ticket recorded, never any `app.github.dev` URL. A Codespace's own
  page stays on `https://github.com/codespaces/...`, already accepted.
- **Token permissions.** If a fine-grained token cannot manage Codespaces on a
  user-owned repo, the setup uses a second token (classic, `codespace` scope) stored
  owner-only beside the GitHub token and used only for Codespace calls. `gh` is a
  setup requirement on the backend host; tests use a fake `gh` and a fake GitHub API
  and never create a real Codespace.
- **Machines and failures.** 2-core for previews and node runs, 4-core for builds.
  The post-create step is `scripts/cloud-setup.sh`, which already runs in cloud
  sessions (no GPU parts). A Codespace not available within 10 minutes (quota,
  machine type) is deleted and the error shows on the ticket or node card.
- **Output.** Telegram lines are fixed text with the ticket id and the link. Test
  results on a ticket are a pass/fail line per suite. Node output tails are stored
  in the run history like any node output; no credential is in a node or preview
  Codespace to leak.
- **Testing.** Fakes in the suite; a real Codespace run is a manual check by the owner
  on their machine, listed as an eyeball task.

## Constraints

- Everything that holds for tickets and builds today holds here (owner-only routes,
  `exposed` refusal, approved commit, no push to `main`).
- Tests only through `scripts/test.sh` and `scripts/test-web.sh`.
- Port 8000 is not used.

## Left to the builder

- How the backend runs `gh codespace ssh` (a `gh` binary on the host, given the token
  through the environment), or another supported way to run commands, and how it
  waits for the Codespace to become available.
- How the detached build reports that it has ended, and how activity is kept up so
  the idle timeout does not stop a long build.
- The exact fine-grained permissions, and the setup page (token, devcontainer, free
  quota, the GitHub sign-in a private preview needs).
- How the node shows progress on its card while the Codespace starts (minutes).
