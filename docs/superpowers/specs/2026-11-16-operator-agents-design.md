# Operator agents: Claude Code and OpenCode behind one interface

Date: 2026-11-16. Status: design, awaiting the owner's approval.

## Intent

team-ai is open source (MIT when this was written, AGPL-3.0-only since 2026-11-19), and the owner wants anyone to be able to run it freely. Today the only part that
needs Claude is the **Operator**, the resident agent that builds and watches a workflow. It is a Claude
Code session, launched with Claude Code's flags and settings, and woken through a notification only
Claude Code understands. Someone without a Claude subscription can run workflows but has no Operator.

This slice puts the Operator behind an **agent adapter** and ships two adapters:

- **Claude Code**, exactly as today. Anyone with a Claude subscription should keep using it.
- **OpenCode** (MIT, v2), an open-source terminal agent that works with almost any provider: OpenAI,
  Anthropic, OpenRouter, any OpenAI-compatible service such as DeepInfra, and local models.

The chain of command stays as it is, and it does not depend on the agent: the owner is in charge of
the Operator, and the Operator is the only one that builds and changes the workflow. Agents inside a
workflow (LLM call nodes) answer to the workflow the way the Operator answers to the owner. That
rule is the subject of a later slice, not this one.

## Goals

1. Each workflow chooses its Operator agent, Claude Code or OpenCode, and for OpenCode a model
   (`provider/model`, for example `openai/gpt-5.4-mini`).
2. An OpenCode Operator does everything the Claude Code Operator does for the owner:
   - It runs in the same terminal pane, which the owner watches live and can type into.
   - It gets the same harness tools.
   - It is woken by the same wakes, including while it is busy.
   - Editing and monitoring modes are enforced the same way.
   - Its replies reach the replies list and Telegram the same way.
   - It resumes its conversation after a Stop, a mode switch or a backend restart.
   - It runs as the owner (setup 2a) or as `harness-operator` (setup 2b).
3. The Claude Code Operator behaves exactly as it does today. Its tests keep passing, or change
   only because code moved.
4. Adding a third adapter later (Codex, or an ACP-based chat pane) means writing one adapter, not
   touching the wake queue, the API or the UI again.

## Non-goals (this slice)

- Codex CLI, Gemini CLI, Goose, or any other agent.
- A chat pane. Both adapters here have a live terminal interface. The chat pane is the fallback
  for agents without one, and belongs to a later slice.
- A built-in agent loop (a "resident" without any CLI). OpenCode is expected to cover API-key users.
- Rules for agents inside workflows (LLM call nodes).
- Showing OpenCode's own cost or token counts in team-ai.
- The phone's choice-menu buttons for OpenCode (see "Owner input" below).
- Changing what wakes say, or which events wake the Operator.

## Anti-goals

- Any change in behaviour for an existing Claude Code Operator.
- A real `opencode` process or a paid API call in the automated tests.
- Provider API keys written into the repo, into logs, into argv, or into a file other users can read.
- An OpenCode Operator that ever stops to ask a permission question. It must run unattended, like
  the Claude Code one, with denies enforced silently.
- Weakening monitor mode. The backend's 403 refusal stays the real guard for both agents.

## What the spike proved (2026-11-16, OpenCode v2.3.0, GPT-5.4 mini, about $0.03)

All of these were run by hand; the throwaway files are outside the repo.

- `opencode serve --hostname 127.0.0.1 --port N` runs a server, with HTTP Basic auth (user `opencode`,
  password from `OPENCODE_PASSWORD`).
  - `OPENCODE_CONFIG_CONTENT` (inline JSON) gave it a stdio MCP server, a model and a permission set.
  - `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME` and `XDG_CACHE_HOME` kept all of its state
    out of the user's home.
- `POST /api/session` with `{"title", "location": {"directory"}}` created a session; its id looks like
  `ses_…`.
- `opencode --server <url> --session <id> <dir>`, run in a PTY, showed that session live, with
  `harness — Connected` for the MCP server and the model name.
- **Wakes:** `POST /api/session/{id}/synthetic` with `{"text", "description", "delivery": "queue"}`.
  - The wake appeared live in the pane as `◈ <description>`.
  - The agent called the MCP tool and answered in the pane.
  - Each MCP tool call carried `_meta["ai.opencode/sessionID"]`.
- **Busy:** a second wake sent mid-turn with `"delivery": "steer"` was slotted into the running turn and
  answered before it ended.
- **Permissions:** an ordered `permissions` array (`[{action:"*",resource:"*",effect:"allow"}, {action:
  "shell",…,effect:"deny"}, {action:"edit",…,effect:"deny"}]`) refused shell without asking, and the agent
  fell back to a read.
- **Resume:** after the server was stopped and restarted on the same data dirs, the TUI with
  `--session <id>` showed the full history. A wake sent after the restart was answered from that history.
- Endpoint shapes were read from the server's own `GET /openapi.json`. The builder should read that file
  from the pinned version, not the website, because half of opencode.ai still documents the V1 API.

Not tested in the spike: the SSE event stream (`GET /api/event`), running as another OS user, skills,
and which instruction files OpenCode reads from the working directory.

## Where Claude Code is assumed today

A read of the code on 2026-11-16 found these couplings. Each one must end up inside the Claude Code
adapter or be made agent-neutral.

- **Launch** (`backend/app/operator/files.py`, `service.py`):
  - `claude_command` and `operator_claude` (`config.py:35, 47`).
  - The argv: `--mcp-config`, `--dangerously-load-development-channels server:harness`, `--settings`,
    `--add-dir`, `--append-system-prompt`, `--resume` (`files.py:106-117`).
  - The Claude settings JSON with allow/deny rules and the Stop hook (`files.py:69-91`).
  - The `mcp.json` `mcpServers` schema (`files.py:94-103`).
  - Auto-pressing Enter on the development-channels prompt by scanning the scrollback (`service.py:45-57`,
    `181-185`).
- **Session identity:**
  - The MCP server walks parent pids to `~/.claude/sessions/<pid>.json` and reports pid, session id and
    status over the channel socket (`mcp_server.py:633-695`).
  - `service.py` checks `~/.claude/projects/*/<id>.jsonl` to decide resumability and expects UUID session
    ids (`service.py:26, 94-106, 262-274, 301-332`).
  - Stop's forced kill targets that reported pid (`service.py:225-241`).
- **Wake delivery** (`mcp_server.py:28-43, 205, 283-334`, `wake.py:98-106`):
  - the `notifications/claude/channel` method;
  - the `experimental.claude/channel` capability;
  - the legacy protocol pinning;
  - the 8 s startup grace;
  - `meta` coerced to strings;
  - the INSTRUCTIONS text about `<channel>` blocks.
- **Replies:** `reply_hook.py` is a Claude Code Stop hook. It reads the hook's stdin and the Claude
  transcript JSONL, and posts to `/api/workflows/{slug}/operator/reply`.
- **Status:** `starting / idle / busy / disconnected` is derived from Claude's session reports
  (`service.py:307-335`).
- **Owner input:**
  - Voice is typed into the PTY as a bracketed paste plus a delayed Enter (`api/voice.py:29-33, 104-109`).
  - Keys `1`-`9` and Esc are sent for Claude's menus (`api/voice.py:121-126`).
  - The phone parses `❯ N.` menus off the screen (`frontend/src/phone/menu.ts`).
- **2b setup:** `scripts/setup-operator-user.sh` copies only the Claude binary, writes a sudoers rule for
  it and `/usr/bin/kill`, and asks for `/login` once.
- **Instructions:**
  - The session is told to "load the operator skill" (`files.py:24-33`).
  - The skill is `.claude/skills/operator/SKILL.md`. It calls itself "the resident Claude Code session",
    describes wakes as channel messages, and points to the `brainstorming` and `writing-plans` skills.
  - Because cwd is the repo, the session also loads `CLAUDE.md` and `.claude/settings.json` hooks.
- **Tests** stand in for `claude` with `FAKE_CLAUDE`, `STUBBORN_CLAUDE`, `fake_sudo.py` and fake `~/.claude`
  dirs (`backend/tests/api/test_operator_api.py`).

Generic already, and staying so:
- the wake queue and its table, replay on connect, and `resend_pass`;
- the operator token and loopback auth;
- the monitor-mode 403 (`api/identity.py`);
- escalations, routing, Telegram;
- the replies ring (`replies.py`);
- the PTY launcher and the terminal WebSocket;
- the MCP tools themselves.

## The design

### Per-workflow settings

`workflow_settings` gains two fields:

- `operator_agent`: `"claude_code"` (the default, so every existing workflow is unchanged) or `"opencode"`.
- `operator_model`: a string, used only by OpenCode, in OpenCode's `provider/model` form. Empty means
  OpenCode's own default.

Both can only change while the Operator is stopped. A changed model keeps the session.

*My call:* **each agent resumes its own last conversation.**
- `operator_sessions` gains an `agent` column, and the last-session lookup is per agent.
- So Claude Code, then OpenCode, then Claude Code again picks the old Claude conversation back up.
- The existing same-OS-user and resumable rules apply per agent.
- Existing rows count as `claude_code`.

### The adapter interface

A new module (`backend/app/operator/agents/`, with one file per adapter) defines what `service.py`
asks of an agent. The exact Python shape is the builder's call. It must cover these
responsibilities, and `service.py` must stop calling anything Claude-specific directly:

1. **Prepare and launch.**
   - Inputs: workflow slug, mode, the operator token, the resumable session id if any, and the OS user
     (or none).
   - Outputs: the PTY process that is shown in the pane, plus any background process the agent needs
     (OpenCode's server).
   - Files go in the existing per-workflow operator dir, with the existing modes (0640 with an OS user,
     0600 without).
2. **Deliver a wake.**
   - Either the agent pulls wakes through the MCP channel (Claude Code, as today) or the backend pushes
     each wake to the agent (OpenCode).
   - A pushed wake is marked delivered only when the agent's server has accepted it. The existing
     `mark_delivered` closes info wakes and timestamps wired ones, exactly as now.
3. **Session identity.** The id to resume next time, whether the session is resumable, and the pid
   (or pids) a forced stop must kill.
4. **Status.** `idle`, `busy` or `disconnected` once the agent is up, and `starting` before that. The
   UI vocabulary does not change.
5. **Replies.** The text of each finished turn, posted to the same replies path with the same causes,
   so the replies list and the Telegram buzz work unchanged.
6. **Owner input.** Send the owner's voice transcript as a message, and send menu keys where the agent
   has menus.
7. **Stop.** End every process the adapter started, with a forced-kill fallback, in 2a and in 2b.

### Claude Code adapter

This is today's code moved behind the interface, with no change in behaviour: the same argv, settings,
Stop hook, channel notification, 8 s grace, auto-confirm, session-file discovery, typed voice input and
keys. The Claude-specific parts of `mcp_server.py` stay. They are switched on only when the session is
Claude Code.

### OpenCode adapter

**Processes.** Two of them, both run as the workflow's OS user (the owner in 2a, `harness-operator` in 2b):

1. **The server:** `opencode serve --hostname 127.0.0.1 --port <free port>`. It is a background process,
   not shown in the pane.
2. **The pane:** `opencode --server http://127.0.0.1:<port> --session <id> <cwd>` in the PTY, as the
   Claude terminal is today.

**Per-start secrets.**
- `OPENCODE_PASSWORD` is new random per Start. Only the backend and those two processes know it.
- The operator token is issued per Start, as now.

**State.** OpenCode's XDG dirs point inside the per-workflow operator dir (for example
`<operator_dir>/<slug>/opencode/{config,data,state,cache}`). Sessions persist per workflow, and nothing
reads or writes the user's own OpenCode setup. Deleting that dir forgets the conversation.

**Configuration**, passed as `OPENCODE_CONFIG_CONTENT`:
- `model`: from `operator_model`, when set.
- `mcp.servers.harness`: the existing `app.operator.mcp_server` module, with the same `HARNESS_API`,
  `HARNESS_OPERATOR_TOKEN` and `HARNESS_SLUG` env, plus a flag telling it this is not Claude Code. That
  flag turns off the channel pump, the Claude capability and protocol pinning, the grace and the
  session-file walk.
- `permissions`: allow everything, then deny what the Claude settings deny.
  - **Both modes:** edits to `workflows/**`, `data/**`, `config/**` and `.env`, and reads and edits of the
    tokens and tickets dirs.
  - **Monitor mode** adds `shell`.
  - The list must contain no `ask` rule. If a permission question is raised anyway, the adapter answers
    it `reject` through the server API, so the Operator never waits on a question nobody sees.
- **Instructions:** the operator skill's text reaches the session. Whether that is OpenCode reading
  the skill from the repo, an `instructions` entry, or an agent prompt is the builder's call, after checking
  what v2 loads. The repo's other skills (`brainstorming`, `writing-plans`) should be reachable the same way.

**Session.**
- On the first Start, the adapter creates a session with `POST /api/session`, its location the repo, and
  records the `ses_…` id in `operator_sessions`.
- The id format check is per agent: UUID for Claude Code, `ses_…` for OpenCode.
- Resumable means the id exists in that workflow's OpenCode data, which the adapter can ask its own
  server.

**Wakes.**
- The backend subscribes to the workflow's `wake:<slug>` bus and replays open wakes on start, as the
  channel socket does today.
- Each wake goes to `POST /api/session/{id}/synthetic`:
  - `text`: the same rendered message (`wake.py` `_message`);
  - `description`: a short line such as `harness wake: ticket 26 live`;
  - `delivery`: `queue` when the session is idle, `steer` when it is busy;
  - wake id and kind go in `metadata`.
- No startup grace: the server accepts the wake durably even before the pane is drawn.
- If the server refuses or is down, the wake stays undelivered and is retried. `resend_pass` keeps
  working for wired wakes.

**Status and replies.**
- The adapter follows the server's event stream (`GET /api/event`, SSE) or polls, to know busy versus idle.
- When a turn ends, it posts the last assistant message to the existing replies path, with the causes of
  the wakes delivered in that turn. That replaces the Stop hook.
- `disconnected` means the server cannot be reached.

**Owner input.**
- Voice goes to `POST /api/session/{id}/prompt` as a user message, not typed into the PTY.
- Typing in the pane works as it does for Claude Code, since the pane is a real terminal.
- The menu keys and the phone's choice buttons are hidden for OpenCode. With no `ask` rules there are no
  permission menus. OpenCode's own menus are not parsed in this slice.

**Provider keys.** *My call:* only the key of the provider the chosen model uses.
- **Which key.** The provider is the part of `operator_model` before the `/`. Its key's variable name
  comes from `config/models.yaml`: that provider's `api_key_env`, for example `openai` →
  `OPENAI_API_KEY`. A provider not listed there cannot be chosen.
- **Where it is read.** From the repo's `.env`, the way node runs already read it (`dotenv_values` in
  `main.py`). `Settings` only loads `HARNESS_` variables, so it is not the source.
- **Providers OpenCode doesn't know by name** (DeepInfra) are written into its config as an
  OpenAI-compatible provider, with the `base_url` from `models.yaml`.
- **Missing key.** Start is refused with "set OPENAI_API_KEY in .env".
- **How it reaches the server.** Only the server process gets it. In 2b, sudo resets the environment, so
  the key is carried across one of two ways (the builder's choice):
  - `sudo --preserve-env=<name>`, with an `env_keep` for every `api_key_env` in `models.yaml`, written
    by the setup script (adding a provider then means re-running it); or
  - a per-start file only the operator user can read, referenced from OpenCode's config and deleted
    on Stop, if OpenCode v2 supports reading a key from a file.
- **Never** in argv, never in a file in the repo, never logged.
- In 2b the Operator can read this one key: see "Provider keys in setup 2b" below.

**Stop.**
- The pane process and the server are stopped together, with the same 5 s grace and forced-kill
  fallback as today.
- In 2b, the fallback kills through the existing `sudo … /usr/bin/kill` rule. The adapter must know the
  real pids under sudo.

**2b setup.** `scripts/setup-operator-user.sh` gains an optional OpenCode part:
- put the `opencode` binary in the operator user's home;
- add it to the sudoers rule;
- add the `env_keep` line for the provider keys.

Claude Code's part stays as it is.

### UI

- **OperatorBody:**
  - While stopped, the owner picks the agent (Claude Code or OpenCode) and, for OpenCode, a model.
  - *My call:* the model is a text field, suggesting the `models.yaml` entries whose provider has an
    `api_key_env` or is local, written as `provider/id`. It does not ask a live OpenCode for its list,
    since nothing is running while stopped.
  - Adding a model means adding it, with its price, to `models.yaml`, as today.
  - While running, the badge says which agent is running.
  - Start, Stop, mode switch, pending wakes and Emit/Done are unchanged.
- **TerminalPane:** unchanged apart from wording. Its title can name the agent.
- **Phone:** the voice button works for both. The choice buttons show only for Claude Code.
- **Wording:** docs and UI that say "Claude Code session" for the Operator say "Operator" or name the
  chosen agent.

### The operator skill and guide

- The skill is rewritten so it is true for both agents:
  - It says "the resident Operator", not "the resident Claude Code session".
  - It says how a wake arrives for each: a `<channel>` block for Claude Code, a `harness wake` message
    for OpenCode.
  - Nothing else in what the Operator is told to do changes.
- `docs/guide/operator.md` gains an OpenCode section:
  - choosing it;
  - setting the provider key in `.env`;
  - the 2b setup step;
  - that wakes need no startup wait for OpenCode.

## Testing

- **No real agents.** The automated tests never start `opencode` or spend tokens. A fake OpenCode
  server stands in for it. The fake answers the endpoints the adapter uses: session create, synthetic,
  prompt, permission reply, and the event stream or status.
- **Claude Code tests** (`FAKE_CLAUDE`, `STUBBORN_CLAUDE`, the session-file fakes) keep passing.
- **Covered for OpenCode:**
  - launch argv and env, including no provider key in argv;
  - the permission list per mode, with no `ask` rule;
  - wake push with `queue` versus `steer`, and retry when the server is down;
  - replay of open wakes on start;
  - replies with causes;
  - voice as a prompt;
  - resume after Stop;
  - agent switch starting a fresh session;
  - Stop ending both processes, including in the `fake_sudo` 2b path.
- **One live check, on the owner's machine** (an eyeball task, after the commit). Start an OpenCode
  Operator on a real workflow with a cheap OpenAI model, then:
  - see the pane;
  - trigger a wake;
  - see it answered in the pane;
  - see the reply in the replies list.
- Tests run only through `scripts/test.sh` and `scripts/test-web.sh`.

## Provider keys in setup 2b: decided (owner, 2026-11-16)

**Why it needed a decision.** Setup 2b runs the Operator as `harness-operator` so it cannot read the
owner's secrets; the Secrets page reports 2b as "not exposed". An OpenCode Operator needs its provider
key, and that key is held by its server process, which runs as `harness-operator`. In edit mode the agent
can run shell commands as that same user, so it could read the key, from its own environment or from
`/proc/<pid>/environ`. Ticket text is untrusted input, so a crafted ticket could try to make it leak.
The Claude Code Operator in 2b is similar: its own Claude login lives in `harness-operator`'s home.

**Decision: accept it in this slice.**
- The Operator can read only the key of its own model's provider, never the owner's other secrets.
- The Secrets page and `docs/guide/operator.md` say so for OpenCode in 2b.
- The guide advises a spending cap on that key at the provider.

**Follow-up slice (not this one): a credential proxy for every agent.**
- The backend holds each Operator's credential and runs a loopback proxy that adds it to each request.
- The agent gets only the proxy's address and a dummy credential, so it can spend through the proxy but
  cannot read or leak the credential.
- In scope: OpenCode's provider keys, and the paid subscriptions: Claude Code's login (for example
  through `ANTHROPIC_BASE_URL`) and, when there are adapters for them, Codex and the others.
- It is recorded in `docs/superpowers/followups.md`.

## Left to the builder

- The Python shape of the adapter interface, and how `service.py` is split.
- How the OpenCode adapter learns busy versus idle (SSE or polling) and gets each turn's last
  assistant message.
- How the operator skill reaches an OpenCode session (see "Instructions").
- How a free port is chosen, and how the real pids are found under sudo.
- The exact OpenCode version to pin and how it is installed for 2a, from the npm package, the curl
  installer or a binary. The spike used `@opencode/cli@2.3.0` from npm.

## Risks

- **OpenCode v2 is new** (v2.3.0, 2026-11-13) and its API may change. Pin a version, read the endpoint
  shapes from its own `openapi.json`, and keep every OpenCode call inside the adapter.
- **Models differ.** A cheap model may follow the operator skill less well than Claude does. That is a
  question of model choice, not adapter correctness, but the guide should say so.
- **2b with OpenCode has not been tried.** The setup step and the key passing are the parts most likely
  to need a second pass.
