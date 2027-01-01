# Harness Canvas

A ComfyUI-style canvas for building agentic workflows: wire goal, text, LLM, Python, loop and human-input nodes into a graph and watch runs execute live. A FastAPI backend (port 7440) runs the graph; a Vite/React frontend (port 7441 in dev) edits and observes it.

## Install

> **Not live yet.** The address below does not answer yet. Until it does, [install by hand](#install-by-hand).

On Ubuntu 24.04 or newer, Debian 12 or newer, or a Mac with macOS 15 or newer ([tested only on GitHub's Macs so far](#on-a-mac-tested-only-on-githubs-machines-so-far)), run this in a terminal as your normal user:

```bash
curl -fsSL https://antoniobruchi.dev/install/teamai.sh | bash
```

It installs TeamAI and runs it in the background. It also connects Claude or Codex for the Operator and, if you want them, phone access, voice and the terminal password. First it says that it checks whether you may use `sudo`, and runs `sudo -n true` and, if that is not enough, `sudo -v`, which may ask for your password. After that, it shows every `sudo` command before it runs, and waits for your yes. What it does, other systems, upgrade and uninstall are in [docs/guide/install.md](docs/guide/install.md).

### On a Mac: tested only on GitHub's machines so far

Nobody has tried the Mac version on a Mac of their own yet. The automatic tests ran on Macs that GitHub rents out for tests, and passed on these:

| macOS | Chip | GitHub's name for the machine |
|---|---|---|
| 15 | Apple | `macos-15` |
| 15 | Intel | `macos-15-intel` |
| 26 | Apple | `macos-26` |
| 27 (27.0.1) | Apple | `xcode-27` |

They cover the install, the upgrade, the uninstall, the sandbox for workflow code and the Operator's own user. Those machines run with Apple's System Integrity Protection switched off, unlike a normal Mac.

Not tested on any Mac: signing in to Claude or Codex, the camera and the microphone, a restart or sleep, phone access and voice, and an Intel Mac with macOS 26. The independent security review of the Mac version is not complete either. So make a backup first, and do not run workflows there from people you do not trust. If you try it, please [open an issue](https://github.com/antoniobruchidev/team-ai/issues) and say how it went.

## Install by hand

For development, or to set each part up yourself. These steps take a fresh machine to a running TeamAI with the example workflow open. More detail is in [docs/guide/setup-and-run.md](docs/guide/setup-and-run.md).

### 1. Requirements

- **Linux with systemd, or macOS 15 or newer.** On Linux, code nodes run in a sandbox built on bubblewrap and a systemd user session. On a Mac they run in macOS's own sandbox, with some [weaker limits](docs/guide/security.md). There is no unsandboxed fallback. Windows is untested, and code nodes cannot run there. On a Mac, the command above is the easy way: it brings a Python that the sandbox accepts, which Homebrew's is not.
- **Python 3.11 or newer** (developed on 3.13) and **Node 24** (for example through [nvm](https://github.com/nvm-sh/nvm)).
- **Sandbox packages**, on Debian or Ubuntu: `sudo apt install bubblewrap passt nftables iproute2 dbus-user-session`. `passt`, `nftables` and `iproute2` are only needed by code nodes that use the network or install packages.
- Docker is not needed to run TeamAI.

### 2. Clone, install, start

```bash
git clone https://github.com/antoniobruchidev/team-ai.git
cd team-ai
python3 -m venv backend/.venv
backend/.venv/bin/pip install -e "backend[dev]"
(cd frontend && npm ci)
cp .env.example .env
scripts/dev.sh
```

`scripts/dev.sh` starts the backend on port 7440 and the frontend on port 7441, and keeps your data in `data/` inside the clone. In a second terminal, print the sign-in link and open it once in the browser (nothing is served without a token, on localhost too):

```bash
scripts/login.sh
```

Then open `http://localhost:7441/?workflow=example-loop`.

### 3. First run

- **Try the example first.** `example-loop` uses the built-in `fake` provider, so it runs with no key and no account: press Run, and type `ok` when the run pauses at `Approve?`. It is described under [Example workflow](#example-workflow-example-loop).
- **Model keys** are all optional. Paste them in Settings → Models, or put them in `.env` (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `DEEPINFRA_API_KEY`, `TOGETHER_API_KEY`, `OPENROUTER_API_KEY`) and restart. A key saved in Settings wins over `.env`. Local providers are set up in the same tab; see [docs/guide/settings.md](docs/guide/settings.md).
- **The Operator** (the resident agent that owns a workflow) is a Claude Code session, so it needs [Claude Code](https://claude.com/claude-code) installed and a Claude login. It always runs as its own OS user: run `sudo scripts/setup-operator-user.sh` once and follow [Operator as its own OS user](#operator-as-its-own-os-user) before the first Start.
- **If code nodes fail** with `sandbox unavailable`, the canvas notice gives the reason; the checks are in the setup guide's "Sandbox requirements".

### 4. Optional

- **Serve the built UI from the backend** instead of the dev servers: see [Production](#production).
- **Phone access** over Tailscale, and voice messages to the Operator: [docs/guide/phone-access.md](docs/guide/phone-access.md), [docs/guide/phone-voice.md](docs/guide/phone-voice.md). Voice transcription needs the [transcribe](https://github.com/antoniobruchidev/transcribe) service or a Whisper environment of your own.
- **Telegram** notifications through a bot of your own: [docs/guide/telegram.md](docs/guide/telegram.md).
- **Packages and the deployer**, to run a workflow on a server: [docs/guide/packages.md](docs/guide/packages.md), [docs/guide/deployer.md](docs/guide/deployer.md).
- **Eyeball** is a separate tool used while developing TeamAI itself. TeamAI runs without it.

### 5. Licence

AGPL-3.0-only with one additional attribution term; see [Licence](#licence).

## Workflows and the picker

Your workflows save themselves on every edit into `data/workflows/` (gitignored). `workflows/` in the repo holds the shipped examples and is never written: editing an example saves your copy into `data/workflows/` under the same name, and from then on your copy is the one opened (delete it to get the example back). Set `HARNESS_USER_WORKFLOWS_DIR` to keep them elsewhere.

The workflow name in the top bar opens a picker of every workflow: the live ones (an operator running, or a run in progress) come first, marked, and the button counts how many other workflows are live. Below the list, and in the canvas's right-click menu: `New…` asks for a name and opens an empty workflow, `Open…` picks a workflow file from the computer and saves it as a new workflow (under a free name if the name is taken), `Export` downloads the workflow on screen as `<slug>.json`. `Delete…` asks first, then deletes the workflow on screen and opens the most recently edited one left; on your copy of an example it deletes only your copy, and the example comes back as it shipped. A shipped example itself cannot be deleted, and a workflow with its operator or a run going is refused until both are stopped. Right-clicking a block also offers `Duplicate` (a copy beside it, without wires) and `Remove` (as the `Delete` key); Goal and Operator have neither, since a workflow has one of each.

## Signing in

Nothing is served to a browser or a script without a token, on localhost too. The owner token is created on first start at `~/.config/harness/owner_token` (mode 600, never inside the repo). Print the sign-in URL and open it once in each browser. The dev UI and the production UI each need it, and so do `localhost` and `127.0.0.1`:

```bash
scripts/login.sh            # dev UI on 7441
scripts/login.sh 7440       # production UI served by the backend
```

For scripts, send it as `Authorization: Bearer $(cat ~/.config/harness/owner_token)`.

## Phone access

The phone signs in with a separate remote token (`~/.config/harness/remote_token`): it is the owner, but operator tokens never work from it. Serve the built UI through Tailscale:

```bash
(cd frontend && npm run build)
tailscale serve --bg 7440
scripts/login.sh --remote --base https://<machine>.<tailnet>.ts.net
```

Open the printed URL on the phone. If another server already holds port 443 on the machine, serve on a free port instead (`tailscale serve --bg --https=7443 7440`, then `--base https://<machine>.<tailnet>.ts.net:7443`), and allow that port to the machine in the tailnet's access controls: a connection the policy does not allow shows only as "This site can't be reached", and as `Drop: ... no rules matched` in `journalctl -u tailscaled`. If the phone is lost, run `python -m app.tokens rotate-remote` (from `backend/`, with the venv) and sign in again.

### Talking to the operator from the phone

At phone width (640px and below) the page shows the phone view instead of the canvas:
- the workflow picker at the top;
- the operator's terminal full screen, read-only, with the keyboard off;
- a red record button in the footer.

The phone always gets this layout; the canvas is for the desktop. The `Display` button next to the picker opens a Display node's window (a list when there are several); a Display node with `buttons` that is waiting for a click opens its window by itself, below the picker; Collapse shrinks it to a bar so the operator pane is usable again.

- **Recording.** Tap to record and tap again to stop. Recording stops by itself at 5:00. Then pick `Discard`, `Play` or `Send`. Nothing is uploaded before `Send`.
- **Transcription.** The clip is transcribed by this computer, or by a [transcribe](https://github.com/antoniobruchidev/transcribe) service, which can be on another computer of yours, and typed into the operator's session as one paste followed by Enter. The footer shows what was heard. Speak Italian, English or both; the operator always answers in English.
- **Menus.** When the session shows a numbered menu, such as a permission prompt, the footer shows one button per choice, plus `Esc` and `Say it`. `Say it` records an answer and sends Esc first.
- **Replies.** When a turn answered you, or a wake that needs you (`guard`, `waiting_input`, a ticket gone live), the page shows `New reply · ▶ Listen`. If Telegram is paired, the bot also sends the fixed line `Reply from <workflow>`, never the reply text. Listen reads the reply aloud with the phone's own English voice, pausing at each code block or table until you tap `Continue`. Replies are kept in memory only, the last 20 per workflow, and are lost on a backend restart.

The microphone needs https, so use the Tailscale address above (`tailscale serve --bg --https=7443 7440`). Rebuild the frontend after pulling (`cd frontend && npm run build`). Restart a running operator once so it picks up the Stop hook that reports its replies.

To work the desktop canvas with your hands in front of the webcam, started and stopped by saying "start gestures" or "stop gestures" on the phone, see `docs/guide/gestures.md`.

With `HARNESS_VOICE_SERVICE_URL` set, clips go to that transcribe service (see [docs/guide/phone-voice.md](docs/guide/phone-voice.md)). Without it, transcription runs faster-whisper in a separate Python. The defaults reuse Eyeball's GPU environment and the model already in the Hugging Face cache, which loads offline. Override any of these in `.env`:

| Setting | Default |
|---|---|
| `HARNESS_VOICE_PYTHON` | `~/.local/share/eyeball-voice/bin/python` |
| `HARNESS_VOICE_MODEL` | `Systran/faster-whisper-large-v3` |
| `HARNESS_VOICE_DEVICE` / `HARNESS_VOICE_COMPUTE_TYPE` | `cuda` / `float16` |
| `HARNESS_VOICE_EXPECT_LANGUAGE` / `HARNESS_VOICE_FALLBACK_LANGUAGE` | `it` / `en` |
| `HARNESS_VOICE_TIMEOUT_S` / `HARNESS_VOICE_LOAD_TIMEOUT_S` | `60` / `180` (extra for the first clip, while the model loads) |

A clip may be at most 10 MB, and each workflow transcribes one clip at a time. The audio is written to a private temporary file for the length of the request only.

## Operator

Every workflow has one **Operator** node: a resident Claude Code session that owns the graph. Start it from the node; a terminal pane opens on the canvas (pop it out for a phone). Drag over the session's output to copy it (Claude Code selects the text itself and the pane puts it on the clipboard); the pane's `Copy all` button copies the whole transcript. Wire values into the operator's input ports and the session wakes on them; the run shows `waiting` until the operator answers with `emit` or `done`. The operator changes the graph through the `harness` MCP tools and the canvas follows live. Its skill is `.claude/skills/operator/SKILL.md`.

The node's switch sets the operator mode, `edit` or `monitor`. In `monitor` the operator can read and talk to you and every write it attempts is refused by the API. The operator always runs as its own OS user (below), so its own session cannot read your token or your workflows. In `edit` it can still add a Python node and start a run, and that code runs in the sandbox, so it cannot read the owner token. Use `monitor` while you are away; approved code runs in the sandbox, which shares the kernel. Restarting the backend stops the operator; Start resumes the same conversation.

### Operator as its own OS user

This is a required step before the first Start. Without it, Start is refused and names the script.

`scripts/setup-operator-user.sh` (run with sudo, safe to re-run) creates the system user `harness-operator` (home `/var/lib/harness-operator`), copies your current Claude Code binary into its home, gives it a venv for the `harness` MCP server, creates `/var/lib/harness/operator` for the operator's files (yours, group `harness-operator`, mode 2750), closes the repo's `workflows/`, `data/` (creating it, closed, if the backend has not run yet) and `.env` to other users, and installs one sudo rule: you may run that copy of `claude` and `/usr/bin/kill` as `harness-operator`, without a password.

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

The first start shows Claude Code's folder trust prompt in the pane; accept it once. The operator's status shows `os_user`. Stop hangs the session up and, after 5 s, kills the pid the session reported through the same sudo rule. After a Claude Code update, re-run the script to copy the new binary.

Set `HARNESS_OPERATOR_OS_USER` and `HARNESS_OPERATOR_DIR` together. The default operator directory sits under your own token directory, which the operator's user cannot read.

## Telegram

The backend talks to you through a Telegram bot of your own, the harness bot, so you can follow a workflow from the phone.

1. Create a bot with [@BotFather](https://t.me/BotFather) (`/newbot`) and copy its token.
2. Click `Telegram` in the canvas top bar, paste the token and Save. The dialog shows a six-digit code.
3. In a private chat with your bot, send `/pair <code>`. The dialog shows `Paired with <you>.` Ten wrong codes close the pairing window; Forget and save the token again for a new one.

Once paired, the operator can `notify` you and you can answer: reply to a bot message (or just write to the bot) and the message reaches that workflow's operator, which can relay it into a waiting Human input. A page (an escalation, opened by the operator or by a Guard) reads like:

```
[flow] Guard tripped: losses piling up
Run 3f2a1c9b0e7d.
I will keep messaging until you reply or tap Acknowledge.
```

It is re-sent with growing gaps (5 min, doubling, up to 30 min by default; the operator node's `escalation_interval_s` and `escalation_cap_s` change that) until you acknowledge it: tap `Acknowledge` under the message, reply to it, or press `Acknowledge` on the operator node in the canvas. The run's timeline shows who acknowledged and how.

## Guard node

A Guard watches values and stops the run when a rule trips. Its config lists `inputs` (the names of its input ports, wired from the values to watch) and `rules`, each with an `expression` over those names (e.g. `cost > 5`, evaluated like a Condition expression), a `message`, and optionally `window_s` and `count` (both or neither): the rule trips when the expression is true `count` times within `window_s` seconds (by default once). The first trip is the only one per run: it stops the run with the reason `guard:<message>`, wakes the operator with a `guard` wake, and pages you over Telegram until you acknowledge.

## Node library

The library holds code nodes that every workflow can use. Each one has a name, ports, settings, declared secrets, declared packages, an `effect` (`read` or `write`) and a description. The description is also what an LLM reads when the node is wired to it as a tool.

- **Versions.** A version never changes once saved. A new save makes the next version beside the old ones, and both stay placeable. A placed node keeps its type, `lib:<name>@<v>` (e.g. `lib:github-issues@2`), so a new version never alters a workflow that did not choose it. A node on an older version says so on its card, with a `Use vN` button (an ordinary edit; the operator can do the same through `update_node`).
- **Save to library.** The Python node's sidebar has `Save to library`: it turns the snippet into a library version straight away, since the code is yours. The dialog shows the code it publishes, read-only. While the node's card says `code waits for approval` the button is disabled with a note: that code is the operator's, and only its proposal approves it (the backend refuses such a save with 409 `code_waits_for_approval`). The operator cannot save to the library; it proposes (see Approvals).
- **Library view.** From the palette: every node and version with its effect, secrets (and whether each is set), packages, the workflows that use it, when it last ran, and the proposal it came with. `Delete` removes a version. It is refused while any workflow uses it, your own or a shipped example, or a live run's graph does (the 409 names them, a run as `run <id>`). A deleted version's number is never given again: the next save of that name gets a new number, so `lib:<name>@<v>` in old exports and run history always means the same code. Deleting is yours alone; the operator has no delete.
- **Packages.** Pins must be exact, `name==version`. Each distinct set of pins gets its own virtualenv under `data/library-envs/`, shared by every version with the same pins, so v2 can bump a pin while v1 keeps its own. Each install command (creating the venv, `pip install`) is given 600 s. A failed install shows its output on the proposal or save. Deleting a version removes the environments no remaining version uses. A version with no packages runs on the backend's own Python.
- **A package's install step is code too.** `pip install` can run the package's own build code, and that runs outside the node's subprocess, as you. That is why packages are approved together with the node: read the pins before you approve.

Library code runs in a killable subprocess like the Python node's, with `inputs`, `goal`, `config` and `secrets` in its namespace. It runs in the sandbox (see Security and the Storage node).

## Display node

A Display node has one `markdown` input. Click its card and a floating window opens with the latest value rendered as markdown and the time it arrived; the window updates when the node gets a new value in a live run, and a run finishing opens nothing. Windows drag by their header, resize, and several can stay open together. The value is rendered safely: raw HTML such as `<script>` or `<img onerror>` does not run and loads nothing. On a phone the window fills the screen.

Optionally set the node's `buttons` config (e.g. `["previous", "next"]`): the window then shows those buttons, the node waits for a click and emits the clicked label on its `action` output (text), so wiring `action` to an operator input pages through a document without a Human input step. If the window is closed, the usual input dialog asks instead.

## Tickets

The operator files a ticket (`file_ticket`) to report something only a change to the harness itself can fix: a harness bug (`bug`) or an ability no library node can give (`capability`). Filing makes nothing happen; you read it. The backend writes each one as a numbered markdown file (`0001.md`, ...) into the folder named by `HARNESS_TICKETS_DIR`. That folder is outside the repo, is not in git, and is private to you (mode 700), and the operator's OS user cannot read it. The `Tickets` badge next to `Proposals` in the top bar shows the open count and opens a read-only window: open tickets first, and a click renders one as markdown. The canvas has no control that changes a ticket.

A ticket is an untrusted report written by the operator. Read it yourself before you hand one to a coding session. To close one, edit its file: set `status: closed` and `closed_by: <commit>`.

## Approvals

Code the operator wrote runs only once you approve it. Code you write yourself does not wait.

- **A code proposal** (`propose_code`, for the code of a Python node the operator saved in the graph) approves exactly the submitted code. Edit it afterwards and it waits again; the same text copied elsewhere needs nothing new. The proposal's `effect` must equal the node's saved `effect`.
- **A node proposal** (`propose_node`) adds a library node or a new version. Approving installs its packages first; if the install fails the proposal shows the error and stays open, and `Approve` again retries it. A node approval waits while another library save or install is in progress.
- **What counts as approved.** Your own saves approve only the code they introduce (not the rest of the workflow). Importing or creating a workflow approves the whole file, except a folder whose path goes through a link (see [Approvals](docs/guide/approvals.md)). Builtin defaults and the shipped examples in `workflows/` (as a `git pull` left them) are approved at every start. One exception covers all of these: code a saved workflow ever held while it was not approved (the operator's code, seen by the backend) is never approved by your save, an import, a new workflow or `Save to library`, even when your canvas carries it back after a merge or you re-import an export holding it. Only its proposal approves it; text you type yourself is new and approves as usual. A node whose code is not approved refuses to run (its card says `code waits for approval`) but can still be placed and wired. Deleting `data/runs.sqlite` (a database reset) forgets all approvals; at the next start every workflow on disk is approved again, except linked folders, because it is your machine and your files, so reset only when you trust what is in `data/workflows/`.
- **Where proposals arrive.** As a page on Telegram with `Approve` / `Reject` under it, re-sent until you answer. It reads `wants to <what>. Effect: <read|write>. Reach: … Secrets: … Packages: … Why: …`, each field cut so the facts before the why always reach the phone: the title at 80 characters, the reach at 300 (a longer reach is refused when proposed), the why at 300, and the whole message below Telegram's 4096 limit. A text reply to a decision page, or a message sent while only decision pages are open, gets "Approve or reject with the buttons; text does not decide." And on the canvas: the `Proposals` badge in the top bar opens the full case with the code (a diff for a new version) and `Approve` / `Reject` with an optional reason. A rejection's reason goes to the operator. Only these buttons decide: the operator's `answer` and a relayed message never approve anything. In `monitor` the proposal tools do not exist.
- **Writes ask every time.** Every run of a node whose `effect` is `write` waits for you, with the exact inputs and the node's saved config next to them (where it writes to: a recipient, a repo; cut at 600 characters like the inputs), on the canvas and on Telegram, however the node is reached: as a step or as an LLM's tool call. `Approve` runs it. `Reject` on a step stops the run with the reason (`write rejected: ...`), and the node is recorded `failed` with that reason (its card and `Last run`). `Reject` on a tool call returns "refused" with your reason to the LLM and the run continues. The Python node has an `effect` setting, `read` by default.

## Secrets

A library node declares secret names (`GITHUB_TOKEN`). The node's sidebar shows one field per name, write-only: once set it shows `set` and `Replace`, never the value. A node with an unset secret says so on its card, and a run of it fails until you set it.

- Stored in `~/.config/harness/secrets.json` (mode 600), outside the repo and `data/`. Workflows hold names only, so Export and the operator's `get_workflow` carry none.
- Shared by name: setting `GITHUB_TOKEN` once serves every node and workflow that declares it.
- A run hands a node only the secrets it declares. The node's logs, outputs and errors are masked (`***`) before they are stored or shown, each line of a multi-line value too. Values under 4 characters are not masked. Masking does not stop code that deliberately encodes a value; your approval is what covers that.
- The operator never sees a value, and because it runs as its own OS user (above) it cannot read the file from disk.

## Tools for LLM nodes

Any node can be a tool. Wire its `as tool` handle to an LLM node's `tools` handle.

- The LLM is offered only the nodes wired to it, named after the node's title, described by the node's description.
- Inputs you wired on the tool node are fixed; its free inputs become the tool's parameters (library nodes describe each one).
- The LLM node loops: call, run the tool, feed the result back, up to `max_tool_rounds` (default 8), then it fails.
- A tool edge that forms a cycle (a node its own tool, two LLM nodes each other's) is refused, and so is a tool edge into a node that takes no tools.
- Tool calls show in the run's timeline under the LLM's step, with arguments and results, live. The node sidebar's `Last run` tab shows a node's last run: start and end, inputs, outputs, timestamped log lines and tool calls. During a run it shows the previous finished run until the node finishes in this one.
- Wiring a tool is an ordinary edit. A tool is gated like a step: unapproved code is refused, and a `write` tool waits for you.

## Production

Production (backend serves the built UI):

```bash
cd frontend && source ~/.nvm/nvm.sh && npm run build
cd ../backend && HARNESS_DATA_DIR=../data .venv/bin/uvicorn app.main:app --port 7440
```

Open `http://localhost:7440/?workflow=example-loop`. When `frontend/dist/index.html` exists the backend serves it, with SPA fallback for non-API paths.

## Tests

```bash
scripts/test.sh                  # backend (pytest), or e.g. scripts/test.sh tests/test_health.py
scripts/test-web.sh              # frontend (vitest)
```

Never run `pytest` or `vitest` bare. The scripts cap memory at 3 GB and workers at 4, because the machine crashed on an uncapped suite.

## Example workflow: `example-loop`

"Example: draft until approved" (`workflows/example-loop.json`) uses the `fake` provider, which echoes the last user message, so it runs with no keys.

- **goal**: objective "Write a two-sentence product blurb", criteria "mentions the price" and "under 60 words". Receives the final result.
- **Brief** (text): a product description that does not mention a price.
- **Draft** (llm_call): prompt is the brief plus, when present, `Feedback: ...`. Echoes it back.
- **Score** (python_code): score 9 if the draft contains "price", else 6 with critique "mention the price"; also passes the draft through as `value`.
- **Until score >= 8** (loop, max 3): done when score >= 8, else retries by sending its critique back to Draft's `feedback` (a back-edge).
- **Approve?** (human_input): pauses the run; type any text (e.g. `ok`) in the run panel.
- **Save** (python_code): writes the draft to `$HARNESS_DATA_DIR/out/blurb.md` (fallback `data/out/blurb.md`).

Expected: iteration 1 echoes the brief (no "price") and scores 6, so the loop retries with feedback; iteration 2 echoes the feedback (contains "price"), scores 9, loop finishes, the run waits for approval, saves the file and sets the goal result.

## Security

The Python node and library nodes run in a sandbox (bubblewrap inside a transient systemd user service): limits on memory, CPU, processes, scratch space and time, no view of your home folder, the owner token, the repo or `data/` except wired Storage nodes, and no network unless approved. It shares the kernel with the backend, and a node with network can send out whatever data it was given. Approval is still the gate: read what you approve. Condition, Loop and Guard expressions run in a small bounded parser, not `eval`. Needs `bwrap`, `passt`, `nft`, `ip` and a systemd user session (see the guide's Setup and run).

## Adding a node type

Create one file under `backend/app/nodes/builtin/`, subclass `NodeType` (set `family`, `name`, `title`, `inputs`/`outputs` as `Port`s, a pydantic `Config`, and `async run(self, ctx, inputs, config)`), then append the class to `BUILTIN_NODES` in `backend/app/nodes/builtin/__init__.py`. The inspector renders the form from the `Config` JSON schema; use `ui = {"widgets": {"field": "code:python"}}` and similar `ui.widgets` hints to pick editors. Override `ports(config)` for config-dependent ports.

## Stage 2 / follow-ups

- Stage 2b: Guards, Telegram escalation through a harness bot, owner relay, remote token, operator as its own OS user
- classify / rank / evaluate nodes
- OpenAI native provider
- Local ROCm provider

## Sending tickets to Claude

The operator files tickets (requests for changes to the harness itself) and you review them in the Tickets window.

- **Edit** changes the ticket text; each edit is a new revision.
- **Send back** returns the ticket to the operator with your notes, and the operator revises it.
- **Send to Claude** opens a GitHub issue on this repo, labelled `claude:subscription` or `claude:api` by the switch in the confirmation. The `claude.yml` workflow runs Claude Code on the issue, on a `claude/issue-<n>-...` branch, and the session opens the pull request that closes the issue itself, with `gh pr create`. The pull request's author is then Claude's GitHub app, not you, so you can approve it. The ticket shows the issue link and becomes `sent`.
- **Dismiss** closes the ticket with a reason you write. It works on a `sent` ticket too, for example when its pull request was closed without merging.
- A merged pull request marks the ticket `merged` (checked every 5 minutes and when the window opens). When the merge commit is in the checkout the backend started from, the ticket closes and its operator is woken with "Rebuild your workflow with it." Pull `main` and restart the backend. `dev.sh` reloads the backend only when a backend file changes, so after a pull that changes only the frontend or the docs, restart the backend yourself before the ticket can close.

Setup, once:

1. Set up the operator's OS user (`scripts/setup-operator-user.sh`). The operator cannot start without it, and it keeps the operator's Bash away from the GitHub token.
2. GitHub Pro on your account (branch protection on a private repo needs it).
3. Branch protection on `main`: changes only through a pull request with your approving review, require review from code owners, no force pushes, and only one bypass: the repository admin role, for pull requests only (so you can merge your own pull requests without a second reviewer, but nobody pushes to `main` directly), with no app or bot on the bypass list. `.github/CODEOWNERS` makes `.github/` yours to review. The harness does not verify any of this, so check it yourself: the session is told never to push to `main`, and protection is what enforces it.
4. Install Claude's GitHub app on the repo (`/install-github-app` in Claude Code). The session opens its pull request as that app.
5. Actions secrets for the choices you use: `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`, bills your subscription) and/or `ANTHROPIC_API_KEY` (billed per use). A run without its secret fails on GitHub and the ticket stays `sent`, with the issue link to look at.
6. A fine-grained personal access token for this repo only, with Issues read/write and Pull requests read. Enter it in the GitHub dialog; it is stored owner-only and never shown again.

A crash between GitHub creating the issue and the backend recording it can leave the ticket `open`; sending it again would then make a second issue.

To build a whole feature (design, plan, then a cloud build that ends in a pull request), see "Building a feature with the Operator" in `docs/guide/tickets.md`. It covers the statuses, `launch unknown`, the Routine setup and the Actions fallback. The Routine's prompt is in `docs/guide/routine-prompt.md`.

To let another program start a workflow with a signed post, see `docs/guide/webhooks.md`.

To freeze a workflow into a package that runs on a server without TeamAI, see `docs/guide/packages.md`.

To deploy a package to a server or this machine, update it, push settings and let the Operator ask, see `docs/guide/deployer.md`.

To run commands or a preview of a pull request in a GitHub Codespace, see `docs/guide/codespaces.md`.

## Licence

The backend, the web frontend and the rest of this repository outside `mobile/` are licensed under the GNU Affero General Public License, version 3 only (`AGPL-3.0-only`, see [LICENSE](LICENSE)), with one additional term under section 7(b): every interactive user interface of the program, modified or not, must show the attribution "Built on TeamAI by Antonio Bruchi" as a working link to https://antoniobruchi.dev (see [LICENSE-ADDITIONAL-TERMS.md](LICENSE-ADDITIONAL-TERMS.md)). The frontend shows it in a footer line, on the desktop and on the phone.

The phone app in `mobile/` is source-available under the [PolyForm Noncommercial License 1.0.0](mobile/LICENSE.md): you can read it, build it and change it for noncommercial use, but not sell it.

Commercial licences to either part are available on request via https://antoniobruchi.dev.

Versions up to and including commit `2eb95e5` were released under the MIT licence, and anyone who already has them keeps those rights.
