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
5. Actions secrets for the choices you use: `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`, bills your subscription) and/or `ANTHROPIC_API_KEY` (billed per use). A run without its secret fails on GitHub and the ticket stays `sent`, with the issue link to look at.
6. A fine-grained personal access token for this repo only, with Issues read/write and Pull requests read. Enter it in the GitHub dialog; it is stored owner-only and never shown again.

A crash between GitHub creating the issue and the backend recording it can leave the ticket `open`; sending it again would then make a second issue.

## Closing by hand

To close a ticket yourself, edit its file: set `status: closed` and `closed_by: <commit>`.
