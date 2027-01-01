# Setup and run

TeamAI is a ComfyUI-style canvas for agentic workflows: a FastAPI backend (port 7440) runs the graph and a Vite/React frontend (port 7441 in development) edits and observes it. This page covers installing it, running it, signing in, and running the tests.

To only use TeamAI, run the one-command installer: see [Install TeamAI with one command](install.md). It takes the place of the prerequisites, the sandbox packages and permissions, the setup and the development servers on this page. It installs the sandbox packages itself only on Ubuntu 24.04 or newer and Debian 12 or newer; on another Linux it names the missing ones, and you install them. TeamAI then runs in the background, and `teamai open` signs you in. It does not ask for provider keys (add them in Settings → Models), and it does not set up a checkout to change or test.

## Prerequisites

- Python 3.13 (installed with pyenv)
- Node 24 via nvm (`source ~/.nvm/nvm.sh`)

## Sandbox requirements

Code nodes run in a sandbox that needs three things on Linux. The backend checks them once at startup.

- bubblewrap: `bwrap --version` prints a version (`sudo apt install bubblewrap` if not). Nodes with a folder, and package installs, need one with `--bind-fd`: version 0.10 or newer, or an older one with your system's security updates (`bwrap --help` lists the option). Without it they stop with `sandbox unavailable: this bubblewrap cannot be given folders safely`.
- `passt`, for nodes with network and package installs: `sudo apt install passt`. Network also needs `nft` and `ip`: `nft --version`, `ip -V` (`sudo apt install nftables iproute2`).
- A systemd user session: `systemctl --user status` works.

`bwrap --version` succeeding does not prove user namespaces work: AppArmor can block unprivileged bwrap, and the startup test says so. The real check is `GET /api/sandbox` (with your token). It answers `{"available", "network", "reason", "network_reason"}`: `reason` says why code nodes cannot run, and `network_reason` why network nodes cannot (for example "network helper failed: no nft command to block the home network"). The canvas notice shows the same reason. If `available` is false, code nodes fail with `sandbox unavailable: <reason>` and the canvas shows a notice; everything else keeps working. If only `passt` is missing, `network` is false: code nodes without network run, and nodes with network and package installs fail with `sandbox unavailable: no network helper (install passt)`.

If the reason is that your account has no D-Bus (Debian's cloud images have none), install the package `dbus-user-session`. It starts at your next login; to start it now, run `systemctl --user daemon-reload` and `systemctl --user start dbus.socket`. Then restart TeamAI, which looks only when it starts.

On a Mac nothing has to be installed for the sandbox, but the backend must run on a self-contained Python, such as the one `uv python install` brings; Homebrew's does not work in it. See "The sandbox on a Mac" in Security for what differs.

## Setup

```bash
python -m venv backend/.venv
backend/.venv/bin/pip install -e "backend[dev]"
cd frontend && source ~/.nvm/nvm.sh && npm ci
```

Copy `.env.example` to `.env` and fill in the provider keys you need. All are optional; the `fake` provider needs none:
`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `DEEPINFRA_API_KEY`, `TOGETHER_API_KEY`, `OPENROUTER_API_KEY`.

## Run in development

Backend with reload on 7440, Vite on 7441:

```bash
scripts/dev.sh
```

Open `http://localhost:7441/?workflow=example-loop`. `dev.sh` exports `HARNESS_DATA_DIR=<repo>/data`.

### Where workflows live

Your workflows save themselves on every edit into `data/workflows/` (gitignored). `workflows/` in the repo holds the shipped examples and is never written: editing an example saves your copy into `data/workflows/` under the same name, and from then on your copy is the one opened (delete it to get the example back). Set `HARNESS_USER_WORKFLOWS_DIR` to keep them elsewhere.

### The workflow picker

The workflow name in the top bar opens a picker of every workflow. The live ones (an Operator running, or a run in progress) come first, marked, and the button counts how many other workflows are live. Below the list, and in the canvas's right-click menu:

- `New…` asks for a name and opens an empty workflow.
- `Open…` picks a workflow file from the computer and saves it as a new workflow (under a free name if the name is taken).
- `Export` downloads the workflow on screen as `<slug>.json`.
- `Delete…` asks first, then deletes the workflow on screen and opens the most recently edited one left. On your copy of an example it deletes only your copy, and the example comes back as it shipped. A shipped example itself cannot be deleted, and a workflow with its Operator or a run going is refused until both are stopped.
- `Rename…` asks for a new name and moves the workflow to the address made from it, with everything kept: its runs, memory and settings, the Operator's conversation, its tickets and proposals. It is refused while the Operator or a run is going, for a name another workflow already has, and for examples and your copies of them. Old links to the workflow stop working.

- `Storage…` lists the Storage folders that no node points to any more, with their size, and deletes them. A new or imported workflow cannot take the name of a deleted one that left files there.

Right-clicking a block also offers `Duplicate` (a copy beside it, without wires) and `Remove` (same as the `Delete` key). Goal and Operator have neither, since a workflow has one of each.

## Signing in

Nothing is served to a browser or a script without a token, on localhost too. The owner token is created on first start at `~/.config/harness/owner_token` (mode 600, never inside the repo). Print the sign-in URL and open it once in each browser. The dev UI and the production UI each need it, and so do `localhost` and `127.0.0.1`:

```bash
scripts/login.sh            # dev UI on 7441
scripts/login.sh 7440       # production UI served by the backend
```

For scripts, send it as `Authorization: Bearer $(cat ~/.config/harness/owner_token)`.

To sign in from a phone, see the phone access page.

## Production

The backend can serve the built UI itself:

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
