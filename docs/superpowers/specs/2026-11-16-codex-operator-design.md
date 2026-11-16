# Codex Operator, one Operator setup, and a key proxy for OpenCode

Date: 2026-11-16. Status: design, awaiting the owner's approval.

## Intent

The previous slice (`2026-11-16-operator-agents-design.md`, merged as PR #5) put the Operator behind
an agent adapter and shipped two adapters: Claude Code and OpenCode. Two things are still missing.

1. **Subscriptions other than Claude.** The owner pays for ChatGPT Plus. Codex CLI signs in with a
   ChatGPT account, so a Codex Operator runs on that subscription instead of on per-token API billing.
   The owner said at the start of this work that it would be a shame not to use a subscription they
   already pay for.
2. **OpenCode's key exposure.** In setup 2b an OpenCode Operator can read its own provider key (the
   key is in its server's environment). Today the guide asks for a spending cap at the provider. The
   owner wants the key masked.

The owner also decided that **setup 2a ends**. It was temporary. Every Operator runs as the
`harness-operator` OS user.

This design has three parts, built and merged in this order, one PR each:

1. **Remove setup 2a.**
2. **The Codex adapter.**
3. **The key proxy for OpenCode.**

Identity federation (short-lived provider tokens instead of keys) is the next step after this design.
It is not part of it. See "Federation, next".

## Goals

1. The Operator always runs as `harness-operator`. Start refuses with a clear message when setup 2b
   is not configured.
2. A workflow can choose **Codex** as its Operator agent, alongside Claude Code and OpenCode. A Codex
   Operator does everything the other two do for the owner:
   - it runs in the same terminal pane, live, and the owner can type into it;
   - it gets the same harness tools;
   - it is woken by the same wakes, including while it is busy;
   - editing and monitoring modes are enforced;
   - its replies reach the replies list and Telegram;
   - it resumes its conversation after a Stop, a mode switch or a backend restart.
3. A Codex Operator uses the owner's ChatGPT login, made once, shared by every workflow, the same way
   the Claude Code Operator uses one Claude login made once as `harness-operator`.
4. An OpenCode Operator never holds a real provider key. It holds a token that is valid for one Start,
   for one model, up to a spending cap set per workflow.
5. The proxy gets its credentials through a pluggable source, so federation can be added per provider
   later without changing the proxy.

## Non-goals

- Identity federation. That is the next design.
- Showing the Codex allowance (percent used of the 5-hour and weekly windows) anywhere in team-ai.
  Claude Code's limits are not shown either. It is a possible follow-up for both.
- Any special handling when a subscription's allowance runs out (see "Codex adapter: allowance").
- A Codex login flow in the canvas.
- Spending caps for Claude Code or Codex. Both run on subscriptions, with no API spend.
- Spend totals across Starts, days or months. Those belong to the cap set at the provider.
- Other agents (Gemini CLI, Goose, …).

## Anti-goals

- Any change in what the Claude Code Operator does, other than refusing to start without setup 2b.
- A real `codex` or `opencode` process, or a paid call, in the automated tests.
- The owner's ChatGPT tokens, or a provider key, in argv, logs, the repo, the pane, or a file other
  users can read.
- A real provider key reachable by `harness-operator` through any path: its environment, its files,
  its config, `/proc`, or the proxy.
- A Codex Operator that ever stops to ask an approval question.
- The proxy reachable from another machine.
- Weakening monitor mode. The backend's 403 refusal stays the real guard.

## What the spike proved (2026-11-16, Codex CLI 0.169.0, ChatGPT Plus)

Run in a scratch `CODEX_HOME`, since deleted, as the owner (not as `harness-operator`):

- `codex app-server --listen unix://PATH` serves JSON-RPC over WebSocket. Several clients can connect
  at once, and all of them receive the thread's events. The socket's folder must be private (0700),
  or the server refuses to start.
- **Sign-in:** `account/login/start` with `{"type":"chatgptDeviceCode"}` returns a URL and a code. The
  owner entered the code on their phone, and `account/read` then reported type `chatgpt`, plan `plus`.
  The login is stored in `CODEX_HOME/auth.json` (mode 0600). `codex login --device-auth` is the
  command-line form of the same flow.
- **Turns:**
  - `thread/start` (with `cwd`, `approvalPolicy: "never"`, `sandbox`) returns a thread id.
  - `turn/start` on that thread ran a real turn on the Plus account and answered in about 5 s.
- **Events:** the backend received `thread/status/changed` (`active` / `idle`), `turn/started`,
  `item/completed` with an `agentMessage` (the reply text), `turn/completed`, and
  `account/rateLimits/updated` (5-hour and weekly windows, percent used). No polling.
- **The pane:**
  - `codex --remote unix://PATH resume THREAD_ID`, run in a real terminal, showed the conversation.
  - A second `turn/start` sent by the backend (a `[harness wake] …` message) appeared in the pane on
    its own, with Codex's answer. Each was shown once.
- **Side threads:** during that turn, a second thread id went active and then idle. It left no saved
  conversation, so it is Codex's own short-lived side job. The adapter must ignore events for any
  thread other than its own.
- **Busy wakes:** the protocol has `turn/steer` (needs the active turn's id) for a message sent while
  a turn runs. It was not tried live.
- **Permissions:** the protocol has permission profiles with per-path `read` / `write` / `deny` entries
  and glob patterns, enforced by Codex's sandbox, and an approval policy of `never`. Not tried live.

Not proven, and the builder checks each one first (see "Left to the builder"):

- running the server as `harness-operator` and reaching it from the backend, which runs as the owner;
- the sandbox under sudo-rs;
- the profile syntax for the denies.

## Part 1: remove setup 2a

**Behaviour:**
- Start refuses with HTTP 409 when `HARNESS_OPERATOR_OS_USER` or `HARNESS_OPERATOR_DIR` is unset:
  "The Operator runs as its own OS user: run `sudo scripts/setup-operator-user.sh`, then set the
  variables it prints in `.env` (see docs/guide/operator.md)."
- Nothing else in team-ai depends on the Operator, so workflows still run without setup 2b.

**What goes:** every code path for an Operator that runs as the owner. They are found today by
`settings.operator_os_user` being unset:
- the transcript lookup in `claude_code.py` (`resumable`);
- the 0600 file mode in `files.py`;
- the direct, non-sudo launch and kill paths of both adapters;
- the 2a branch of the boot cleanup of leftover OpenCode servers;
- the 2a branch in `sandbox/paths.py`.

**The "exposed" flags:**
- `api/secrets.py` and `github/service.py` report `exposed` when the Operator would share the owner's
  user.
- The flag also drives guards that refuse with 409:
  - saving a GitHub token (`api/github.py`);
  - sending a ticket (`api/tickets.py`);
  - setting the build routine (`api/build.py`);
  - starting a Codespace (`api/codespaces.py`, `codespaces/service.py` `_guard`).
- Those guards existed because an Operator running as the owner could read those tokens. After this
  part, an install without setup 2b has no Operator at all, so nothing agentic can read them.
- So the flag, the guards and the frontend warning are all removed, and their tests are deleted.
  *(My call.)*

**Tests:** tests that start an Operator use the existing `fake_sudo.py`. Tests of 2a-only behaviour
are deleted.

**Guide:** `docs/guide/operator.md` describes one setup, and the setup script's run becomes a
required step.

## Part 2: the Codex adapter

### Settings and UI

- `operator_agent` gains a third value, `"codex"`. The Agent select on the Operator node lists Codex.
  The badge reads `<state> · Codex`.
- **Model:**
  - `operator_model` is used by Codex too, as a Codex model id.
  - Empty means Codex's own default. That is the expected setting for a Plus account.
  - The Model field shows no suggestions for Codex. *(My call. Its `model/list` could fill them
    later.)*
- **Resume:** each agent resumes its own last conversation, as now. A Codex session id is the thread
  id, a UUID.

### Sign-in

- Like Claude Code: the owner signs in once, as `harness-operator`, in a terminal:
  `sudo -iu harness-operator /var/lib/harness-operator/.local/bin/codex login --device-auth`.
- The login lives in `harness-operator`'s own `~/.codex`, mode 700 like the rest of that home. Every
  workflow's Codex Operator uses that one folder: the login, and every workflow's conversations.
  *(My call, for consistency with Claude Code.)* Claude Code already works this way: all its
  Operators share one `~/.claude`, so one workflow's Operator can see another's conversations. That
  isn't a new exposure, because every Operator is the same OS user.
- Several Codex servers, one per running workflow, share that login file. Codex locks it
  (`auth.json.lock`) and is routinely run as several processes at once. The builder confirms in the
  first spike that two servers stay signed in across a token refresh. If they don't, each server
  gets its own `CODEX_HOME` with the login file linked in, and the builder records which was used.
- At Start the adapter asks the server for the account (`account/read`). With no account, Start
  refuses (409) with that exact command in the message.
- The canvas never shows a sign-in flow.

### Processes

Both run as `harness-operator` through sudo, as the OpenCode adapter's do.

1. **The server:**
   - The command is `codex app-server`, listening where the backend, which runs as the owner, can
     reach it.
   - The owner cannot open a socket inside `harness-operator`'s private folders. So the planned
     transport is `--listen ws://127.0.0.1:<free port>` with Codex's capability-token WebSocket auth
     (`--ws-auth capability-token --ws-token-file <file>`).
   - The token is random per Start. The backend writes the token file into the workflow's operator
     dir, readable by `harness-operator` only.
   - If the builder finds a unix socket the owner can reach without weakening Codex's own check, that
     is equally fine. Either way, no other local user can drive the server.
   - The per-workflow settings are passed as `-c key=value` overrides at server start:
     - the `harness` MCP server;
     - the approval policy `never`;
     - the sandbox profile for the mode.
   - **Never a secret in argv:** argv is readable by every local user in `/proc/*/cmdline`. The
     Operator's harness token and the capability token reach the processes through the environment
     (passed through sudo the way OpenCode's variables are) or through files readable only by
     `harness-operator`. The MCP server's entry names an environment variable for the token; it
     never carries the token's value.
   - The server is recorded in `operator_sessions.server_pid` and `server_start`, so the existing boot
     cleanup kills one left over by a backend crash.
2. **The pane:** `codex --remote <address> resume <thread id>`, in the workflow's repo dir, given the
   capability token through `--remote-auth-token-env`.

The backend keeps one WebSocket client open to the server for the life of the Start.

### Instructions and skill

- The operator prompt (`files.system_prompt`) goes in as the thread's `developerInstructions`.
- The operator skill goes in as an extra skill root, if Codex's skill mechanism (`skills/extraRoots`)
  works for this. Otherwise it goes appended to the developer instructions. *(Builder's call, after
  checking.)*
- The MCP server runs in its plain mode (no Claude channel), as for OpenCode.

### Modes

The same rules the other two adapters enforce, carried by a Codex permission profile:
- writes denied to `workflows/**`, `data/**`, `config/**` and `.env`;
- reads and writes denied to the tokens and tickets dirs;
- in monitor mode, no shell commands and no file writes at all. Codex's read-only sandbox, plus a
  deny on its shell, if the profile allows that.

**Monitor mode requires Codex's sandbox.** Monitor mode for Codex runs only inside Codex's read-only
sandbox: no writes anywhere and no network for its commands. Shell commands are allowed inside that
sandbox, because they can only read. If the profile can also deny the shell outright, it does.
- **If the sandbox can't run as `harness-operator`:** Start in monitor mode refuses for Codex with
  "Codex's sandbox does not work on this machine: use edit mode or another agent." It doesn't fall
  back to full access, because that would weaken monitor mode. *(My call.)*
- **Edit mode** may fall back to full access (see "Left to the builder").

The approval policy is always `never`, and any approval request that still arrives is refused at once.
The backend's 403 stays the real guard for workflow edits, as for the other agents.

### Wakes

- **Delivery:**
  - When the thread is idle, a wake is sent with `turn/start`.
  - When it is busy, a wake is sent with `turn/steer`, using the active turn's id from
    `turn/started`.
  - The text is prefixed `[harness wake] `, as for OpenCode.
- **Order:** wakes are delivered in order and held during a Stop, using the existing `_push_wakes`
  loop.
- **When a wake counts as delivered:** when the server accepts the request.
- **Steer race:** if a steer is refused because the turn just ended, the wake is retried as a
  `turn/start`.
- **Errors:** connection errors are retried as for OpenCode.

### Status and replies

- **Status:**
  - `idle` / `busy` come from `thread/status/changed` for the adapter's own thread.
  - `disconnected` means the server's socket closed.
  - Events for any other thread are ignored.
- **Replies:** the text of the last `agentMessage` item of each completed turn goes to the existing
  replies path, so the replies list and Telegram work unchanged.
- **Voice:** `send_text` sends the transcript the same way as a wake, without the prefix.
- **Flags:** `has_menus` is false and `writes_to_pane` is false, as for OpenCode.

### Allowance

The owner chose the same behaviour as Claude Code, which today is no special handling at all:
- Codex shows its own limit error in the pane.
- A wake whose turn is refused because the allowance is used up counts as delivered. It is not
  retried. The backend logs it once. *(My call. Retrying would hammer a limit that lasts hours.)*

### Setup script

`scripts/setup-operator-user.sh --codex PATH`:
- copies Codex into `harness-operator`'s home;
- adds it to the sudo rule that already covers `claude` and `opencode`;
- keeps the rule on a re-run without `--codex` while the copy exists, as `--opencode` does.

Codex needs no `env_keep` line.

The npm package is a Node wrapper around a native binary. The builder decides which of the two to
copy, and must make sure the copy runs as `harness-operator` without the owner's Node install.

## Part 3: the key proxy for OpenCode

### What changes for OpenCode

- The OpenCode server no longer gets the provider key, and the sudoers `env_keep` line for provider
  keys goes. On the next run of the setup script, the line is removed.
- OpenCode's config points the chosen provider at the proxy:
  - its base URL is the proxy's address for this Start;
  - its API key is the Start's proxy token, which is random, made at Start, and forgotten at Stop.
- This applies to every provider with a key: OpenAI, Anthropic, OpenRouter, DeepInfra, Together.
- A provider without a key (`local`) is reached directly, as now.
- The 2b key note on the Operator node ("This Operator can read its provider's API key…") is replaced
  by the cap field. The guide's paragraph on key exposure is rewritten to say what the token can
  still do: spend, up to the cap, while the Operator runs.

### The proxy

- **Where it runs:** in the backend's own process, as the owner. It is reachable only on the loopback
  interface. Requests from any other address are refused before the token is looked at. Whether it
  is a route on the main app or its own loopback listener is the builder's call. The main app is
  reachable from the phone, so a route there must refuse any request that does not come from
  loopback.
- **What it forwards:** the provider's native API, unchanged, streaming included. There are two
  provider kinds in `config/models.yaml`, and the proxy handles both:
  - `anthropic`: the key goes in the `x-api-key` header;
  - `openai_compat`: the key goes as `Authorization: Bearer`.
- **Which requests:** an allowlist, so nothing can spend outside the cap. *(My call.)*
  - **Generation endpoints the proxy can price:**
    - Anthropic `POST /v1/messages`;
    - OpenAI-style `POST /chat/completions` and `POST /responses`. Responses reports usage in its own
      format, in `response.completed` when streamed, and the proxy parses that format too.
  - **Free reads:** `GET` on the models list, forwarded without counting.
  - **Everything else is refused** with "not allowed through the Operator proxy". That covers
    embeddings, images, audio, files and batches.
  - **OpenCode's side calls:** OpenCode also makes calls for titles and summaries, normally on a
    smaller model. Its config sets that small model to the workflow's model, so those calls pass the
    model check and are counted.
- **What it checks**, in this order. Each failure is an HTTP error whose body names the reason, and
  OpenCode shows that error in the pane.
  1. The token belongs to a running Start.
  2. The request is for that Start's provider.
  3. The request's model is that Start's model. The model is in the JSON body for both kinds.
  4. The Start has not reached its cap.
- **What it never does:** log, echo or return the real key or the token.

### The credential source

The proxy asks a credential source for the header to attach. This design has one source:
- it reads the key from `.env` by the provider's `api_key_env`, read fresh at each Start as today;
- a missing key makes Start refuse with "set X in .env", as today.

The interface takes a provider name and returns the header. A federated source added later implements
the same interface.

### The cap

- **Setting:** `workflow_settings` gains `operator_cap_usd`. The default is **5.00**, and empty means
  no cap.
  - It is shown on the Operator node as `Cap per Start ($)`, only when the agent is OpenCode.
  - It can be changed only while the Operator is stopped, like the agent and model.
- **Counting:**
  - The proxy reads the token usage reported in each response and prices it with the model's
    `input_per_m` / `output_per_m` from `config/models.yaml`.
  - For a streamed OpenAI-style response, the proxy asks the provider to include usage at the end of
    the stream (`stream_options.include_usage`) and strips that extra chunk if OpenCode did not ask
    for it.
  - For a streamed Anthropic response, usage comes in the stream's own events.
- **Reaching the cap:** once spend reaches the cap, further requests are refused with "spending cap
  of $X for this Start reached: Stop and Start again to reset." A request already running finishes,
  so spend can go over the cap by one request.
- **The count itself:** spend is kept in memory, per Start, and it resets at Start.
- **A model with no price:** with a cap set, Start refuses when the model has no price, or a price of
  0 (the `# fill in` entries): "add a price for this model in config/models.yaml, or clear the cap."
- **Usage missing from a response:** the request counts at the price of its input estimate plus the
  request's `max_tokens`. If even that is missing, the proxy refuses further requests for the Start:
  it fails closed. *(My call.)*

## Federation, next

This is not part of this design, but this design must leave room for it. Research on 2026-11-16 found:

- **Anthropic:**
  - accepts any https OIDC issuer, and also an uploaded key set;
  - exchanges via `POST /v1/oauth/token` (jwt-bearer);
  - access tokens last 60 s to 24 h;
  - is set up by an organization admin.
- **OpenAI:**
  - officially supports only the issuers its guides list;
  - has a token exchange via `auth.openai.com/oauth/token`, with tokens lasting at most 1 h;
  - needs OpenAI support to enable a self-hosted issuer.
- **OpenRouter:**
  - accepts any https issuer, with the keys fetched from its discovery document;
  - requires the Business or Enterprise plan, and a key owned by an organization;
  - access tokens last at most 15 minutes.
- **GitHub Models** was retired on 2026-07-30.
- **DeepInfra** stays on a key.

The plan for that next step:
- Each team-ai install is its own issuer.
- The backend holds the signing key in `data/`.
- The issuer URL is configured in `.env`; the owner's domain is never in the repo.
- The owner publishes the discovery document and public keys by hand.
- The federated credential source signs an identity token, exchanges it, caches the access token and
  refreshes it before it expires.
- It is enabled per provider, Anthropic first.

## Testing

- **A fake Codex app-server** (`backend/tests/operator/fake_codex.py`), like `fake_opencode.py`:
  - it speaks the JSON-RPC methods above;
  - it records what it received;
  - it can be told to be busy, to refuse a steer, to report no account, or to fail a turn with a
    usage-limit error.
- **The adapter's tests run against that fake through `fake_sudo.py`.** They cover:
  - Start, and Start refused with no account;
  - wakes when idle and when busy, plus the steer race;
  - wakes held during Stop;
  - replies, ignoring other threads, and voice;
  - resume, Stop and boot cleanup;
  - the mode's permission settings.
- **The proxy's tests use a fake upstream** for each provider kind, with and without streaming. They
  cover:
  - the real key reaching the upstream, and never the token;
  - every refusal: bad token, provider, model, cap, a non-loopback client, no price;
  - spend counting, including the stream-usage chunk being stripped;
  - nothing secret in the logs.
- **The OpenCode adapter's tests** change to assert that the server gets no key and a config that
  points at the proxy.
- **The setup script's tests** cover `--codex` and the removal of the `env_keep` line.
- **Frontend tests** cover the Codex agent option, the cap field shown only for OpenCode, and the 2a
  warnings gone.
- **Eyeball checks**, filed after each part's commit:
  - Part 1: Start refused without setup 2b.
  - Part 2: Codex starts in the pane; a wake reaches it while idle and while busy; its reply shows in
    the replies list; monitor mode refuses an edit without asking; a backend crash leaves no Codex
    server.
  - Part 3: an OpenCode Operator works through the proxy; it stops at a small cap; the operator user
    cannot find the key (`grep` over its `/proc/*/environ` and its files).

## Left to the builder

- **The transport between the backend and a Codex server run by `harness-operator`.** A WebSocket on
  loopback with a capability token is planned. Prove it with a short spike before anything else in
  Part 2 is built, including a real `codex --remote` pane run through sudo.
- **The Codex permission profile** that expresses the denies, and whether Codex's sandbox works for
  `harness-operator` under sudo-rs. If the sandbox can't run there:
  - edit mode falls back to `sandbox: "danger-full-access"`, which is what the other adapters
    effectively have, with the backend's 403 as the guard;
  - monitor mode refuses to start, as "Modes" says.

  Record which was used.
- **Where the proxy listens,** within the loopback-only rule.
- **Which part of the Codex npm package is copied.**
- **How the skill reaches Codex.**

## Risks

- **Codex's app-server is marked experimental, and its protocol changes between versions.**
  - Pin the version the adapter was built against in the guide and in the setup script's message,
    as for OpenCode.
  - The adapter refuses Start with a clear message if the version in the server's `initialize` reply
    has a different minor version from the one it was built against (`0.169`). On 0.x releases the
    minor version is the one that moves. Patch releases are accepted. *(My call.)*
- **The owner's ChatGPT login is shared by every workflow,** so one Codex Operator in a loop can use
  up the allowance for all of them. This is accepted, the same as with Claude Code.
- **Removing 2a breaks any install that never ran the setup script.** The Start refusal names the
  fix. Codespaces previews and cloud sessions do not run an Operator, but the builder confirms that
  before deleting the 2a paths.
- **The proxy is in the request path of every OpenCode call.** A bug there stops OpenCode Operators.
  Its tests use real streaming responses recorded from both provider kinds.
