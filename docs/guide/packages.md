# Packages

A package is one workflow, frozen at one saved version, with a small engine that runs it on a server without the canvas, the Operator or TeamAI. It serves its own signed webhook, runs what is posted to it, sends results out with Webhook post, and reports failures and heartbeats back to TeamAI.

The engine is TeamAI's own run engine, started by `python -m app.package`. It is not a fork.

## What can be packaged

A package runs headless on a server, so TeamAI refuses a workflow that needs a person, the owner's machine or code you have not approved. A refusal lists every reason, one line each, as `<path> (<type>): <reason>`, where a path inside a box or group reads `box.inner`.

Allowed: `goal`, `text`, `condition`, `loop`, `guard`, `python_code`, `storage`, `llm_call`, `webhook_input`, `webhook_post`, `agent_step`, `operator` (see below), boxes and groups, and library nodes.

Refused, with the reason shown:

- `human_input`, `display` and `picker`: needs a person.
- `codespace`, `docker_service`, `app_service`, `image_edit`, `video_render` and `unhost`: needs the owner's machine.
- A library node whose spec uses the LAN, host ports, or a service that runs on your machine or on a Runpod pod: reaches the owner's machine or pods.
- Folder storage: it is on the owner's machine, so use managed storage.
- An `llm_call` on a local model, or on a provider that does not exist.
- An `operator` node that is wired to anything: a package has no Operator, so unwire it. An unwired Operator node is left out of the package.
- A node that is draft code, or whose config does not parse.
- Code that still waits for your approval: approve it in TeamAI, then build again.
- A node that never runs because it is fed by an unwired box input.
- An agent step or box agent with no profile, or a profile that does not exist.
- A workflow with no Webhook input, or with more than one (the rule from [Webhooks](webhooks.md)).

## Build a package

In `Settings → Packages`, pick a workflow and press Build. The Operator can do the same with its `build_package` tool, and see packages and instances with `list_packages`. Building changes nothing outside TeamAI. It is gated like a test run, so it is refused in monitor mode.

Each build gets the next package version number and is stored as `data/packages/<workflow>/v<N>.tar.gz`. The owner downloads it from the same page. The webhook name defaults to the workflow's slug cut to a valid name; a build may name another.

## What the archive holds

Everything is under a folder named `teamai-package/`:

- `manifest.json`: the workflow slug and revision, the package version, the TeamAI version, `engine_git` (the commit the engine was built from and whether `backend/app` had changes on top of it, or null without git), `python: ">=3.12"`, the node list, the library nodes, the services and their sites, the names of the secrets, providers and destinations it needs, the webhook name, the write nodes (`writes`), the agent steps, box agents and profiles, the storage nodes and the hashes of the approved code.
- `workflow.json`: the saved workflow.
- `profiles.json`: the agent profiles it uses.
- `library/<name>/v<N>.json`: every library node it uses, at the pinned version, frozen.
- `services.yaml` and `config/models.yaml`: the service and model catalogs it needs. `models.yaml` holds every provider of the shared catalog (TeamAI's own `config/models.yaml`, which is public), and of the providers you added yourself only those the workflow's LLM nodes use. A provider on your machine or network (localhost, a private, link-local, unspecified or tailnet address, also written IPv4-mapped or in a short or numeric IPv4 form such as `127.1`, a name with no dot, or a `.local`, `.lan` or `.ts.net` name) never ships, nor one whose address carries a user name or password: a workflow that uses one is refused.
- `engine/`: the files of `backend/app` that git tracks (never a stray file, bytecode or a symlink), and `engine/requirements.txt` with the backend's dependencies pinned to the versions TeamAI runs.
- `teamai-package.service`: a systemd user unit template.

**No secret value is ever in the archive.** The manifest carries secret names only, and `models.yaml` names the environment variable of a provider's key, never the key. Provider keys, the secrets library nodes use, destination secrets and webhook secrets stay in TeamAI's stores.

**What you typed into the workflow does travel with it.** `workflow.json` holds every node's config, text and code as saved. A URL with a password in it, an API key pasted into a Text node or into code, or a token in a Webhook input's sample body goes into the archive. Move such values into Secrets before you build, and keep the archive as private as the workflow.

Code runs only if its hash is in the manifest: a package runs the code you approved when it was built, and no more. Write nodes are approved by the package, because there is no one to ask. The manifest lists them under `writes` so you see them before shipping it.

## Run a package by hand

The normal way to run a package is the deployer (see [The deployer](deployer.md)): it does everything below for you, on a server or on this machine. Do it by hand only to run a package somewhere the deployer cannot reach.

You need Python 3.12 or newer on the server. Anything older stops at once with exit code 2 and "a package needs Python 3.12 or newer".

```sh
tar xzf <workflow>-v<N>.tar.gz
cd teamai-package
python3 -m venv ~/<name>-venv
~/<name>-venv/bin/pip install -r engine/requirements.txt
```

The package keeps its settings, secrets and data in a home folder of your choice. It makes the folders it needs, and keeps `secrets/` readable by its user alone.

```
<home>/settings.json
<home>/secrets/secrets.json          secrets the library nodes name, plus TEAMAI_HEALTH
<home>/secrets/hook-secrets.json     the signing secret of the package's webhook
<home>/secrets/destinations.json     where Webhook post sends
<home>/secrets/provider-keys/<provider>   one file per provider, holding its API key
<home>/data/                         runs.sqlite, storage, library environments, agent scratch folders
```

Both JSON secret files are one object. `secrets.json` maps secret names to values (`{"<NAME>": "<secret>"}`). `hook-secrets.json` maps the webhook's name to its signing secret (`{"<webhook>": "<secret>"}`); pick a long random one and give it to the senders. `destinations.json` maps each destination name to `{"url": "...", "secret": "<secret>"}`. A provider key may also come from the environment variable the catalog names for it (`api_key_env`).

`settings.json` has these fields, all optional, and an unknown field is refused:

| Field | Default | Meaning |
|---|---|---|
| `listen` | `["127.0.0.1:7450"]` | `host:port` entries the webhook listens on |
| `max_runs` | `2` | runs at once, at least 1 |
| `max_queued` | `20` | posts waiting, at least 1; one more gets 429 |
| `heartbeat_s` | `300` | seconds between heartbeats, from 30 to 604800 (7 days) |
| `teamai` | none | `{"url": "https://<machine>.<tailnet>.ts.net", "instance": "<instance>"}`, where health goes |
| `agents` | none | `{"provider": "<provider>", "model": "<model>", "max_tokens": 8000, "max_rounds": 20}`, needed when the workflow has an agent step or a box agent. The provider must be one the package's `config/models.yaml` ships |

A `listen` entry is `host:port`, with an IPv6 host in brackets (`[::1]:7450`). To listen on every interface, say so outright with `0.0.0.0:7450` or `[::]:7450`; an empty host is refused. The port is 1 to 65535.

Start it:

```sh
cd engine
~/<name>-venv/bin/python -m app.package serve --archive .. --home <home>
```

`serve` refuses to start, with exit code 2, when:

- `settings.json` does not parse, or a value is out of its bounds;
- `secrets.json`, `hook-secrets.json` or `destinations.json` is not valid JSON (`<file> is not valid JSON`), or is not a JSON object of names to values;
- the home lacks something the package needs. It prints one line for each, in this order (paths are under your home):
  - `secret <NAME>: set it in <home>/secrets/secrets.json`, for a secret a library node or service needs;
  - `provider key <provider>: write it to <home>/secrets/provider-keys/<provider>`, for a provider an LLM node uses, or the `agents` provider, with no key saved and none in its environment variable;
  - `destination <name>: add its url and secret to <home>/secrets/destinations.json`, for a destination that is missing or lacks its `url` or `secret`;
  - `hook secret <webhook>: add the webhook's signing secret to <home>/secrets/hook-secrets.json`;
  - `agents: set agents {provider, model} in <home>/settings.json`, when the workflow has an agent step or a box agent;
  - `agents provider <provider>: not in the package's config/models.yaml, pick one that is in <home>/settings.json`;
  - `teamai: set teamai {url, instance} in <home>/settings.json`;
  - `secret TEAMAI_HEALTH: set the health secret TeamAI showed in <home>/secrets/secrets.json`;
- a `listen` entry is not valid, or the webhook cannot listen (a port in use);
- the workflow no longer validates, or the archive cannot be read.

Without `teamai` set it will not start, so health is always on. When the package is stopped gracefully (SIGTERM, Ctrl-C, `systemctl stop`), a run still going is stopped, and its post is queued again, with the same body, when the package starts again: a sender that had its 202 still gets a run. A post is queued again at most twice: the third stop during it ends it, reported as a failure ("the package was stopped 3 times while this job ran"). The webhook binds its addresses before any run starts, so a port in use stops the package with nothing run. A run that was still going when the package died (a crash, SIGKILL, a power cut) is marked interrupted when it starts again and is reported as a failure.

Read what it has run:

```sh
~/<name>-venv/bin/python -m app.package runs --home <home>          # the newest 50
~/<name>-venv/bin/python -m app.package runs --home <home> --json
~/<name>-venv/bin/python -m app.package run  --home <home> <run id> # one run's events, as JSON lines
```

The package keeps its newest 200 runs.

The unit template `teamai-package.service` runs the same command as a systemd user service with `Restart=on-failure`. Its `{python}`, `{archive}` and `{home}` placeholders are for you to fill in (the venv's python, the extracted `teamai-package` folder and the home, as absolute paths), and the deployer (a later part) will fill them in itself. To install it, as the user that runs the package:

```sh
mkdir -p ~/.config/systemd/user
cp teamai-package.service ~/.config/systemd/user/    # with the placeholders filled in
systemctl --user daemon-reload
systemctl --user enable --now teamai-package
loginctl enable-linger <user>                        # once, so it runs with no one logged in
```

`systemctl --user stop teamai-package` stops it gracefully: a run under way is stopped and its post runs again at the next start.

### Upgrading

A new build is a new package version, and an instance belongs to one version: TeamAI refuses health posts from any other. To upgrade, make a new instance of the new version in `Settings → Packages` and copy its new health secret. On the server, unpack the new archive, set `TEAMAI_HEALTH` and `teamai.instance` to the new instance's, and restart. There is no way yet to point an existing instance at another version; delete the old instance once the new one reports.

### What the sandbox needs

Code nodes in a package run in the same sandbox as in TeamAI, and the server needs the same pieces: bubblewrap, `passt` (with `nft` and `ip`) for nodes with network, and a systemd user session with its D-Bus (`dbus-user-session` on Debian and Ubuntu). On a server there is usually no login, so also turn on lingering for the user that runs the package (`loginctl enable-linger <user>`, once, by someone allowed to), or the user session and the package stop when the last login ends. The details and the check are in [Setup and run](setup-and-run.md#sandbox-requirements). If the sandbox cannot start, the package still serves, and a code node fails with `sandbox unavailable: <reason>`.

A package's sandbox units use their own prefix and slice, made from the package's slug and a short hash of its home (`teamai-pkg-sbx-<hash>-<slug>-` and `teamai-pkg-<hash>_<slug>.slice`). A package started on the same machine as TeamAI never touches TeamAI's sandboxed runs, and two packages on one server, or two homes of one package, never touch each other's.

## The package's webhook

The package listens on `127.0.0.1:7450` by default. `POST /hooks/<webhook>` takes the same signed post as TeamAI's [webhooks](webhooks.md), with the same headers, the same 5 minute window, the same 256 KB cap, and its own signing secret from `hook-secrets.json`. The body becomes the Webhook input's `body`.

The answer is `202 {"job_id": ...}`, not a run id, because a post may wait in the queue. A post may carry `X-TeamAI-Post-Id`; a retry with the same id answers `200 {"job_id": <first>, "duplicate": true}` and starts nothing. The others are the same as TeamAI's: 401 for a bad signature or timestamp, 400 for a body that is not JSON or a bad post id, 404 for another name, 409 for a post already taken, 413 over 256 KB, and 429 when the queue is full.

`GET /health` answers `{"ok": true, "package": <slug>, "version": <N>}` and needs no signature. Queued jobs survive a restart.

Like TeamAI, the webhook does not make itself reachable from other machines. Keep it on loopback and put `tailscale serve` in front of it, as in [Phone access](phone-access.md) and [Webhooks](webhooks.md), or add the server's tailnet address to `listen`. Never expose it with Tailscale Funnel or a public proxy. The signature covers the timestamp and body only, so post to whatever address reaches the package.

## Webhook post and destinations

`webhook_post` has an input `body` (json), an output `reply` (json) and a `destination` setting. It sends the body, signed, to a destination by name.

In TeamAI, destinations are set in `Settings → Webhooks` (a name, an `http(s)` address and the secret to sign with, shown never again). In a package they are the entries of `destinations.json`, so the same workflow posts to TeamAI's webhook from either place. The workflow holds only the name.

In a package a post is queued and the node finishes at once, with `reply` holding `{"queued": "<post id>"}`. The outbox sends it from a file in `runs.sqlite`, signed, with an `X-TeamAI-Post-Id`:

- A row that fails is retried after 5 seconds, doubling to 600 seconds. A failing row holds back the later rows for the same destination, so an outage never reorders them.
- A row not sent in 7 days is dropped, and logged.
- A row the receiver refuses with 400, 413, 415 or 422 is dropped, because sending it again cannot help.
- Failures are logged without the URL, which may carry a password.

## Health

TeamAI hears its packages. In `Settings → Packages`, make an **instance** of a build: a name and the package version it runs. TeamAI shows its health secret **once**; copy it then. On the server, set it as `TEAMAI_HEALTH` in `secrets.json`, and set `teamai.url` and `teamai.instance` in `settings.json`.

The package posts, signed with that secret, to `<teamai url>/package-health/<instance>`:

- a **failure**, for every failed run: the run, the node and the error (cut at 8000 characters);
- a **heartbeat** every `heartbeat_s` (300 by default), carrying the interval and the time of its last completed run. A new heartbeat replaces one still waiting in the outbox.

Reports go through the outbox, so a failure that happens while TeamAI is off arrives, in order, once it is back.

TeamAI marks an instance **silent** after three missed heartbeat intervals. Silence counts from the last post TeamAI received from it, so a new instance is never silent before its first heartbeat. Only the time TeamAI itself was up counts, so a TeamAI that was off does not call every package silent when it starts again. An instance is checked once a minute.

A failure, a silence, and a return after silence each make one incident:

- one wake to the workflow's Operator, on the `package` port (informational: nothing to emit or mark done);
- one Telegram message to the owner.

More failures during an open incident are counted, not announced again. A failure closes when a run completes after it. A heartbeat that comes after silence says the package is back, once. A heartbeat or failure from a different package or version than the instance's is refused with 400; each post carries its package's slug and version.

Delete an instance in the same section; its secret goes with it.

## Agents in a package

A package has no Operator, so it runs its own agents through the model API, with the provider and model from `agents` in `settings.json`, and the provider's key in `provider-keys/`.

- **Agent steps.** The step's instructions and inputs go to a model, which must answer through an `answer_step` tool. The answer is checked against the step's output and schema as in TeamAI, and the reason is fed back so the model can try again. A step's whole run is limited to 30 minutes, and to `max_rounds` rounds; a step that never answers validly stops its run with a reason, which is reported as a failure.
- **Box agents.** When something fails in a box that has an agent, the agent looks into it, with `get_box`, `get_run` and `done`. Its only action is `rerun_step`; `run_tests`, `restart_service` and `stop_service` are not offered, because tests live in TeamAI and a package has no services. An agent may start at most 3 reruns, and works for at most 30 minutes. A failure it is handling reaches you in its summary, not as a second report.
- **Tools** are only what the profile allows. `web` gives `fetch_url`, which reads public https pages only (port 443, no user info, up to 3 redirects, 1 MB), and, when the agent's provider is Anthropic, the provider's own `web_search` (at most 5 searches). `files` gives read, write and list in a scratch folder of that run.
- A turn runs at most 20 tool calls. The rest get an error.

The manifest lists the steps, boxes and profiles under `agents`, and notes the actions offered.

## Not yet

Putting a package on a server from TeamAI, updating and rolling it back, are the deployer, a later part. Until then you unpack and run it as above.
