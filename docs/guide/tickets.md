# Tickets

TeamAI is a ComfyUI-style canvas for agentic workflows. Each workflow has an Operator, a resident Claude Code session. When the Operator hits something only a change to TeamAI itself can fix, it files a ticket. This page covers how tickets work and how you can send one on to Claude.

## Filing and reading

The Operator files a ticket (`file_ticket`) to report a bug in TeamAI (`bug`) or an ability no library node can give (`capability`). Filing makes nothing happen; you read it. The backend writes each one as a numbered markdown file (`0001.md`, ...) into the folder named by `HARNESS_TICKETS_DIR`. That folder is outside the repo, is not in git, and is private to you (mode 700), and the Operator's OS user cannot read it. The `Tickets` badge next to `Proposals` in the top bar shows the open count and opens a window: open tickets first, and a click renders one as markdown.

A ticket is an untrusted report written by the Operator. Read it yourself before you hand one to a coding session.

## Sending tickets to Claude

In the Tickets window:

- **Edit** changes the ticket text; each edit is a new revision.
- **Send back** returns the ticket to the Operator with your notes, and the Operator revises it.
- **Send to Claude** opens a GitHub issue on this repo, labelled `claude:subscription` or `claude:api` by the switch in the confirmation. The `claude.yml` workflow runs Claude Code on the issue, on a `claude/issue-<n>-...` branch, and the session opens the pull request that closes the issue itself, with `gh pr create`. The pull request's author is then Claude's GitHub app, not you, so you can approve it. The ticket shows the issue link and becomes `sent`.
- **Dismiss** closes the ticket with a reason you write. It works on a `sent` ticket too, for example when its pull request was closed without merging.
- A merged pull request marks the ticket `merged` (checked every 5 minutes and when the window opens). When the merge commit is in the checkout the backend started from, the ticket closes and its Operator is woken with "Rebuild your workflow with it." Pull `main` and restart the backend. `dev.sh` reloads the backend only when a backend file changes, so after a pull that changes only the frontend or the docs, restart the backend yourself before the ticket can close.

## Setup for Send to Claude, once

1. Run the Operator as its own OS user (`scripts/setup-operator-user.sh`; see the Operator page). Until you do, the Operator's Bash could read the GitHub token and post to GitHub without your review, so the GitHub dialog refuses a token and Send is refused.
2. GitHub Pro on your account (branch protection on a private repo needs it).
3. Branch protection on `main`: changes only through a pull request with your approving review, require review from code owners, no force pushes, and only one bypass: the repository admin role, for pull requests only (so you can merge your own pull requests without a second reviewer, but nobody pushes to `main` directly), with no app or bot on the bypass list. `.github/CODEOWNERS` makes `.github/` yours to review. TeamAI does not verify any of this, so check it yourself: the session is told never to push to `main`, and protection is what enforces it.
4. Install Claude's GitHub app on the repo (`/install-github-app` in Claude Code). The session opens its pull request as that app.
5. The labels `claude:subscription` and `claude:api` on the repository (Issues → Labels → New label, or `gh label create claude:subscription` and `gh label create claude:api`). Without them GitHub drops the label when the backend opens the issue, the backend refuses with "GitHub dropped the label ...", and `claude.yml` never runs. A recreated repository starts without them.
6. Actions secrets for the choices you use: `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`, bills your subscription) and/or `ANTHROPIC_API_KEY` (billed per use). A run without its secret fails on GitHub and the ticket stays `sent`, with the issue link to look at.
7. A fine-grained personal access token for this repo only, with Issues read/write and Pull requests read. Enter it in the GitHub dialog; it is stored owner-only and never shown again.

A crash between GitHub creating the issue and the backend recording it can leave the ticket `open`; sending it again would then make a second issue.

## Building a feature with the Operator

Besides bugs and missing abilities, a ticket can carry a whole feature. This kind of ticket is a `plan` ticket. Claude builds the feature in the cloud, on its own branch, and opens a pull request. You approve twice: once for the design, once for the plan.

### The flow

1. You brainstorm the feature with the Operator.
2. The Operator files a plan ticket at stage `design`. Read it. Use `Edit` or `Send back` until you like it.
3. `Approve design` asks you to confirm. The confirmation shows the file path and the branch. The backend then commits the design on a new branch (status `committing`, shown as "Working…").
4. The ticket moves to stage `plan`. The Operator writes the plan; you read it, edit it or send it back. `Reopen design` goes back to the design stage.
5. `Approve plan` commits the plan on the same branch. The ticket is now `approved` and shows `Start build`.
6. `Start build` asks the cloud to run the plan (status `launching`, shown as "Working…"). When the session starts, the ticket is `building` and shows the session link (for the Actions route, the workflow's Actions page). Telegram sends "Build started for ticket {id}: {title}" with the link.
7. The session works on the branch and opens a pull request. Telegram sends "Pull request ready for ticket {id}: {title}" with the link. The ticket shows the pull request link. The pull request lists the UI claims you must check by eye.
8. You review and merge the pull request. The ticket becomes `merged`. When the merge commit is in your checkout, the ticket closes and the Operator is woken, as for any other ticket. Pull `main` and restart the backend first.

`Start build` is refused if the branch head is no longer the approved plan commit. Something changed the branch after you approved. Look at it, then dismiss the ticket, or reopen the design if the ticket is still `approved`.

`Approve design` and `Approve plan` are refused the same way when the branch moved since the last approval, that is, when its head is no longer the last commit the backend made there. The ticket goes back to `open`.

### Preview and the Codespace route

A plan ticket with an open pull request shows `Preview`. It starts the pull request's branch in a GitHub Codespace, runs both test suites there and serves a throwaway TeamAI. The ticket shows `Open preview`, the commit and the test result; the phone's browser must be signed in to GitHub. `Stop preview` deletes the Codespace. In `Start build`, the `Codespace` choice runs the build in a Codespace instead of the Routine or Actions. It draws on your subscription allowance and on GitHub Codespaces hours, and it never falls back to another route. Setup, costs and cleanup are on the [Codespaces](codespaces.md) page.

### Statuses and buttons

- `open`, at stage `design` or `plan`: `Edit`, `Send back`, `Approve design` or `Approve plan`. At the plan stage there is also `Reopen design`.
- `returned`: sent back, waiting for the Operator to revise it. Only `Dismiss`.
- `committing`: the backend is writing the commit. Wait.
- `approved`: `Start build`, `Edit`, `Reopen design`.
- `launching`: the backend is asking the cloud to start. Wait.
- `building`: the session is running. `Start build` is offered again, in case the session died.
  After a pull request is closed without merging, the branch has moved, so `Start build` is refused: dismiss the ticket and have the Operator file a new one. `Start build` again is only for a session that died before it pushed anything.
- `launch_unknown`: see below. The button is `Start via Actions`.
- `merged`, then `closed`: done.

`Dismiss` works while the ticket is open, returned, approved, building or `launch_unknown`.

### When the launch is unknown

The backend first tries the Routine (see setup below). It falls back to GitHub Actions on its own only when the Routine definitely refused: it is not set up, the connection was refused, or the answer was a 4xx error.

If the request timed out or the answer was a 5xx error, the backend cannot tell whether a session started. The ticket becomes `launch_unknown`. Check claude.ai/code for a session on the branch before you press anything. Pressing `Start via Actions` when a session is already running gives you two builds on one branch.

`Start via Actions` opens the build dialog with the auth switch (subscription or API), as `Send to Claude` does.

### The Actions fallback

The `claude-build.yml` workflow runs the same build in GitHub Actions. It has a timeout of 360 minutes. The session may push only its own branch and may not edit `.github`. The job stops before Claude runs unless the branch head is the approved plan commit. A workflow dispatch runs the workflow file from `main`, so this fallback works only once the feature is merged into `main`.

It uses the same `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY` secrets as `Send to Claude`.

### Setup, once

1. The GitHub token (the GitHub dialog) needs two more permissions on this repo: **Contents: read and write** and **Actions: read and write**. Create a new token or edit the old one, then enter it again.
2. Have the `CLAUDE_CODE_OAUTH_TOKEN` and/or `ANTHROPIC_API_KEY` Actions secrets from the `Send to Claude` setup.
3. Create the Routine at claude.ai/code/routines (now called a scheduled task) with an **API** trigger only. Under **Advanced settings**, pick the repo `team-ai` and the cloud environment that has the setup script. Paste the prompt from [The Routine prompt](routine-prompt.md) exactly. The fire text arrives in a `<routine-fire-payload>` block, and the session acts on it only because that prompt names the block. Copy the token from the **API token** dialog as soon as you click **Create**: it is shown once.
4. Copy the routine's id (`trig_...`) and its token. Press `Routine` in the top bar, beside `GitHub`, and enter both. The token is stored owner-only and never shown again; `Forget` clears it.

The Routine API is experimental. If a fire is refused, the build falls back to Actions.

## Closing by hand

To close a ticket yourself, edit its file: set `status: closed` and `closed_by: <commit>`.
