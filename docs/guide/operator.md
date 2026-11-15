# The Operator

In TeamAI, a ComfyUI-style canvas for agentic workflows, every workflow has one **Operator** node: a resident Claude Code session that owns the graph. This page explains how it works, its modes, and how to run it as its own OS user.

## What it does

Start the Operator from its node; a terminal pane opens on the canvas (pop it out for a phone). Drag over the session's output to copy it (Claude Code selects the text itself and the pane puts it on the clipboard); the pane's `Copy all` button copies the whole transcript.

Wire values into the Operator's input ports and the session wakes on them. The run shows `waiting` until the Operator answers with `emit` or `done`. The Operator changes the graph through the `harness` MCP tools and the canvas follows live. Its skill is `.claude/skills/operator/SKILL.md`.

When the Operator starts or restarts, wakes wait about 8 seconds before reaching it, so that a session still starting does not drop them; a wake waiting from before a restart, such as a ticket going live, arrives then.

## Modes

The node's switch sets the mode, `edit` or `monitor`.

- In `monitor` the Operator can read and talk to you, and every write it attempts is refused by the API. The proposal tools do not exist.
- In `edit` it can change the graph.

By default the Operator runs as your OS user, so a session that deliberately reads the owner token past its deny rules becomes the owner. Running it as its own OS user (below) stops the Operator's own session from reading your token and your workflows. Even so, in `edit` it can still add a Python node and start a run, but approved code runs in the sandbox: it cannot read the owner token, your home folder or the repo, and sees only the Storage nodes wired to it. It has no network unless you approved `network` (and `lan` for the home network). Use `monitor` while you are away; the sandbox shares the kernel, so it is not a guarantee.

Restarting the backend stops the Operator; Start resumes the same conversation.

## Operator as its own OS user

`scripts/setup-operator-user.sh` (run with sudo, safe to re-run) does the following:

- creates the system user `harness-operator` (home `/var/lib/harness-operator`, mode 700, closed to everyone else);
- copies your current Claude Code binary into its home;
- gives it a venv for the `harness` MCP server;
- creates `/var/lib/harness/operator` for the Operator's files (yours, group `harness-operator`, mode 2750);
- creates `/var/lib/harness/repos` for the Operator's own git repos (the Operator's, group `harness-operator`, mode 2750), adds your user to that group, and gives the Operator a git name and email;
- closes the repo's `workflows/`, `data/` (creating it, closed, if the backend has not run yet) and `.env` to other users;
- installs two sudo rules: you may run that copy of `claude` and `/usr/bin/kill` as `harness-operator`, and `git-upload-pack` as `harness-operator`, without a password.

```bash
sudo scripts/setup-operator-user.sh            # --owner USER --repo PATH to override
sudo -iu harness-operator /var/lib/harness-operator/.local/bin/claude   # then /login, once
```

Add to `.env` and restart the backend:

```
HARNESS_OPERATOR_OS_USER=harness-operator
HARNESS_OPERATOR_DIR=/var/lib/harness/operator
HARNESS_OPERATOR_PYTHON=/var/lib/harness-operator/mcp-venv/bin/python
HARNESS_OPERATOR_REPOS=/var/lib/harness/repos
```

The first start shows Claude Code's folder trust prompt in the pane; accept it once. The Operator's status shows `os_user`. Stop hangs the session up and, after 5 s, kills the pid the session reported through the same sudo rule. After a Claude Code update, re-run the script to copy the new binary.

Set `HARNESS_OPERATOR_OS_USER` and `HARNESS_OPERATOR_DIR` together: starting the Operator with the first and not the second is refused (409), because the default Operator directory sits under your own token directory, which the Operator's user cannot read.

### The Operator's own repos

Ask the Operator for a project and it creates a git repo for it in `/var/lib/harness/repos`, one per project, and commits as it works. The repos stay on this machine: no GitHub, no remote. After the script, log out and back in (or run `newgrp harness-operator`) so your group membership applies. Then you can browse the folder, and clone a repo into your own storage:

```bash
git clone --upload-pack='sudo -n -u harness-operator git-upload-pack' \
  -c remote.origin.uploadpack='sudo -n -u harness-operator git-upload-pack' \
  file:///var/lib/harness/repos/<name> ~/<where you keep it>
```

The clone saves that command, so a later `git pull` needs nothing extra. `scripts/clone-operator-repo.sh` does the same for you: it lists the Operator's repos, asks which one, and clones it into `/media/dev/operator-repos/<name>`; run it again with the same name to pull. A change you want goes to the Operator as a request; only the Operator writes in its repos.

Why not `git config safe.directory`: git refuses to clone a repo another user owns because such a repo can run code as you on clone or pull (CVE-2024-32004). `safe.directory` would switch that off for repos the Operator wrote, and the Operator reads the web. Through the sudo rule, git reads the repo as the Operator, so nothing in it runs as you.

The Operator has no sudo rights. Every sudo rule here lets you run one command as the Operator, never the reverse, and your group membership gives the Operator nothing of yours.

A repo's content is still written by the Operator. Running its scripts or installing its dependencies in your clone runs that code as you: read it first.

## Related

The Operator can notify you over Telegram, files tickets for changes to TeamAI itself, and proposes code and nodes that you approve. See the Telegram, Tickets and Approvals pages.

The Operator can also take a whole feature from brainstorm to pull request: you approve a design and a plan, and Claude builds it in the cloud. See "Building a feature with the Operator" on the Tickets page.
