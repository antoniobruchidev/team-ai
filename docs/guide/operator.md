# The Operator

In TeamAI, a ComfyUI-style canvas for agentic workflows, every workflow has one **Operator** node: a resident Claude Code session that owns the graph. This page explains how it works, its modes, and how to run it as its own OS user.

## What it does

Start the Operator from its node; a terminal pane opens on the canvas (pop it out for a phone). Drag over the session's output to copy it (Claude Code selects the text itself and the pane puts it on the clipboard); the pane's `Copy all` button copies the whole transcript.

Wire values into the Operator's input ports and the session wakes on them. The run shows `waiting` until the Operator answers with `emit` or `done`. The Operator changes the graph through the `harness` MCP tools and the canvas follows live. Its skill is `.claude/skills/operator/SKILL.md`.

## Modes

The node's switch sets the mode, `edit` or `monitor`.

- In `monitor` the Operator can read and talk to you, and every write it attempts is refused by the API. The proposal tools do not exist.
- In `edit` it can change the graph.

By default the Operator runs as your OS user, so a session that deliberately reads the owner token past its deny rules becomes the owner. Running it as its own OS user (below) stops the Operator's own session from reading your token and your workflows. Even so, in `edit` it can still add a Python node (or an expression) and start a run, and that code runs as you (the backend's user), so it can read the owner token. Use `monitor` while you are away; sandboxing code nodes is planned but not built.

Restarting the backend stops the Operator; Start resumes the same conversation.

## Operator as its own OS user

`scripts/setup-operator-user.sh` (run with sudo, safe to re-run) does the following:

- creates the system user `harness-operator` (home `/var/lib/harness-operator`);
- copies your current Claude Code binary into its home;
- gives it a venv for the `harness` MCP server;
- creates `/var/lib/harness/operator` for the Operator's files (yours, group `harness-operator`, mode 2750);
- closes the repo's `workflows/`, `data/` (creating it, closed, if the backend has not run yet) and `.env` to other users;
- installs one sudo rule: you may run that copy of `claude` and `/usr/bin/kill` as `harness-operator`, without a password.

```bash
sudo scripts/setup-operator-user.sh            # --owner USER --repo PATH to override
sudo -iu harness-operator /var/lib/harness-operator/.local/bin/claude   # then /login, once
```

Add to `.env` and restart the backend:

```
HARNESS_OPERATOR_OS_USER=harness-operator
HARNESS_OPERATOR_DIR=/var/lib/harness/operator
HARNESS_OPERATOR_PYTHON=/var/lib/harness-operator/mcp-venv/bin/python
```

The first start shows Claude Code's folder trust prompt in the pane; accept it once. The Operator's status shows `os_user`. Stop hangs the session up and, after 5 s, kills the pid the session reported through the same sudo rule. After a Claude Code update, re-run the script to copy the new binary.

Set `HARNESS_OPERATOR_OS_USER` and `HARNESS_OPERATOR_DIR` together: starting the Operator with the first and not the second is refused (409), because the default Operator directory sits under your own token directory, which the Operator's user cannot read.

## Related

The Operator can notify you over Telegram, files tickets for changes to TeamAI itself, and proposes code and nodes that you approve. See the Telegram, Tickets and Approvals pages.

The Operator can also take a whole feature from brainstorm to pull request: you approve a design and a plan, and Claude builds it in the cloud. See "Building a feature with the Operator" on the Tickets page.
