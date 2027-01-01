# The Operator

In TeamAI, a ComfyUI-style canvas for agentic workflows, every workflow has one **Operator** node: a resident agent session (Claude Code, OpenCode or Codex) that owns the graph. This page explains how it works, its modes, and how to set up its own OS user, which every Operator needs.

## What it does

Start the Operator from its node; a terminal pane opens on the canvas (pop it out for a phone). Drag over the session's output to copy it (Claude Code selects the text itself and the pane puts it on the clipboard); the pane's `Copy all` button copies the whole transcript.

Wire values into the Operator's input ports and the session wakes on them. The run shows `waiting` until the Operator answers with `emit` or `done`. The Operator changes the graph through the `harness` MCP tools and the canvas follows live. Its skill is `.claude/skills/operator/SKILL.md`.

When a Claude Code Operator starts or restarts, wakes wait about 8 seconds before reaching it, so that a session still starting does not drop them; a wake waiting from before a restart, such as a ticket going live, arrives then. An OpenCode Operator needs no startup wait: its wakes are pushed to it as messages at once.

## Choosing the agent

A workflow's Operator is Claude Code by default. `HARNESS_DEFAULT_OPERATOR_AGENT` in `.env` (`claude_code`, `opencode` or `codex`), read when TeamAI starts, changes that default, for example to `codex` on a machine set up with Codex alone. It applies to workflows whose settings were never saved; the others keep the agent they have. To use OpenCode instead, stop the Operator and, on the Operator node, set **Agent** to `OpenCode`, then **Model** as `provider/model`, for example `openai/gpt-5.4-mini`. The Agent select is locked while the Operator runs.

- **The key.** Paste the provider's key in Settings → Models (see `docs/guide/settings.md`), or put it in `.env` under that provider's `api_key_env` (`OPENAI_API_KEY` for `openai`). A saved key wins over `.env`. Start is refused with "add a key for openai in Settings → Models" when a provider that needs a key has neither. With no model chosen, Start is refused with "choose a model for OpenCode (provider/model)". The key is read by the backend and never reaches OpenCode.
- **Suggestions.** The Model field suggests the models in Settings → Models whose provider has a key (saved or in `.env`) or is local. To see another model suggested, add its key, or add the model there with its price.
- **Pushed wakes.** An OpenCode Operator receives wakes as messages that start with `[harness wake]`; its pane shows them as `◈ harness wake: ...`. They need no startup wait.
- **A cheaper model** may follow the Operator skill less well: it may miss an `emit` or `done`, or build a poorer graph. Try a stronger model before blaming the workflow.
- **Resuming.** Each agent resumes its own last conversation. Switch from OpenCode back to Claude Code and Start shows the old Claude conversation.
- **Phone.** Menus and choice buttons on the phone are Claude Code only. Voice works for every agent.
- **Installing OpenCode.** Version 2.3.0 is the one TeamAI is built against: `npm i -g @opencode/cli@2.3.0`, or the official installer pinned to 2.3.0.

The OpenCode Operator runs as the Operator's OS user (`harness-operator`, set up below), and its tools run as that user too, but it never holds the provider key. The backend runs a loopback-only key proxy and adds the key to each request. At each Start the Operator gets a random token for `http://127.0.0.1:<port>/p/<provider>`; the token is revoked at Stop and allows one provider and one model, the one on the Operator node. A **local** provider is reached directly, with no key, no proxy and no cap. A provider is local when its address host is `localhost`, a loopback address, a private address (10/8, 172.16/12, 192.168/16 or fc00::/7), or a name ending in `.local`, `.lan` or `.internal`. Any other provider needs a key and goes through the key proxy, whether or not it has an `api_key_env`.

- **What the proxy allows.** Anthropic `messages` and `models`, and OpenAI-style `chat/completions`, `responses` and `models`. Anything else (embeddings, images, audio, files, batches) is refused with "not allowed through the Operator proxy".
- **The cap.** The **Cap per Start ($)** field on the Operator node applies to OpenCode only and can be edited only while the Operator is stopped. The default is 5.00; empty means no cap. Spend is counted from each response's usage, priced with the model's prices in Settings → Models (stored in `config/models.yaml` and `config/local-models.yaml`). At the cap, requests are refused with "spending cap of $X for this Start reached: Stop and Start again to reset." A request already running finishes, and several requests in flight at once can each pass the check, so spend can go over the cap by the requests that were already running. Cached input is counted at the model's cache prices; a model with no cache price set counts it at the full input price, so the count can run above the provider's bill. A cap of 0 refuses every request.
- **No price.** With a cap set, Start refuses a model that has no price: "add a price for this model in Settings → Models, or clear the cap." Add the price in Settings → Models, or on the Operator node itself while the Operator is stopped, or clear the cap. A price edit applies at the next Start; a running Operator keeps its prices until then.
- **What remains.** While it runs, the Operator can still spend through its token, up to the cap. Keep a spending cap at the provider too.

### Codex

To use Codex, stop the Operator and set **Agent** to `Codex`. **Model** is optional; empty means Codex's own default.

- **The login.** Codex uses the ChatGPT login of `harness-operator`, made once and shared by every workflow, the same way Claude Code's login is:

  ```bash
  sudo scripts/setup-operator-user.sh --codex $(command -v codex)
  sudo -iu harness-operator /var/lib/harness-operator/.local/bin/codex login --device-auth
  ```

  Without it, Start is refused with "Codex isn't signed in: run sudo -iu harness-operator /var/lib/harness-operator/.local/bin/codex login --device-auth". The backend never reads or copies that login.
- **The version.** TeamAI is built against Codex `0.169` (`npm i -g @openai/codex@0.169`). Any other minor version is refused at Start with the command to install the right one. On a Mac only the versions that were checked there are taken, by the setup script and at Start: `scripts/macos/codex-checked.txt` lists them.
- **The pane** is Codex's own terminal, connected to a Codex server that runs as `harness-operator`; you can type into it as usual.
- **Pushed wakes.** A wake arrives as a new turn when Codex is idle, and is added to the running turn when it is busy. Only Codex's answers are posted to the replies list, not its progress lines.
- **The allowance.** When your ChatGPT plan's allowance runs out, Codex shows its own message in the pane, and the wake that hit it is not retried. It counts as delivered.
- **Monitor mode** runs Codex in its read-only sandbox, so it never asks to approve anything. On a machine where Codex's sandbox does not work, set `HARNESS_CODEX_SANDBOX_OK=false` in `.env`: `edit` then runs without the sandbox and `monitor` is refused with "Codex's sandbox does not work on this machine: use edit mode or another agent." With the sandbox off, `edit` has none of the sandbox's denies: the tokens and tickets dirs are not denied and `workflows` is not read-only, so only the API's own refusals remain.

## Modes

The node's switch sets the mode, `edit` or `monitor`.

- In `monitor` the Operator can read and talk to you, and every write it attempts is refused by the API. The proposal tools do not exist.
- In `edit` it can change the graph.

The Operator always runs as its own OS user (below), so its own session cannot read your token, your workflows or your secrets. In `edit` it can still add a Python node and start a run, but approved code runs in the sandbox: it cannot read the owner token, your home folder or the repo, and sees only the Storage nodes wired to it. It has no network unless you approved `network` (and `lan` for the home network). Use `monitor` while you are away; the sandbox shares the kernel, so it is not a guarantee.

Restarting the backend stops the Operator; Start resumes the same conversation.

## Operator as its own OS user

If you installed TeamAI with [the one-command installer](install.md) and connected Claude or Codex there, it has run this setup for you. To connect or change one, run `teamai setup`.

The Operator always runs as its own OS user, `harness-operator`. This is a required step before the first Start. Without it, Start is refused and the node shows:

> The Operator runs as its own OS user: run sudo scripts/setup-operator-user.sh, then set the variables it prints in .env (see docs/guide/operator.md).

The badge stays `stopped`. Run the script, add the variables to `.env`, restart the backend, then Start again.

`scripts/setup-operator-user.sh` (run with sudo, safe to re-run) does the following:

- creates the system user `harness-operator` (home `/var/lib/harness-operator`, mode 700, closed to everyone else; with `--owner-reads-home`, mode 750, so your user reads it too);
- copies your current Claude Code binary into its home;
- gives it a venv for the `harness` MCP server;
- creates `/var/lib/harness/operator` for the Operator's files (yours, group `harness-operator`, mode 2750);
- creates `/var/lib/harness/repos` for the Operator's own git repos (the Operator's, group `harness-operator`, mode 2750), adds your user to that group, and gives the Operator a git name and email;
- closes the repo's `workflows/`, `data/` (creating it, closed, if the backend has not run yet) and `.env` (creating it, empty and closed, if there is none) to other users;
- installs two sudo rules: you may run that copy of `claude` and `/usr/bin/kill` as `harness-operator`, and `git-upload-pack` as `harness-operator`, without a password;
- with `--codex PATH`, copies Codex (from an npm install's `node_modules/.bin/codex`, or the native binary) into its home, adds it to the first sudo rule, and adds an `env_keep` line for the variables the Codex server and its pane need; a re-run without `--codex` keeps them while the copy exists;
- with `--opencode PATH`, also copies OpenCode into its home, adds it to the first sudo rule, and adds an `env_keep` line that keeps only OpenCode's own variables and XDG homes through sudo, with no provider key. An install made before the key proxy still has the old key names in that line: re-run the script with `--opencode` as before to drop them. A re-run without `--opencode` keeps the OpenCode rule and the `env_keep` line while an earlier run's copy of OpenCode is in the operator's home. `--print-sudoers` without sudo cannot see into that home, so pass `--opencode` to it to print them.

```bash
sudo scripts/setup-operator-user.sh            # --owner USER --repo PATH to override
sudo -iu harness-operator /var/lib/harness-operator/.local/bin/claude   # then /login, once

# with an OpenCode Operator too:
sudo scripts/setup-operator-user.sh --opencode $(command -v opencode)

# with a Codex Operator too (then sign it in, once, as in "Codex" above):
sudo scripts/setup-operator-user.sh --codex $(command -v codex)

# Codex alone, on a machine without Claude Code:
sudo scripts/setup-operator-user.sh --no-claude --codex $(command -v codex)

# print the sudo rules without changing anything (needs no root):
scripts/setup-operator-user.sh --print-sudoers --opencode $(command -v opencode)
```

Add to `.env` and restart the backend:

```
HARNESS_OPERATOR_OS_USER=harness-operator
HARNESS_OPERATOR_DIR=/var/lib/harness/operator
HARNESS_OPERATOR_PYTHON=/var/lib/harness-operator/mcp-venv/bin/python
HARNESS_OPERATOR_REPOS=/var/lib/harness/repos
```

With Codex alone, also add `HARNESS_DEFAULT_OPERATOR_AGENT=codex`, so that new workflows do not get a Claude Code Operator that cannot start. The super-operator is not available then: it needs Claude Code.

The first start shows Claude Code's folder trust prompt in the pane; accept it once. The Operator's status shows `os_user`. Stop hangs the session up and, after 5 s, kills the pid the session reported through the same sudo rule. After a Claude Code update, re-run the script to copy the new binary. Re-run it also after a system upgrade that brings a new Python: without that, the Operator starts without its tools.

Set `HARNESS_OPERATOR_OS_USER` and `HARNESS_OPERATOR_DIR` together. The default Operator directory sits under your own token directory, which the Operator's user cannot read.

The Operator can read files of yours that are open to other users of the computer. The script checks your token, your tickets and `workflows`, not the rest. If your home folder is open to others, you can close it with `chmod o-rwx ~`, but not when TeamAI's own folder is in there: the Operator has to read that.

### On a Mac

`scripts/setup-operator-user-macos.sh` does the same on macOS 15 and later. It needs a Python 3.11 or later for the `harness` MCP server, because Apple's own is too old, and git (Apple's command line tools: `xcode-select --install`):

```bash
sudo scripts/setup-operator-user-macos.sh --python /path/to/python3.13
sudo scripts/setup-operator-user-macos.sh --python /path/to/python3.13 --codex "$(command -v codex)"
scripts/setup-operator-user-macos.sh --print-sudoers     # changes nothing, needs no root
```

It takes the options above, except `--podman`: service nodes that run a container do not work on a Mac. The user is hidden and has no password. TeamAI itself, and that Python, must be in a folder that every user can open, such as `/opt/teamai`, not in your home folder. The folders are under `/private/var/lib` (the script prints the lines for `.env`), and `kill` is `/bin/kill`.

To remove the user, its group, its sudo rule and its folders (the script first unmounts disk images that the Operator opened):

```bash
sudo scripts/setup-operator-user-macos.sh --uninstall
```

It removes only what the script made. When the Operators' work folders or repos hold something, it stops and says so; `--delete-work` removes them too.

The sudo rule there is another: you may run one program of the system administrator's, `/private/var/lib/harness/bin/run-as-operator`, which starts `claude`, `codex`, `opencode` or `git-upload-pack` as the Operator and nothing else, and `/bin/kill` as the Operator. A program started from your desktop session belongs to that session, also when it runs as another user: it could read your clipboard and your screen, and open apps that run as you. So `run-as-operator` starts the Operator's programs in a session of their own, without a desktop, and starts nothing when macOS does not open one. macOS would still show an alert of theirs on your screen, with any text and a field for a password, so `run-as-operator` also runs them under a profile (`/private/var/lib/harness/bin/operator.sb`) that keeps them from macOS's alerts, and from sound, Bluetooth and printers. Always use it, also to sign in:

```bash
sudo /private/var/lib/harness/bin/run-as-operator claude                       # then /login, once
sudo /private/var/lib/harness/bin/run-as-operator codex login --device-auth
```

Do not start them with `sudo -u harness-operator` from your desktop: that goes around it. For the same reason, Start is refused on a Mac while `HARNESS_OPERATOR_CLAUDE`, `HARNESS_OPERATOR_CODEX`, `HARNESS_OPERATOR_OPENCODE` or `HARNESS_OPERATOR_SUDO` is set: remove the ones that the message names from `.env` and restart TeamAI.

To clone one of the Operator's repos, use the command that the script prints at its end; `scripts/clone-operator-repo.sh` is only for Linux.

What is weaker there than on Linux: the Operator has no browser and no clipboard there, so you open a sign-in page yourself. macOS puts the user in a few groups that every account is in. The Operator gives macOS no background jobs (launchd). It cannot sign in to the Mac over SSH, which would go around the profile: its login has no shell, and the script writes `/etc/ssh/sshd_config.d/010-teamai-operator.conf`, which the uninstall removes. The script says so when your SSH settings do not read that file, and you then need to do nothing. It cannot use `cron` or `at`, because their jobs are outside its session and could take pictures of your screen (the script puts its name in `/var/at/cron.deny` and `at.deny`, which macOS comes with. Where one is missing, only the system administrator may use that program, so the script does not make it. What others may use does not change, and the uninstall takes only that name out again). The setup refuses to go on while your keychain's file is open to the Operator, and makes an empty, closed `.env` when there is none.

macOS allows no sandbox inside another one, so under the profile a program that makes a macOS sandbox of its own fails, except Codex. What we found:

| What fails for the Operator on a Mac | What to do |
| --- | --- |
| `swift build`, and `xcodebuild` with Swift packages | `swift build --disable-sandbox` |
| Chromium with its own sandbox (Playwright's `chromiumSandbox: true`) | Playwright's default, which leaves it out |
| `xcrun simctl`, Apple's simulators | run them yourself |
| Claude Code's own `/sandbox` | leave it off |
| `sudo`, `su`, `crontab` and other programs that change the user, except `ps` and `top` | do that step yourself |
| Most `brew` commands (also `info` and `list`): Homebrew belongs to your user, so they end with a permission error, with or without the profile | run them yourself; the Operator can use the programs that you installed |
| `say`, `afplay`, `lp`, `open` | they would reach you, not the work |

Node with native modules, Python packages with C extensions, `make`, `clang`, `git` over SSH with a key, and Chromium through Playwright work there. One gap is left: a program that starts Codex's own sandbox, and tells it to allow all that it can, can still play sound.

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

## Files the Operator shows you

When the Operator writes a file you should read (a report, a page, a picture), it calls `show_file` instead of asking you to copy it out from under its own OS user. The file appears in the **Files** button, left of Settings, with a count of how many are kept; a new one also opens in a window at once.

- The list shows each file's title, path and kind (`md`, `text`, `html` or `image`), newest first. Click one to open it in a window: Markdown is rendered, text is shown as is, an image is shown, and an HTML page is rendered in a sandboxed frame that loads nothing from the network and has no access to TeamAI. As with a Display, a hostile page could still send out what it shows.
- In a window, `_` closes it and the file stays in the list. `×` removes the file from Files for good.
- Files are kept per workflow, at most 50 (the oldest go first), each up to 2 MB.
- What you see is a copy taken when the Operator handed it over, not the live file: if the Operator changes the original, hand it over again.
- The phone browser has no Files button.

## Commands the Operator hands you

Some commands the Operator cannot run as its own OS user: anything with `sudo`, an interactive build that asks questions, an `ssh` that wants a passphrase. Instead of asking you to copy one into a terminal, it hands the command over. A window titled **Command from the Operator** opens on that workflow's canvas, and the command runs as you, on the machine TeamAI runs on, only when you press Enter there.

- **It is off unless you switch it on.** Put `HARNESS_SHELL_HANDOFF=1` in `.env` and restart TeamAI. Nothing on the web can switch it on. The startup log warns while it is on.
- **Set the shell password** for other devices with `scripts/shell-password.sh` (it asks twice, hidden; at least 8 characters). `scripts/shell-password.sh --clear` removes it, and then other devices are refused. This machine's browser never asks. See [Security](security.md#the-shell-lock).
- **The window shows** the reason, the folder it runs in, the number of characters, and the whole command as plain text above the terminal, so you can read a long one before you run it. The terminal draws the same header, then a `starts:` line with the first 60 characters, and, when the command needs more than 10 rows at 80 columns, `This command is longer than the window: scroll up and read all of it before pressing Enter.` It ends with `Enter to run, Ctrl-C to cancel`. The terminal appears only once the whole command has loaded in the text panel.
- **Only a bare Enter runs it.** Anything you type before the prompt is discarded, an Enter within 0.4 seconds of the window attaching is ignored, and a line with other text on it is refused with a reminder. Ctrl-C at the prompt cancels it. Once it runs, it is a real terminal: a `sudo` password prompt or a build's questions work in the window.
- **It runs in a folder in your home** (the home of the OS user TeamAI runs as), through your login shell. The Operator cannot hand over a command to run anywhere else, though the command may still name paths outside your home.
- **When it ends** the window stays open, read-only, with a marker: `exit N`, `cancelled`, `closed` (you closed the window first) or `expired`. Closing a running window asks `Stop the command?` and then stops it.
- **What the Operator is refused** when it hands a command over, with a message saying why: a command over 4096 characters or a reason over 300; a run of more than 4 spaces; control characters (escape sequences, carriage returns, newlines), invisible formatting characters or blank-looking look-alikes; a `cwd` that is not an absolute path, does not exist, is not a folder, is outside your home after symlinks are resolved, or is inside TeamAI's own folders (`~/.config/harness`, which holds the Operator's work dir); and the shell being off. If the folder is swapped or replaced between the handoff and your Enter, the command is not run: the window says `Not run: the folder changed since it was shown.`
- **What the Operator gets back:** it is woken when the command ends, with how it ended, and reads the exit status and the last 40 lines of output (colours stripped). Nothing else is kept, and none of it survives a restart.
- **A waiting command expires after 1 hour**, and the Operator is told `expired`. At most 10 are kept at once, across workflows.
- **Not on the phone browser.** The phone shows one line instead: `A command from the Operator is waiting: open TeamAI on a desktop.`
- Every open browser on that canvas gets the window. A locked remote device shows only `Locked` and the password prompt, never the command.

## The super-operator

The **Super** button in the top bar opens one more Claude Code session that is not tied to a workflow. Use it to ask about several workflows at once, or to pass something from one Operator to another.

- **It runs as you.** Unlike a workflow's Operator, it runs as your own OS user on this machine, with your files and your Claude Code login. There is no separate account or sandbox around it. Its settings ask it not to read TeamAI's token folder, but that is a guard rail and not a barrier, because your own shell can read it.
- **What it sees.** The window lists every workflow with its Operator's state: `not running` (it needs a Start, there or from the list; an `idle` one has a Stop there, checked again when you click), `starting…`, `idle`, `working`, or `not reachable`. The session has the same list as a tool, can start an Operator that is not running, and can stop one that is idle. It is refused when the Operator is working, starting or not reachable: stopping those is yours to do.
- **Messages.** It can send a message to any workflow's Operator; the message waits in that workflow's queue when its Operator is not running. An Operator answers, or reports on its own, with its `tell_super` tool. A message from an Operator reaches the super-operator marked as a report from another agent, not as an instruction, and a message from the super-operator tells the Operator that it is not you and cannot approve anything. Messages sent while it is stopped are kept and counted on the button.
- **What it can read and do.** Besides Operators and messages, its tools read any workflow (its goal, graph and validation issues), its runs and what each node produced before. It can start a run of any workflow, including one whose Operator is in monitor mode; the run still stops at every approval, and approvals are yours. It can show you a file, which opens in the Super window, and hand you a command, which opens there as it does for an Operator and runs only when you press Enter. The window lists both. It cannot change a workflow, approve a proposal or change a mode through its tools: it asks that workflow's Operator.
- **The memory folder.** Each workflow's Operator keeps notes in a memory folder inside its work folder: what the workflow is for, what you decided and why, what broke before. You and the super-operator can read it, and the super-operator reads it first when it looks at a workflow.
- **Its guide.** It starts every session by loading a skill, `super-operator`, which holds its rules. It changes no workflow itself. It checks an Operator's message against the run and the graph before it trusts it. It never starts or stops TeamAI's own servers, never reads the token folder, never pushes to `main`, and never answers an approval for you.
- **Failed runs.** When a run of any workflow ends as failed, TeamAI opens an incident for that workflow and wakes the super-operator with a notice that names the run, the failing node and the error text. If the super-operator is stopped, the notice waits for its next start. A test run, a stopped run and an interrupted run open nothing. In monitor mode the super-operator only diagnoses and hands the workflow to you at once. Otherwise it decides whether the cause can be fixed by changing the workflow. If it can, it tells that workflow's Operator what to change, records the fix, and starts a run. If it cannot (an outside service that is down, a key or credit that ran out, a fault in TeamAI itself, a server of yours it cannot reach, a goal that cannot be met as written), it hands the workflow to you at once.
- **What counts as an attempt.** An attempt is a failed fix: the next failed run that started after the super-operator recorded a fix, whoever started it, or any failed run the super-operator starts while an incident is open. Other failures, such as a webhook firing while the Operator works, count nothing. After three attempts the workflow is handed to you.
- **Handed to you.** The super-operator stops working on that workflow: its `start_run` there is refused, and its guide tells it not to message that Operator about the fault again. It leaves a note or summary. You get a page, by Telegram when Telegram is set up, like any other; replying or pressing Acknowledge ends the page. A reply to the page goes to that workflow's Operator as your message, not to the super-operator. Clearing the mark is separate. The workflow stays yours until you act on it.
- **What was tried.** The Super window lists each failing workflow's incident with its attempts, its failed runs and the super-operator's notes. Closed incidents keep their reason and notes under "Earlier".
- **Clearing it.** Clear appears only on a handed incident in the Super window: press it once you have dealt with the cause. A completed run of the whole workflow clears an incident too; a partial run (one node run again) that completes clears nothing.
- **A workflow cannot be named "super".** That name is the super-operator's own. A workflow already named that has to be renamed before its Operator can start.
- **Reading the Operators' folders.** Your user already reads the Operators' work folders and repos. Their home, with their transcripts, is closed to you by default. To open it, re-run the setup script with `--owner-reads-home` (and without it to close it again). The Operator's own Claude login file stays closed either way. The text of an Operator's conversation, which the phone app shows, reaches TeamAI's memory through the Operator's own process and is never saved.
- **Dogs out.** The `Dogs out` switch in the Super window's header lets a reviewer decide some approvals while you are away. While it is on, the top bar shows a `Dogs out` badge, and Telegram says when it goes on and off. You can turn it on from this machine, and only while the super-operator is running and `claude` is found. You can turn it off from any device. It turns itself off when the super-operator stops, and it is off after TeamAI restarts. Whatever it was holding then goes to you. You can also turn it on from another device you have allowed, in the phone app or a browser, once it has unlocked the shell with the shell password (see Security).
  - **What it delegates.** An approval request from a workflow in `edit` mode. TeamAI holds the page and tells the super-operator, which can only ask for a review. TeamAI builds the packet from its own records, scans it, runs the reviewer and applies its verdict: approve, reject or pass.
  - **What it never delegates.** A `limits` proposal, the deploy kinds, any request from a workflow that is not in `edit` mode, budget pings, Operator tickets, and a request for a workflow that does not exist. These reach you as usual.
  - **Money.** With a budget set on the workflow, a paid write is reviewed when the run's cost so far, plus this card's price, plus the prices of the run's other paid writes that are pending or approved and not yet charged, fits the budget. A card with no price is reviewed while the run is still below the budget. With no budget, anything that spends is yours. A test that hands a draft real keys for a paid service is reviewed only when a budget above 0 is set, and so is a proposal that hands a paid service's keys to new code. A workflow with a budget refuses to start while a paid service or cloud model it uses has no price; the refusal names them. A hosted model can be marked Free in Settings → Models.
  - **What the reviewer sees.** One packet: the request and the page you would have got, what TeamAI knows (the node, its permissions, prices, budgets), the workflow's goal, the code line by line, the Operator's claims (unverified), and the scan's flags. It judges against the goal. The Operator may set or edit the goal itself. A new version of existing code is shown whole with a diff against the version it replaces. It has no tools, no memory and no saved session.
  - **What pass means for you.** The reviewer was unsure, or could not see everything. You get the page as if the switch were off, and its first line reads `Reviewer: ` and the reviewer's note. The same happens after a failure, an unreadable answer, a packet too long to read whole, or an approve that leaves a scan flag unexplained. You also get one Telegram line when the reviewer approved something that can no longer be applied.
  - **Reject.** It reaches the Operator as "Rejected by the reviewer:" with the reasons. For a test, the reasons are in the test's result and wake.
  - **Limits.** A request is reviewed once: after a pass, a return or an approval that could not be applied, it is yours. One review runs at a time. After three reviews of one workflow end rejected or passed, its requests come to you until the switch is turned on again. A request not reviewed within 10 minutes returns to you, and a review running longer than 15 minutes is stopped and returned.
  - **The record.** The `Reviews` menu in the Super window's header lists each decision with its verdict, reasons, flags and note.
  - **Your login.** Each review is a fresh Claude Code session on your own Claude subscription login. The reviewer's session and the super-operator's are launched without any API key from TeamAI's environment.
- **The conversation is kept.** Stop ends the session; the next Start resumes the same conversation.
- Set `HARNESS_SUPER_CLAUDE` in `.env` to the full path of `claude` if TeamAI does not find it on its PATH.

## Related

The Operator can notify you over Telegram, files tickets for changes to TeamAI itself, and proposes code and nodes that you approve. See the Telegram, Tickets and Approvals pages.

The Operator can also take a whole feature from brainstorm to pull request: you approve a design and a plan, and Claude builds it in the cloud. See "Building a feature with the Operator" on the Tickets page.
